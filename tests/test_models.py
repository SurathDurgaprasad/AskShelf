import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from rag import Problem
from rag.indexer import index_pending
from rag.ollama import Ollama, Unavailable


@pytest.fixture
def stub():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.reply({"models": [{"name": n, "digest": "d"} for n in server.models]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            server.last = body
            if self.path == "/api/show":
                self.reply({})
            elif self.path == "/api/embed":
                self.reply({"embeddings": [[3.0, 4.0] for _ in body["input"]]})
            else:
                self.reply({"message": {"content": "<think>x</think> ok "}})

        def reply(self, obj):
            data = json.dumps(obj).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.models = ["qwen3-embedding:0.6b", "qwen3-vl:4b-instruct"]
    server.last = None
    server.client = Ollama(server.server_address[1])
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def test_missing_model_is_named(stub):
    with pytest.raises(Unavailable, match="qwen3:4b"):
        stub.client.chat("qwen3:4b", [])


def test_not_running_is_named():
    with pytest.raises(Unavailable, match="Ollama"):
        Ollama(port=1).installed()


def test_cloud_model_refused(stub):
    stub.models.append("gpt-oss:120b-cloud")
    with pytest.raises(Problem, match="local"):
        stub.client.chat("gpt-oss:120b-cloud", [])


def test_chat_strips_thinking(stub):
    assert stub.client.chat("qwen3-vl:4b-instruct", []) == "ok"
    assert stub.last["think"] is False and stub.last["stream"] is False


def test_vectors_are_unit_length(stub):
    assert stub.client.embed("qwen3-embedding:0.6b", ["a"]).tolist()[0] == pytest.approx([0.6, 0.8])


def test_query_gets_instruction_for_qwen_embedding(stub):
    stub.client.embed("qwen3-embedding:0.6b", ["q"], query=True)
    assert stub.last["input"] == ["Instruct: Retrieve passages that answer this question.\nQuery: q"]


def test_index_fills_missing_vectors(lib, base, fake):
    lib.add_file(base, "a.txt", b"Leave is 22 days.")
    assert index_pending(lib, fake, base) == 1 and lib.documents(base)[0].indexed == 1


@pytest.mark.parametrize("action", ["change_model", "delete_base"])
def test_change_during_indexing(lib, base, fake, action):
    lib.add_file(base, "a.txt", b"text")
    fake.during_embed = (lambda: lib.update_base(base, embed_model="other")) if action == "change_model" \
        else (lambda: lib.delete_base(base))
    assert index_pending(lib, fake, base) == 0
