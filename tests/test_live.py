"""Runs against the real Ollama models on this PC: pytest -m live -v -s"""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest

from conftest import FIX
from pathlib import Path
from rag.answer import ask
from rag.indexer import index_pending
from rag.library import Library
from rag.ollama import Ollama
from rag.search import Search
from rag.store import Store

pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def rag(tmp_path_factory):
    lib = Library(Store(tmp_path_factory.mktemp("live")))
    ollama, base = Ollama(), lib.create_base("Live")
    for f in sorted((FIX / "handbook").iterdir()):
        lib.add_file(base, f.name, f.read_bytes())
    lib.add_file(base, "leave_hi.md", (FIX / "leave_hi.md").read_bytes())
    index_pending(lib, ollama, base)
    search = Search(lib.store)

    def run(question):
        start = time.perf_counter()
        a = ask(lib, search, ollama, base, question)
        print(f"\n[{time.perf_counter() - start:.0f}s] {question}\n  {a.status}: {a.text} {a.note}"
              f"\n  sources: {[s.name for s in a.sources][:3]}")
        return a

    return run


@pytest.mark.parametrize("question,fragments,source", [
    ("What is the first reply time on the Plus plan?", ("4 hours",), "Support plans.csv"),
    ("How many days of annual leave do employees get?", ("22",), "Staff handbook.md"),
    ("When should I file expense claims?", ("10",), "Expense rules.md"),
    ("Who approves overseas trips?", ("director", "Director"), "Expense rules.md"),
    ("What is the nightly hotel limit?", ("4,500", "4500"), "Expense rules.md"),
])
def test_covered_question(rag, question, fragments, source):
    a = rag(question)
    assert a.status == "answered"
    assert any(f in a.text for f in fragments)
    cited = [s.name for i, s in enumerate(a.sources, 1) if f"[{i}]" in a.text]
    assert source in cited


@pytest.mark.parametrize("question", [
    "What is the boiling point of mercury?",
    "What is the company's policy on bringing pets to the office?",
    "What is the maternity leave allowance?",
])
def test_uncovered_question_is_not_found(rag, question):
    assert rag(question).status == "not_found"


@pytest.mark.parametrize("question", ["हर साल कितने दिन का वार्षिक अवकाश मिलता है?",
                                      "According to the Hindi document, how many days of annual leave are given?"])
def test_hindi_document(rag, question):
    a = rag(question)
    assert a.status == "answered" and ("22" in a.text or "२२" in a.text)


def test_works_without_internet(rag, monkeypatch):
    real = socket.socket.connect

    def only_this_pc(sock, address):
        if address[0] not in ("127.0.0.1", "::1"):
            raise OSError("network blocked for this test")
        return real(sock, address)

    monkeypatch.setattr(socket.socket, "connect", only_this_pc)
    assert rag("How many days of annual leave do employees get?").status == "answered"


ROOT = Path(__file__).resolve().parent.parent
QUESTION = "How many days of annual leave do employees get?"


def test_ai_tool_through_mcp(tmp_path):
    lib = Library(Store(tmp_path))
    base = lib.create_base("HR policies")
    lib.add_file(base, "Staff handbook.md", (FIX / "handbook/Staff handbook.md").read_bytes())
    lib.update_base(base, ai_access=True)
    index_pending(lib, Ollama(), base)
    calls = [("initialize", {"protocolVersion": "2025-06-18"}),
             ("tools/call", {"name": "ask", "arguments": {"knowledge_base": "HR policies", "question": QUESTION}}),
             ("tools/call", {"name": "search", "arguments": {"knowledge_base": "HR policies", "query": "time off"}})]
    sent = "".join(json.dumps({"jsonrpc": "2.0", "id": i, "method": m, "params": p}) + "\n"
                   for i, (m, p) in enumerate(calls))
    done = subprocess.run([sys.executable, str(ROOT / "mcp_server.py")], input=sent.encode(), capture_output=True,
                          env={**os.environ, "RAG_DATA": str(tmp_path)}, timeout=600)
    replies = {r["id"]: r for r in map(json.loads, done.stdout.splitlines())}  # a quick search may overtake ask
    asked, found = replies[1], replies[2]
    answer = json.loads(asked["result"]["content"][0]["text"])
    assert answer["status"] == "answered" and "22" in answer["answer"]
    result = json.loads(found["result"]["content"][0]["text"])
    assert result["note"] == "" and "22" in result["passages"][0]["text"]  # found by meaning: no shared word


def test_a_program_gets_an_answer_through_the_api(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    url = f"http://127.0.0.1:{port}/api/bases"
    server = subprocess.Popen([sys.executable, str(ROOT / "run.py"), "--no-browser"],
                              env={**os.environ, "RAG_DATA": str(tmp_path), "RAG_PORT": str(port)},
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def send(address, key="", data=None):
        request = urllib.request.Request(address, data=data, headers={"Authorization": f"Bearer {key}",
                                                                      "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=600) as r:
            return json.load(r)

    try:
        for _ in range(100):
            try:
                send(url)
            except urllib.error.HTTPError as refused:
                assert refused.code == 401  # up, and closed without the key
                break
            except OSError:
                time.sleep(0.2)
        key = (tmp_path / "api-key.txt").read_text().strip()
        base = send(url, key, json.dumps({"name": "HR"}).encode())["id"]
        send(f"{url}/{base}/files?name=handbook.md", key, (FIX / "handbook/Staff handbook.md").read_bytes())
        a = send(f"{url}/{base}/ask", key, json.dumps({"question": QUESTION}).encode())
        assert a["status"] == "answered" and "22" in a["text"]
    finally:
        server.terminate()
        server.wait(timeout=30)


@pytest.fixture(scope="module")
def whole(tmp_path_factory):
    """The sample documents with CAG on."""
    lib = Library(Store(tmp_path_factory.mktemp("cag")))
    ollama, base = Ollama(), lib.create_base("Live CAG")
    for f in sorted((FIX / "handbook").iterdir()):
        lib.add_file(base, f.name, f.read_bytes())
    lib.update_base(base, cag=True)
    search = Search(lib.store)

    def run(question):
        start = time.perf_counter()
        a = ask(lib, search, ollama, base, question)
        print(f"\n[{time.perf_counter() - start:.0f}s] {a.mode}: {question}\n  {a.status}: {a.text} {a.note}")
        return a

    return run


@pytest.mark.parametrize("question,fragments", [
    ("How many days of annual leave do employees get?", ("22",)),
    ("When should I file expense claims?", ("10",)),
    ("What is the nightly hotel limit?", ("4,500", "4500")),
    ("List the first reply time of every support plan.", ("4 hours",)),
])
def test_cag_question(whole, question, fragments):
    a = whole(question)
    assert (a.mode, a.status) == ("cag", "answered")
    assert any(f in a.text for f in fragments)
    assert a.sources and all(f"[{i}]" in a.text for i in range(1, len(a.sources) + 1))


def test_cag_uncovered_question_is_not_found(whole):
    a = whole("What is the boiling point of mercury?")
    assert (a.mode, a.status) == ("cag", "not_found")
