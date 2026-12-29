import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import FIX
from rag.library import Library
from rag.mcp import McpServer, serve
from rag.search import Search
from rag.store import Store

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def server(lib, fake):
    hr = lib.create_base("HR policies")
    lib.add_file(hr, "Staff handbook.md", (FIX / "handbook/Staff handbook.md").read_bytes())
    lib.update_base(hr, ai_access=True)
    secret = lib.create_base("Salaries")
    lib.add_file(secret, "pay.txt", b"The director salary is 999000.")
    return McpServer(lib, Search(lib.store), fake)


def rpc(server, method, params=None, id=1):
    message = {"jsonrpc": "2.0", "id": id, "method": method}
    if params is not None:
        message["params"] = params
    return server.handle(message)


def call(server, tool, **arguments):
    result = rpc(server, "tools/call", {"name": tool, "arguments": arguments})["result"]
    text = result["content"][0]["text"]
    return (text, True) if result.get("isError") else (json.loads(text), False)


def test_handshake_uses_a_version_the_client_offers(server):
    old = rpc(server, "initialize", {"protocolVersion": "2025-03-26"})["result"]
    assert old["protocolVersion"] == "2025-03-26" and "tools" in old["capabilities"]
    assert rpc(server, "initialize", {"protocolVersion": "2031-01-01"})["result"]["protocolVersion"] == "2025-11-25"


def test_three_read_only_tools(server):
    tools = rpc(server, "tools/list")["result"]["tools"]
    assert [t["name"] for t in tools] == ["list_knowledge_bases", "search", "ask"]
    assert all(t["annotations"]["readOnlyHint"] for t in tools)


def test_only_bases_with_the_switch_on_are_listed(server):
    value, _ = call(server, "list_knowledge_bases")
    assert [b["name"] for b in value["knowledge_bases"]] == ["HR policies"]


@pytest.mark.parametrize("tool,key", [("search", "query"), ("ask", "question")])
def test_switched_off_base_looks_the_same_as_a_missing_one(server, tool, key):
    off = call(server, tool, knowledge_base="Salaries", **{key: "director salary"})
    missing = call(server, tool, knowledge_base="Nothing", **{key: "director salary"})
    assert off[1] and missing[1]
    assert off[0].replace("Salaries", "Nothing") == missing[0]
    assert "999000" not in off[0]


def test_switch_turned_off_takes_effect_at_once(server, lib):
    hr = next(b for b in lib.list_bases() if b.name == "HR policies")
    lib.update_base(hr.id, ai_access=False)
    assert call(server, "search", knowledge_base="HR policies", query="annual leave")[1]


def test_search_returns_passages(server):
    value, _ = call(server, "search", knowledge_base="hr POLICIES", query="annual leave days")
    first = value["passages"][0]
    assert first["document"] == "Staff handbook.md" and first["location"] and "22" in first["text"]


def test_ask_returns_only_cited_sources_with_their_numbers(server, fake):
    fake.reply = "Employees get 22 days [1]."
    value, _ = call(server, "ask", knowledge_base="HR policies", question="How many days of annual leave?")
    assert value["status"] == "answered" and value["answer"] == fake.reply
    assert [s["number"] for s in value["sources"]] == [1]


def test_ollama_down_still_searches_by_words(server, fake):
    from rag.ollama import Unavailable
    fake.fail = Unavailable("Cannot reach Ollama.")
    value, _ = call(server, "search", knowledge_base="HR policies", query="annual leave")
    assert value["passages"] and "exact words" in value["note"]


@pytest.mark.parametrize("params", [
    None, [], {"name": "search"}, {"name": "search", "arguments": {"knowledge_base": "HR policies"}},
    {"name": "search", "arguments": {"knowledge_base": 7, "query": "x"}}, {"name": "ask", "arguments": "no"},
    {"name": "search", "arguments": {"knowledge_base": "HR policies", "query": "   "}},
])
def test_bad_arguments_are_an_error_not_a_crash(server, params):
    reply = rpc(server, "tools/call", params)
    assert "error" in reply or reply["result"]["isError"]


def test_unknown_things(server):
    assert rpc(server, "tools/call", {"name": "delete_everything", "arguments": {}})["error"]["code"] == -32602
    assert rpc(server, "resources/list")["error"]["code"] == -32601
    assert rpc(server, "ping")["result"] == {}
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert server.handle("nonsense")["error"]["code"] == -32600


