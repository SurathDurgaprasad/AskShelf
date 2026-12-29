"""One regression test per finding of the stage 2 review."""
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from conftest import H
from rag.library import Library
from rag.mcp import McpServer
from rag.search import Search
from rag.store import Store

ROOT = Path(__file__).resolve().parent.parent


def test_opening_the_data_folder_does_not_wait_for_a_long_write(tmp_path):
    first = Store(tmp_path)
    writer = sqlite3.connect(first.path, isolation_level=None)
    writer.execute("BEGIN IMMEDIATE")  # the web server, busy adding or deleting
    try:
        start = time.perf_counter()
        assert Library(Store(tmp_path)).list_bases() == []
        assert time.perf_counter() - start < 5
    finally:
        writer.close()


def test_api_replies_say_they_are_utf8(client):
    for r in (client.post("/api/bases", json={"name": "छुट्टी"}, headers=H),
              client.get("/api/bases", headers=H), client.get("/api/bases")):
        assert "charset=utf-8" in r.headers["content-type"].lower()


def test_empty_list_says_how_to_open_a_knowledge_base(lib, base, fake):
    reply = McpServer(lib, Search(lib.store), fake).handle(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_knowledge_bases"}})
    value = json.loads(reply["result"]["content"][0]["text"])
    assert value["knowledge_bases"] == [] and "Settings" in value["note"]
    assert "Test" not in value["note"]


def test_config_printout_never_gives_a_relative_data_folder(tmp_path):
    done = subprocess.run([sys.executable, str(ROOT / "mcp_server.py"), "--config"], capture_output=True,
                          env={**os.environ, "RAG_DATA": "somewhere"}, cwd=tmp_path, timeout=60)
    given = json.loads(done.stdout)["mcpServers"]["askshelf"]["env"]["RAG_DATA"]
    assert Path(given) == (tmp_path / "somewhere").resolve()


def test_readme_does_not_promise_what_the_folder_permissions_cannot():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "other Windows accounts cannot get in" not in readme
    assert "read the `data` folder" in readme and "mcpServers" in readme
