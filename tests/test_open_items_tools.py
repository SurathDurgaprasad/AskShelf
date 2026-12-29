"""Items left open after the three stage reviews: AI tools, speed and deleting."""
import io
import json
import os
import random
import subprocess
import sys
import threading
import time
from pathlib import Path

from rag.mcp import McpServer, serve
from rag.mcp_client import connect
from rag.search import Search

ROOT = Path(__file__).parent.parent


def big(lib, base, documents=40, each=500, word="zebrasecret"):
    words = [f"w{i}" for i in range(3000)]
    random.seed(1)
    with lib.store.tx() as db:
        for d in range(documents):
            doc = db.execute("INSERT INTO documents(base_id,name,location,fingerprint,status) VALUES (?,?,?,?,'ready')",
                             (base, f"doc{d}.txt", f"upload:doc{d}.txt", "x")).lastrowid
            db.executemany("INSERT INTO passages(document_id,seq,loc,text) VALUES (?,?,?,?)",
                           [(doc, i, f"Line {i}", " ".join(random.choices(words, k=100)) + " " + word)
                            for i in range(each)])


def test_deleting_a_large_knowledge_base_is_quick_and_leaves_no_words(lib, base):
    big(lib, base)
    start = time.perf_counter()
    lib.delete_base(base)
    assert time.perf_counter() - start < 9
    assert b"zebrasecret" not in b"".join(p.read_bytes() for p in lib.store.folder.iterdir())


def test_other_knowledge_bases_survive_a_large_delete(lib, base):
    keep = lib.create_base("Keep")
    lib.add_file(keep, "k.txt", b"the orange folder is on the top shelf")
    big(lib, base, documents=4)
    lib.delete_base(base)
    assert Search(lib.store).find(keep, "orange folder", None)


def test_document_counts_are_right(lib, base):
    doc = lib.add_file(base, "a.txt", b"one\n\ntwo")
    with lib.store.tx() as db:
        db.execute("UPDATE passages SET embedding = x'00' WHERE document_id = ? AND seq = 0", (doc.id,))
    [found] = lib.documents(base)
    assert (found.passages, found.indexed) == (doc.passages, 1)


def test_search_after_more_indexing_sees_new_vectors_and_forgets_deleted_ones(lib, base, fake):
    from rag.indexer import index_pending
    search = Search(lib.store)
    query = fake.embed("m", ["purple giraffe"])[0]
    lib.add_file(base, "a.txt", b"purple giraffe")
    index_pending(lib, fake, base)
    assert [h.name for h in search.find(base, "zzz", query)] == ["a.txt"]
    second = lib.add_file(base, "b.txt", b"purple giraffe purple giraffe")
    index_pending(lib, fake, base)
    assert sorted(h.name for h in search.find(base, "zzz", query)) == ["a.txt", "b.txt"]
    lib.delete_document(base, second.id)
    assert [h.name for h in search.find(base, "zzz", query)] == ["a.txt"]


# ---- the MCP server for AI tools ----

def open_base(lib, base, fake, text=b"The spare key is in the blue drawer."):
    lib.update_base(base, ai_access=True)
    lib.add_file(base, "keys.txt", text)
    return McpServer(lib, Search(lib.store), fake)


def request(method, id=1, **params):
    return {"jsonrpc": "2.0", "id": id, "method": method, "params": params}


def meta(version="2026-07-28"):
    return {"io.modelcontextprotocol/protocolVersion": version, "io.modelcontextprotocol/clientCapabilities": {}}


def test_current_protocol_needs_no_handshake(lib, base, fake):
    server = open_base(lib, base, fake)
    found = server.handle(request("server/discover", _meta=meta()))["result"]
    assert found["resultType"] == "complete" and "2026-07-28" in found["supportedVersions"]
    assert "tools" in found["capabilities"] and found["ttlMs"] >= 0 and found["cacheScope"] == "private"
    listed = server.handle(request("tools/list", _meta=meta()))["result"]
    assert listed["resultType"] == "complete" and listed["cacheScope"] == "private" and len(listed["tools"]) == 3
    called = server.handle(request("tools/call", name="list_knowledge_bases", arguments={}, _meta=meta()))["result"]
    assert called["resultType"] == "complete" and "Test" in called["content"][0]["text"]