def test_a_broken_line_does_not_stop_the_server(server):
    lines = io.BytesIO(b'{not json\n\n\xff\xfe\n{"jsonrpc":"2.0","id":2,"method":"ping"}\n')
    out = io.BytesIO()
    serve(server, lines, out)
    replies = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [r.get("error", {}).get("code") for r in replies] == [-32700, -32700, None]
    assert replies[-1]["id"] == 2


def test_a_failing_tool_reports_and_carries_on(server, monkeypatch):
    def broken(*args):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(server.search, "find", broken)
    text, failed = call(server, "search", knowledge_base="HR policies", query="leave")
    assert failed and "secret detail" not in text


def test_delete_from_another_process_during_search(lib, base):
    doc = lib.add_file(base, "a.txt", b"alpha beta")
    search = Search(lib.store)
    real = search._vectors

    def delete_meanwhile(db, base_id, size):
        Library(Store(lib.store.folder)).delete_document(base_id, doc.id)  # its own lock, like another process
        return real(db, base_id, size)

    search._vectors = delete_meanwhile
    import numpy
    assert [h.text for h in search.find(base, "alpha", numpy.zeros(64, dtype=numpy.float32))] == ["alpha beta"]


def test_real_process_speaks_only_protocol_and_handles_hindi(tmp_path):
    lib = Library(Store(tmp_path))
    hr = lib.create_base("छुट्टी नीति")
    lib.add_file(hr, "leave_hi.md", (FIX / "leave_hi.md").read_bytes())
    lib.update_base(hr, ai_access=True)
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
         "params": {"name": "search", "arguments": {"knowledge_base": "छुट्टी नीति", "query": "वार्षिक अवकाश"}}},
    ]
    sent = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in requests).encode("utf-8")
    env = {**os.environ, "RAG_DATA": str(tmp_path), "RAG_OLLAMA_PORT": "1"}  # no Ollama: words only
    env.pop("PYTHONIOENCODING", None)
    env.pop("PYTHONUTF8", None)
    done = subprocess.run([sys.executable, str(ROOT / "mcp_server.py")], input=sent, capture_output=True,
                          env=env, cwd=tmp_path, timeout=60)
    replies = [json.loads(line) for line in done.stdout.decode("utf-8").splitlines()]
    assert [r["id"] for r in replies] == [1, 2], done.stderr
    assert "अवकाश" in json.loads(replies[1]["result"]["content"][0]["text"])["passages"][0]["text"]


def test_config_printout_points_at_this_folder():
    done = subprocess.run([sys.executable, str(ROOT / "mcp_server.py"), "--config"], capture_output=True, timeout=60)
    server = json.loads(done.stdout)["mcpServers"]["askshelf"]
    assert Path(server["args"][0]) == ROOT / "mcp_server.py" and Path(server["command"]).exists()


class Weak:
    """Every query is only 0.35 similar to every passage, like a short query against the right text."""

    def embed(self, model, texts, query=False):
        import numpy
        row = [0.35, (1 - 0.35 ** 2) ** 0.5] if query else [1.0, 0.0]
        return numpy.array([row] * len(texts), dtype=numpy.float32)


def test_search_keeps_weaker_matches_than_ask(lib, base):
    from rag.indexer import index_pending
    lib.add_file(base, "a.txt", b"Full-time staff receive 22 days of paid leave.")
    lib.update_base(base, ai_access=True)
    index_pending(lib, Weak(), base)
    server = McpServer(lib, Search(lib.store), Weak())
    assert call(server, "search", knowledge_base="Test", query="holiday entitlement")[0]["passages"]
    assert call(server, "ask", knowledge_base="Test", question="holiday entitlement")[0]["status"] == "not_found"


def test_api_search_uses_the_same_bar_as_mcp_search(lib, base, fake):
    from fastapi.testclient import TestClient

    from conftest import KEY, H
    from rag.indexer import Indexer, index_pending
    from rag.server import create_app
    lib.add_file(base, "a.txt", b"Full-time staff receive 22 days of paid leave.")
    index_pending(lib, Weak(), base)
    client = TestClient(create_app(lib, Search(lib.store), Weak(), Indexer(lib, fake), 8766, KEY),
                        base_url="http://127.0.0.1:8766")
    r = client.post(f"/api/bases/{base}/search", json={"question": "holiday entitlement"}, headers=H)
    assert r.json()["sources"]
