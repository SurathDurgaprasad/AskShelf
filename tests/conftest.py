from pathlib import Path

import zlib

import numpy
import pytest

from rag.library import Library
from rag.store import Store

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture
def lib(tmp_path):
    return Library(Store(tmp_path / "data"))


@pytest.fixture
def base(lib):
    return lib.create_base("Test")


class FakeOllama:
    """Stands in for Ollama: vectors from hashed words, a scripted reply."""

    def __init__(self):
        self.reply, self.fail, self.chats, self.during_embed = "INSUFFICIENT_EVIDENCE", None, 0, None

    def installed(self):
        return {"qwen3-vl:4b-instruct", "qwen3-embedding:0.6b"}

    def embed(self, model, texts, query=False):
        if self.fail:
            raise self.fail
        if self.during_embed:
            hook, self.during_embed = self.during_embed, None
            hook()
        out = numpy.zeros((len(texts), 64), dtype=numpy.float32)
        for i, text in enumerate(texts):
            for word in text.lower().split():
                out[i, zlib.crc32(word.encode()) % 64] += 1
        return out / numpy.maximum(numpy.linalg.norm(out, axis=1, keepdims=True), 1e-9)

    def chat(self, model, messages, keep_alive=None):
        self.chats += 1
        if self.fail:
            raise self.fail
        return self.reply


@pytest.fixture
def fake():
    return FakeOllama()


KEY = "test-key-0123456789abcdef0123456789"
H = {"Authorization": f"Bearer {KEY}"}


@pytest.fixture
def client(lib, fake):
    from fastapi.testclient import TestClient

    from rag.indexer import Indexer
    from rag.search import Search
    from rag.server import create_app

    app = create_app(lib, Search(lib.store), fake, Indexer(lib, fake), 8766, KEY, confirm=lambda message: False)
    return TestClient(app, base_url="http://127.0.0.1:8766")
