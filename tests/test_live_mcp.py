"""Against MCP servers built with the official libraries, when they are on this PC.

Python library: found through `py -3.14`. TypeScript library: a node_modules folder holding
@modelcontextprotocol/server, named by RAG_TEST_NODE_MODULES or found in npm's cache. Nothing is downloaded.
"""
import json
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path

import pytest
from conftest import FIX

from rag import mcp_sources, sources
from rag.answer import ask
from rag.library import Library
from rag.mcp_client import connect
from rag.ollama import Ollama
from rag.search import Search
from rag.store import Store

pytestmark = pytest.mark.live
INTEROP = FIX / "interop"


def python_library():
    if shutil.which("py") and not subprocess.run(["py", "-3.14", "-c", "import mcp.server.fastmcp"],
                                                 capture_output=True).returncode:
        return ["py", "-3.14", str(INTEROP / "python_server.py")]
    pytest.skip("The official Python MCP library is not installed for py -3.14")


def node_library():
    named = os.getenv("RAG_TEST_NODE_MODULES")
    cache = Path(os.getenv("LOCALAPPDATA", "")) / "npm-cache" / "_npx"
    found = [Path(named)] if named else sorted(
        (p for p in cache.glob("*/node_modules") if (p / "@modelcontextprotocol" / "server").is_dir()),
        key=lambda p: json.loads((p / "@modelcontextprotocol" / "server" / "package.json").read_text())["version"])
    if not found or not shutil.which("node"):
        pytest.skip("The official TypeScript MCP library is not on this PC")
    return [shutil.which("node"), str(INTEROP / "node_server.mjs"), str(found[-1])]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def web():
    """Start a server on a web address and wait until it listens."""
    running = []

    def start(command, *extra):
        port = free_port()
        running.append(subprocess.Popen([*command[:], *extra[:1], "http", str(port), *extra[1:]],
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        for _ in range(150):
            with socket.socket() as s:
                if not s.connect_ex(("127.0.0.1", port)):
                    return f"http://127.0.0.1:{port}/mcp"
            time.sleep(0.1)
        raise AssertionError("the server did not start")

    yield start
    for p in running:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)


CASES = [("python", "resources", "stdio", "legacy"), ("python", "tools", "stdio", "legacy"),
         ("python", "resources", "http", "legacy"), ("python", "tools", "http", "legacy"),
         ("node", "resources", "stdio", "modern"), ("node", "tools", "stdio", "modern"),
         ("node", "resources", "http", "modern"), ("node", "tools", "http", "modern")]
QUESTIONS = {
    ("python", "resources"): ("What does a guest meal cost in the canteen?", "150"),
    ("python", "tools"): ("How many M8 bolts are in the north warehouse?", "4200"),
    ("node", "resources"): ("What colour badge must visitors wear?", "red"),
    ("node", "tools"): ("In which months were fire drills held in 2025?", "March"),
}
TOOL_CALLS = {"python": ("warehouse_stock", {"warehouse": "north"}), "node": ("fire_drills", {"year": 2025})}


@pytest.mark.parametrize("library,kind,transport,era", CASES)
def test_official_server(library, kind, transport, era, web, tmp_path):
    command = python_library() if library == "python" else node_library()
    strict = ["modern-only"] if library == "node" else []
    if transport == "stdio":
        args = [*command, kind, "stdio", *(["0", *strict] if library == "node" else [])]
        setup = {"command": subprocess.list2cmdline(args)}
    else:
        setup = {"url": web(command, kind, *strict)}
    lib = Library(Store(tmp_path / "data"))
    base = lib.create_base("Interop")
    server = mcp_sources.add_server(lib, base, "Srv", lambda message: True, **setup)
    with lib.store.tx() as db:
        assert db.execute("SELECT era FROM servers").fetchone()[0] == era
    if kind == "resources":
        uris = [r["uri"] for r in mcp_sources.offers(lib, base, server["id"])["resources"]]
        report = mcp_sources.add_resources(lib, base, server["id"], uris)
        assert report.added == len(uris) and not report.unreadable
    else:
        tool, inputs = TOOL_CALLS[library]
        assert mcp_sources.add_tool(lib, base, server["id"], tool, inputs, lambda message: True).added == 1
    for source in sources.list_sources(lib, base):  # reading again changes nothing
        again = sources.refresh(lib, base, source.id)
        assert (again.added, again.updated, again.removed) == (0, 0, 0)
    question, expected = QUESTIONS[library, kind]
    answer = ask(lib, Search(lib.store), Ollama(), base, question)
    print(f"\n{library} {kind} {transport}: {answer.status}: {answer.text} {answer.note}")
    print(" ", [d.name for d in lib.documents(base)], lib.passages(base, lib.documents(base)[0].id)[0])
    assert answer.status == "answered" and expected in answer.text.replace(",", "")
