"""CAG mode: when a knowledge base is small, the model reads all of it instead of searched passages."""
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import H
from rag import Problem
from rag.answer import ask, check_answer
from rag.library import Library
from rag.mcp import McpServer
from rag.ollama import Ollama, TooLong
from rag.search import Hit, Search
from rag.store import Store


@pytest.fixture
def hr(lib, base):
    lib.add_file(base, "a.txt", b"Staff receive 22 days of paid leave.")
    lib.add_file(base, "b.txt", b"The canteen opens at 8 in the morning.")
    lib.update_base(base, cag=True)
    return base


@pytest.fixture
def chat(fake, monkeypatch):
    """Records each call to the model; replies with fake.reply."""
    calls = []

    def record(model, messages, keep_alive=None):
        calls.append({"messages": messages, "keep_alive": keep_alive})
        if fake.fail:
            raise fake.fail
        return fake.reply

    monkeypatch.setattr(fake, "chat", record)
    return calls


def evidence(call):
    return json.loads(call["messages"][1]["content"])


def test_switch_is_off_until_turned_on(lib, base):
    assert lib.get_base(base).cag is False
    assert lib.update_base(base, cag=True).cag is True
    with pytest.raises(Problem):
        lib.update_base(base, cag="yes")


def test_stage_2_data_gains_the_switch_turned_off(tmp_path):
    old = Store(tmp_path)
    Library(old).create_base("HR")
    with sqlite3.connect(old.path) as db:
        db.execute("ALTER TABLE bases DROP COLUMN cag")
        db.execute("PRAGMA user_version = 2")
    [base] = Library(Store(tmp_path)).list_bases()
    assert (base.name, base.cag, base.ai_access) == ("HR", False, False)


def test_model_gets_every_passage_documents_first(lib, hr, fake, chat, monkeypatch):
    monkeypatch.setattr(fake, "embed", lambda *a, **k: pytest.fail("CAG needs no search"))
    fake.reply = "Staff receive 22 days [1]."
    a = ask(lib, Search(lib.store), fake, hr, "How much leave?")
    sent = evidence(chat[0])
    assert [e["source"] for e in sent["evidence"]] == ["a.txt", "b.txt"]
    assert list(sent) == ["evidence", "question"]  # the unchanging part first, so the model can reuse it
    assert chat[0]["keep_alive"]
    assert (a.status, a.mode) == ("answered", "cag")


def test_only_cited_passages_are_returned_renumbered(lib, hr, fake, chat):
    fake.reply = "The canteen opens at 8 [2]. Leave is 22 days [1]."
    a = ask(lib, Search(lib.store), fake, hr, "Tell me both")
    assert a.text == "The canteen opens at 8 [1]. Leave is 22 days [2]."
    assert [h.name for h in a.sources] == ["b.txt", "a.txt"]


def test_not_found(lib, hr, fake, chat):
    a = ask(lib, Search(lib.store), fake, hr, "What is the boiling point of mercury?")
    assert (a.status, a.mode, a.sources) == ("not_found", "cag", [])


def test_failed_check_shows_searched_passages_not_everything(lib, hr, fake, chat):
    for i in range(9):
        lib.add_file(hr, f"c{i}.txt", f"Locker {i} is on floor {i}.".encode())
    fake.reply = "Leave is 99 days [1]."
    a = ask(lib, Search(lib.store), fake, hr, "How many days of paid leave?")
    assert a.status == "passages" and 0 < len(a.sources) <= 5


def test_large_knowledge_base_is_searched_instead(lib, hr, fake, chat):
    lib.add_file(hr, "big.txt", ("The store room holds spare parts. " * 1500).encode())
    fake.reply = "Staff receive 22 days of paid leave [1]."
    a = ask(lib, Search(lib.store), fake, hr, "How many days of paid leave?")
    assert a.mode == "search" and "too large" in a.note
    assert len(evidence(chat[0])["evidence"]) <= 5


def test_model_refusing_the_length_falls_back_to_search(lib, hr, fake, monkeypatch):
    seen = []

    def refuse_long(model, messages, keep_alive=None):
        seen.append(len(json.loads(messages[1]["content"])["evidence"]))
        if keep_alive:
            raise TooLong("too long")
        return "Staff receive 22 days of paid leave [1]."

    monkeypatch.setattr(fake, "chat", refuse_long)
    a = ask(lib, Search(lib.store), fake, hr, "How many days of paid leave?")
    assert (a.status, a.mode) == ("answered", "search") and "too large" in a.note
    assert seen[0] == 2 and len(seen) == 2


def test_ai_tools_get_the_quick_search_path(lib, hr, fake, chat):
    lib.update_base(hr, ai_access=True)
    fake.reply = "Staff receive 22 days of paid leave [1]."
    McpServer(lib, Search(lib.store), fake).handle(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
         "params": {"name": "ask", "arguments": {"knowledge_base": "Test", "question": "paid leave days"}}})
    assert chat[0]["keep_alive"] is None


def test_citations_past_99_are_allowed():
    hits = [Hit(1, "a.txt", "Line 1", "", f"item {i}", 0) for i in range(120)]
    assert check_answer("That is item 119 [120].", hits)


def test_api_reports_the_mode_and_saves_the_switch(client, fake):
    b = client.post("/api/bases", json={"name": "HR"}, headers=H).json()["id"]
    assert client.patch(f"/api/bases/{b}", json={"cag": True}, headers=H).json()["cag"] is True
    client.post(f"/api/bases/{b}/files?name=a.txt", content=b"Leave is 22 days.", headers=H)
    fake.reply = "Leave is 22 days [1]."
    r = client.post(f"/api/bases/{b}/ask", json={"question": "Leave?"}, headers=H).json()
    assert r["mode"] == "cag"


@pytest.fixture
def ollama_server():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, obj):
            data = json.dumps(obj).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self.reply(200, {"models": [{"name": "qwen3-vl:4b-instruct"}]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/api/show":
                return self.reply(200, {})
            server.last = body
            if server.refusal:
                return self.reply(400, {"error": server.refusal})
            self.reply(200, {"message": {"content": "ok"}})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.last, server.refusal = None, None
    server.client = Ollama(server.server_address[1])
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def test_the_model_is_told_never_to_cut_the_input(ollama_server):
    ollama_server.client.chat("qwen3-vl:4b-instruct", [], keep_alive="30m")
    assert ollama_server.last["truncate"] is False and ollama_server.last["keep_alive"] == "30m"


@pytest.mark.parametrize("refusal", [  # both wordings seen from Ollama 0.40.26
    "request (3249 tokens) exceeds the available context size (2048 tokens), try increasing it",
    "the prompt is longer than the context length currently available to the model; shorten the prompt",
])
def test_a_refusal_for_length_is_recognised(ollama_server, refusal):
    ollama_server.refusal = refusal
    with pytest.raises(TooLong):
        ollama_server.client.chat("qwen3-vl:4b-instruct", [])
