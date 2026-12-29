"""Findings of the stage 3 review."""
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import FIX

from rag import Problem, confirm, mcp_client, mcp_sources, sources
from rag.mcp_client import McpError, connect

KEY_VALUE = "s3cr3t-value-77"
BADGE, TABLE, LEAVE = "mem://notes/badge.txt", "mem://files/table.bin", "mem://notes/leave.md"


def command(mode="legacy"):
    return f'"{sys.executable}" "{FIX / "fake_mcp.py"}" {mode}'


def program(mode, env=None):
    return {"command": [sys.executable, str(FIX / "fake_mcp.py"), mode], "env": env or {}}


class Person:
    def __init__(self):
        self.asked = []

    def __call__(self, message):
        self.asked.append(message)
        return True


@pytest.fixture
def yes():
    return Person()


@pytest.fixture
def state(tmp_path):
    path = tmp_path / "state.json"
    return path, lambda **values: path.write_text(json.dumps(values), encoding="utf-8")


def add(lib, base, yes, state, mode="legacy", **env):
    env = {"FAKE_KEY": KEY_VALUE, "FAKE_STATE": str(state[0]), **env}
    return mcp_sources.add_server(lib, base, "Fake", yes, command=command(mode), env=env)


@pytest.fixture
def server(lib, base, yes, state):
    return add(lib, base, yes, state)


def finishes(work, seconds=25):
    """Run work in a thread and return what it raised, failing if it is still running."""
    box = []

    def run():
        try:
            work()
            box.append(None)
        except Exception as e:
            box.append(e)

    threading.Thread(target=run, daemon=True).start()
    end = time.monotonic() + seconds
    while not box and time.monotonic() < end:
        time.sleep(0.05)
    assert box, "still running"
    return box[0]


# ---- the confirmation window must show what will run ----

def test_the_window_shows_settings_and_masks_keys(lib, base, yes, state):
    add(lib, base, yes, state, REGION="north-eu-1")
    [message] = yes.asked
    assert "Press OK" in message and "REGION=north-eu-1" in message and "FAKE_KEY=••••" in message and KEY_VALUE not in message


@pytest.mark.parametrize("name", [
    "PYTHONPATH", "PythonHome", "NODE_OPTIONS", "NODE_PATH", "npm_config_registry", "Path", "PATHEXT", "ComSpec",
    "HTTPS_PROXY", "UV_INDEX_URL", "PIP_INDEX_URL", "GIT_SSH_COMMAND", "DOTNET_STARTUP_HOOKS", "JAVA_TOOL_OPTIONS",
    "APPDATA", "SystemRoot"])
def test_settings_that_change_what_runs_are_refused(lib, base, yes, name):
    with pytest.raises(Problem, match="change what gets run"):
        mcp_sources.add_server(lib, base, "Fake", yes, command=command(), env={name: "x"})
    assert yes.asked == []


@pytest.mark.parametrize("kwargs", [
    dict(command=command() + " " * 1900 + "--extra"),
    dict(command=command() + " " * 100 + "--extra"),
    dict(command=command(), env={f"SETTING_{n}": "v" * 150 for n in range(12)}),
])
def test_a_question_too_tall_for_the_screen_is_not_asked(lib, base, yes, kwargs):
    with pytest.raises(Problem, match="in full"):
        mcp_sources.add_server(lib, base, "Fake", yes, **kwargs)
    assert yes.asked == []


def test_tool_inputs_and_names_are_shown_whole_or_refused(lib, base, server, yes, state):
    asked = len(yes.asked)
    with pytest.raises(Problem, match="in full"):
        mcp_sources.add_tool(lib, base, server["id"], "get_stock",
                             {f"input_{n}": "value " * 8 for n in range(30)}, yes)
    long_name = "L" * 150 + "_delete_all"
    state[1](tool_name=long_name)
    with pytest.raises(Problem, match="in full"):
        mcp_sources.add_tool(lib, base, server["id"], long_name, {"warehouse": "north"}, yes)
    assert len(yes.asked) == asked and sources.list_sources(lib, base) == []


def test_typing_cannot_answer_yes(monkeypatch):
    seen = []

    class User:
        def MessageBoxW(self, window, text, title, flags):
            seen.append(flags)
            return 1

    monkeypatch.setattr(confirm.ctypes, "WinDLL", lambda name: User())
    assert confirm._box("Run it?") is True
    assert seen[0] & 0xF == 1 and seen[0] & 0x100  # OK/Cancel has no letter keys, and Cancel is preselected


