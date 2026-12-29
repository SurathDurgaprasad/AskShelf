import json
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import FIX

from rag import mcp_client
from rag.mcp_client import McpError, connect

sys.path.insert(0, str(FIX))
import fake_mcp  # noqa: E402


def program(mode, env=None):
    return {"command": [sys.executable, str(FIX / "fake_mcp.py"), mode], "env": env or {}}


def alive(pid):
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
    return str(pid) in out


@pytest.mark.parametrize("mode,era", [("modern", "modern"), ("legacy", "legacy"), ("junk", "legacy")])
def test_program_in_both_eras(mode, era):
    with connect(program(mode)) as s:
        assert s.era == era and "resources" in s.capabilities
        assert [r["uri"] for r in s.resources()] == [r["uri"] for r in fake_mcp.RESOURCES]  # both pages
        assert "22 days" in s.read("mem://notes/leave.md")[0]["text"]
        tool = s.tools()[0]
        assert "bolts" in s.call(tool, {"warehouse": "north"})["content"][0]["text"]


def test_a_legacy_server_that_stays_silent_still_connects(monkeypatch):
    monkeypatch.setattr(mcp_client, "PROBE_TIMEOUT", 1)
    with connect(program("silent")) as s:
        assert s.era == "legacy" and len(s.resources()) == 3


def test_a_known_legacy_server_is_not_probed_again(monkeypatch):
    monkeypatch.setattr(mcp_client, "PROBE_TIMEOUT", 30)
    start = time.perf_counter()
    with connect(program("silent"), era="legacy") as s:
        assert s.tools()
    assert time.perf_counter() - start < 10


def test_server_errors_are_reported():
    with connect(program("modern")) as s:
        with pytest.raises(McpError, match="Resource not found"):
            s.read("mem://nope")


def test_a_hung_server_times_out_and_is_stopped(monkeypatch, tmp_path):
    monkeypatch.setattr(mcp_client, "PROBE_TIMEOUT", 1)
    monkeypatch.setattr(mcp_client, "START_TIMEOUT", 2)
    pids = tmp_path / "pid"
    with pytest.raises(McpError, match="did not answer"):
        with connect(program("hang", {"FAKE_PIDFILE": str(pids)})):
            pass
    time.sleep(0.5)
    assert not alive(int(pids.read_text().split()[0]))


def test_a_program_that_exits_reports_why_without_the_key():
    with pytest.raises(McpError) as e:
        with connect(program("crash", {"FAKE_KEY": "s3cr3t-value"})):
            pass
    assert "could not start" in str(e.value) and "s3cr3t-value" not in str(e.value)


def test_a_missing_program_is_named():
    with pytest.raises(McpError, match="no-such-program"):
        with connect({"command": ["no-such-program"], "env": {}}):
            pass


def test_windows_command_characters_are_refused_for_batch_files(tmp_path):
    batch = tmp_path / "server.cmd"
    batch.write_text("@echo off\n")
    with pytest.raises(McpError, match="characters"):
        with connect({"command": [str(batch), "a&calc"], "env": {}}):
            pass


def test_the_program_gets_only_a_small_environment(monkeypatch):
    monkeypatch.setenv("SOMETHING_PRIVATE", "do-not-pass")
    env = mcp_client.program_env({"FAKE_KEY": "k"})
    assert env["FAKE_KEY"] == "k" and "PATH" in env and "SOMETHING_PRIVATE" not in env


# ---- web address ----

class Stub(BaseHTTPRequestHandler):
    mode, seen, state = "modern", [], {}

    def log_message(self, *a):
        pass

    def reply(self, status, body=b"", kind="application/json", headers=()):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_DELETE(self):
        self.reply(200)

    def do_POST(self):
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).seen.append((message.get("method"), dict(self.headers)))
        if self.mode == "refuse":
            return self.reply(401)
        if self.mode == "redirect":
            return self.reply(307, headers=[("Location", "https://elsewhere.example/mcp")])
        if "id" not in message:
            return self.reply(202)
        legacy = self.mode == "legacy"
        headers = []
        if legacy:
            if message["method"] == "initialize":
                headers = [("Mcp-Session-Id", "session-1")]
            elif self.headers.get("Mcp-Session-Id") != "session-1":
                return self.reply(400, b'{"jsonrpc":"2.0","id":"x","error":{"code":-32600,"message":"No session"}}')
        answer = fake_mcp.answer("legacy" if legacy else "modern", message, self.state)
        if self.mode == "events":
            note = {"jsonrpc": "2.0", "method": "notifications/progress", "params": {}}
            body = "".join(f"event: message\ndata: {json.dumps(m)}\n\n" for m in (note, answer)).encode()
            return self.reply(200, body, "text/event-stream", headers)
        self.reply(200, json.dumps(answer).encode(), headers=headers)


@pytest.fixture
def web():
    Stub.seen, Stub.state = [], {}
    server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def config(mode, token=""):
        Stub.mode = mode
        return {"url": f"http://127.0.0.1:{server.server_address[1]}/mcp", "token": token}

    yield config
    server.shutdown()


@pytest.mark.parametrize("mode,era", [("modern", "modern"), ("events", "modern"), ("legacy", "legacy")])
def test_web_address_in_both_eras(web, mode, era):
    with connect(web(mode, token="tok-123")) as s:
        assert s.era == era
        assert len(s.resources()) == 3
        tool = s.tools()[0]
        assert "north" in s.call(tool, {"warehouse": "north"})["content"][0]["text"]
    headers = Stub.seen[-1][1]
    assert headers["Authorization"] == "Bearer tok-123"
    if era == "modern":
        assert headers["MCP-Protocol-Version"] == "2026-07-28" and headers["Mcp-Method"] == "tools/call"
        assert headers["Mcp-Name"] == "get_stock" and headers["Mcp-Param-Warehouse"] == "north"
    else:
        assert headers["Mcp-Session-Id"] == "session-1" and headers["MCP-Protocol-Version"] == "2025-11-25"


def test_non_ascii_header_values_are_encoded(web):
    with connect(web("modern")) as s:
        s.call(s.tools()[0], {"warehouse": "गोदाम"})
    assert Stub.seen[-1][1]["Mcp-Param-Warehouse"].startswith("=?base64?")


def test_a_refused_key_is_said_plainly(web):
    with pytest.raises(McpError, match="access key"):
        with connect(web("refuse", token="wrong-token")):
            pass


def test_redirects_are_not_followed(web):
    with pytest.raises(McpError, match="moved"):
        with connect(web("redirect", token="tok-123")):
            pass


@pytest.mark.parametrize("url", ["http://example.com/mcp", "ftp://example.com", "https://user:pw@example.com/mcp", "x"])
def test_only_https_or_this_pc(url):
    with pytest.raises(McpError, match="https://"):
        with connect({"url": url, "token": ""}):
            pass