def test_current_protocol_errors(lib, base, fake):
    server = open_base(lib, base, fake)
    wrong = server.handle(request("tools/list", _meta=meta("1900-01-01")))["error"]
    assert wrong["code"] == -32022 and wrong["data"]["requested"] == "1900-01-01"
    assert "2026-07-28" in wrong["data"]["supported"]
    bare = {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}
    assert server.handle(request("tools/list", _meta=bare))["error"]["code"] == -32602
    assert server.handle(request("server/discover"))["error"]["code"] == -32602
    assert server.handle(request("initialize", _meta=meta()))["error"]["code"] == -32601


def test_our_own_client_reads_our_server_with_the_current_protocol(lib, base):
    lib.update_base(base, ai_access=True)
    lib.add_file(base, "keys.txt", b"The spare key is in the blue drawer.")
    config = {"command": [sys.executable, str(ROOT / "mcp_server.py")],
              "env": {"RAG_DATA": str(lib.store.folder), "RAG_OLLAMA_PORT": "1"}}
    with connect(config) as session:
        assert session.era == "modern"
        tool = next(t for t in session.tools() if t["name"] == "search")
        reply = session.call(tool, {"knowledge_base": "Test", "query": "spare key"})
    assert "blue drawer" in reply["content"][0]["text"]


class Lines:
    """Standard input that the test feeds by hand."""

    def __init__(self):
        self.queue, self.ready = [], threading.Semaphore(0)

    def send(self, message):
        self.queue.append(None if message is None else json.dumps(message).encode() + b"\n")
        self.ready.release()

    def __iter__(self):
        while True:
            self.ready.acquire()
            line = self.queue.pop(0)
            if line is None:
                return
            yield line


class Out(io.BytesIO):
    def ids(self):
        return [json.loads(line)["id"] for line in self.getvalue().splitlines()]


def run_server(server):
    lines, out = Lines(), Out()
    thread = threading.Thread(target=serve, args=(server, lines, out), daemon=True)
    thread.start()
    return lines, out, thread


def until(condition, seconds=10):
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        time.sleep(0.02)
    return condition()


class Slow:
    """A server whose tool calls wait until the test lets them go."""

    def __init__(self):
        self.go = threading.Event()

    def handle(self, message):
        if message.get("method") == "tools/call":
            self.go.wait(20)
        return {"jsonrpc": "2.0", "id": message["id"], "result": {}} if "id" in message else None


def test_a_slow_answer_does_not_hold_up_other_requests():
    server = Slow()
    lines, out, thread = run_server(server)
    lines.send(request("tools/call", id=1))
    lines.send(request("ping", id=2))
    assert until(lambda: out.ids() == [2])
    server.go.set()
    lines.send(None)
    thread.join(10)
    assert out.ids() == [2, 1] and not thread.is_alive()


def test_a_cancelled_call_gets_no_reply():
    server = Slow()
    lines, out, thread = run_server(server)
    lines.send(request("tools/call", id=7))
    lines.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 7}})
    lines.send(request("ping", id=8))
    assert until(lambda: out.ids() == [8])
    server.go.set()
    lines.send(None)
    thread.join(10)
    assert out.ids() == [8]


def test_access_switched_off_during_a_request_stops_the_reply(lib, base, fake):
    server = open_base(lib, base, fake)
    fake.during_embed = lambda: lib.update_base(base, ai_access=False)
    reply = server.handle(request("tools/call", name="search",
                                  arguments={"knowledge_base": "Test", "query": "spare key"}))["result"]
    assert reply.get("isError") and "drawer" not in json.dumps(reply)


def test_the_claude_command_carries_the_settings(tmp_path):
    env = {**os.environ, "RAG_DATA": str(tmp_path / "my data"), "RAG_OLLAMA_PORT": "11500"}
    out = subprocess.run([sys.executable, str(ROOT / "mcp_server.py"), "--claude"], env=env, text=True,
                         capture_output=True, timeout=60).stdout
    assert out.startswith("claude mcp add ") and f'-e "RAG_DATA={tmp_path / "my data"}"' in out
    assert '-e "RAG_OLLAMA_PORT=11500"' in out and "--scope user askshelf -- " in out and "mcp_server.py" in out