# ---- a server must not be able to hang RAG ----

def test_a_server_that_floods_and_never_reads_is_stopped(monkeypatch):
    monkeypatch.setattr(mcp_client, "PROBE_TIMEOUT", 1)
    monkeypatch.setattr(mcp_client, "START_TIMEOUT", 2)

    def use():
        with connect(program("flood")):
            pass

    assert isinstance(finishes(use), McpError)


def test_a_server_that_stops_reading_times_out(monkeypatch):
    monkeypatch.setattr(mcp_client, "TIMEOUT", 2)

    def use():
        with connect(program("deaf")) as s:
            s.read("x" * 5_000_000)

    assert "did not answer" in str(finishes(use))


class Trickle(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        try:
            self.wfile.write(b"data: ")
            for _ in range(600):
                self.wfile.write(b"x" * 100)
                self.wfile.flush()
                time.sleep(0.1)
        except OSError:
            pass


def test_an_endless_line_from_a_web_server_times_out(monkeypatch):
    monkeypatch.setattr(mcp_client, "PROBE_TIMEOUT", 1)
    monkeypatch.setattr(mcp_client, "START_TIMEOUT", 2)
    web = ThreadingHTTPServer(("127.0.0.1", 0), Trickle)
    threading.Thread(target=web.serve_forever, daemon=True).start()

    def use():
        with connect({"url": f"http://127.0.0.1:{web.server_address[1]}/mcp", "token": ""}):
            pass

    try:
        assert "did not answer" in str(finishes(use, seconds=15))
    finally:
        web.shutdown()


def test_a_server_that_exits_on_the_new_greeting_still_works():
    with connect(program("fragile")) as s:
        assert s.era == "legacy" and len(s.resources()) == 3


# ---- Refresh must not lose the earlier copy ----

def test_a_moved_and_empty_reply_keeps_the_earlier_copy(lib, base, server, state):
    mcp_sources.add_resources(lib, base, server["id"], [BADGE])
    state[1](moved=True)
    [source] = sources.list_sources(lib, base)
    with pytest.raises(Problem):
        sources.refresh(lib, base, source.id)
    [doc] = lib.documents(base)
    assert doc.status == "ready" and "reception" in lib.passages(base, doc.id)[0][1]


# ---- keys a server sends back ----

def test_keys_echoed_by_a_server_are_never_saved_or_shown(lib, base, server, state):
    state[1](echo=True)
    offers = mcp_sources.offers(lib, base, server["id"])
    assert KEY_VALUE not in json.dumps(offers) and "•••" in json.dumps(offers, ensure_ascii=False)
    mcp_sources.add_resources(lib, base, server["id"], [TABLE, LEAVE])
    for doc in lib.documents(base):
        assert KEY_VALUE not in str(lib.passages(base, doc.id))
    assert KEY_VALUE.encode() not in b"".join(p.read_bytes() for p in lib.store.folder.iterdir())


@pytest.mark.parametrize("name,value,secret", [
    ("API_KEY", "abc", True), ("GITHUB_PAT", "ghp_abcdefgh", True), ("DATABASE_URL", "postgres://u:pw@host/db", True),
    ("SQL_DSN", "server=x", True), ("THING", "abc123def456ghi", True), ("LOG_LEVEL", "info", False),
    ("ENVIRONMENT", "production", False), ("REGION", "north-eu-1", False), ("ROOT", str(FIX), False)])
def test_what_counts_as_a_key(name, value, secret):
    assert mcp_client.is_secret(name, value) is secret


# ---- strange replies give a message, not a crash ----

@pytest.mark.parametrize("broken", ["resources", "surrogate", "nan", "uri", "versions", "cursor", "capabilities", "schema"])
def test_a_malformed_reply_never_crashes(lib, base, yes, state, broken):
    add(lib, base, yes, state, mode="modern")
    server_id = mcp_sources.list_servers(lib, base)[0]["id"]
    state[1](broken=broken)
    try:
        offers = mcp_sources.offers(lib, base, server_id)
    except Problem as e:
        assert str(e)
        return
    json.dumps(offers, ensure_ascii=False, allow_nan=False).encode("utf-8")
    uris = [r["uri"] for r in offers["resources"]]
    report = mcp_sources.add_resources(lib, base, server_id, uris)
    assert report.added >= 2


def test_the_page_clears_the_message_after_browsing(client):
    assert 'await browse(url, offers); say("");' in client.get("/app.js").text
