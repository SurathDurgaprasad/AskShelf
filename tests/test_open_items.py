"""Items left open after the three stage reviews: other MCP servers."""
import subprocess
import sys
import time
import types

import pytest
from conftest import FIX
from test_review_fixes_stage3 import BADGE, TABLE, KEY_VALUE, add, command, finishes, program, server, state, yes  # noqa

from rag import NotFound, mcp_client, mcp_sources, sources
from rag.mcp_client import McpError, connect


def stored(lib):
    return b"".join(p.read_bytes() for p in lib.store.folder.iterdir())


def test_one_operation_cannot_run_for_ever(monkeypatch, state):
    monkeypatch.setattr(mcp_client, "OPERATION_TIMEOUT", 3, raising=False)
    state[1](delay=1)

    def use():
        with connect(program("modern", {"FAKE_STATE": str(state[0])})) as s:
            for _ in range(15):
                s.read(BADGE)

    e = finishes(use)
    assert isinstance(e, McpError) and "took too long" in str(e)


def test_a_server_removed_while_asking_is_not_called(lib, base, yes, state, tmp_path):
    calls = tmp_path / "calls.txt"
    fake = add(lib, base, yes, state, FAKE_CALLS=str(calls))

    def answer(message):
        mcp_sources.delete_server(lib, base, fake["id"])
        return True

    with pytest.raises(NotFound):
        mcp_sources.add_tool(lib, base, fake["id"], "get_stock", {"warehouse": "north"}, answer)
    assert not calls.exists() and sources.list_sources(lib, base) == []


def test_a_program_that_cannot_be_contained_is_stopped(monkeypatch):
    started = []
    real = subprocess.Popen
    monkeypatch.setattr(mcp_client.subprocess, "Popen",
                        lambda *a, **k: started.append(real(*a, **k)) or started[-1])
    kernel = types.SimpleNamespace(
        CreateJobObjectW=lambda *a: 1, SetInformationJobObject=lambda *a: 1,
        AssignProcessToJobObject=lambda *a: 0, CloseHandle=lambda *a: 1)
    monkeypatch.setattr(mcp_client.ctypes, "WinDLL", lambda name: kernel)
    with pytest.raises(McpError, match="could not be contained"):
        with connect(program("legacy")):
            pass
    assert started[0].wait(5) is not None


def test_output_nobody_reads_is_limited_in_size(monkeypatch):
    monkeypatch.setattr(mcp_client, "MAX_QUEUED", 3_000_000, raising=False)
    running = mcp_client._Program([sys.executable, str(FIX / "fake_mcp.py"), "shout"], {})
    try:
        time.sleep(2)
        assert running.lines.qsize() <= 4
    finally:
        running.close()
    running.out.join(10)
    assert not running.out.is_alive()


@pytest.mark.parametrize("text,shown", [
    ("tool --api-key sk-abc123 --port 80", "tool --api-key •••• --port 80"),
    ('tool --token="two words" x', "tool --token=•••• x"),
    ("tool API_KEY=abc123", "tool API_KEY=••••"),
    ("https://h.example/mcp?apiKey=abc123&page=2", "https://h.example/mcp?apiKey=••••&page=2"),
    ('tool --header "Authorization: Bearer abc.def"', 'tool --header "Authorization: Bearer ••••'),
    ("tool --keyboard us --verbose --author sam", "tool --keyboard us --verbose --author sam"),
])
def test_keys_in_a_command_or_address_are_masked(text, shown):
    assert mcp_client.mask(text).startswith(shown)


def test_the_page_never_gets_a_key_typed_into_the_command(lib, base, yes):
    mcp_sources.add_server(lib, base, "Fake", yes,
                           command=command() + " --api-key sk-abc123XYZ789 --token=zz99secretvalue")
    [view] = mcp_sources.list_servers(lib, base)
    assert "sk-abc123XYZ789" not in view["target"] and "zz99secretvalue" not in view["target"]
    assert "--api-key ••••" in view["target"]
    assert "sk-abc123XYZ789" in yes.asked[0]  # the person allowing it sees exactly what will run


def test_a_key_given_to_a_tool_is_not_stored_readably(lib, base, server, yes, state):
    secret = "sk-abc123XYZ789"
    mcp_sources.add_tool(lib, base, server["id"], "get_stock", {"warehouse": "north", "api_key": secret}, yes)
    [source] = sources.list_sources(lib, base)
    [doc] = lib.documents(base)
    assert secret not in source.location and secret not in doc.name and "north" in source.location
    assert secret.encode() not in stored(lib)
    sources.refresh(lib, base, source.id)  # the key is still passed to the tool
    assert len(lib.documents(base)) == 1


def test_a_key_inside_an_office_file_is_blanked(lib, base, server, state):
    state[1](office=True)
    mcp_sources.add_resources(lib, base, server["id"], [TABLE])
    [doc] = lib.documents(base)
    text = str(lib.passages(base, doc.id))
    assert "door code is" in text and KEY_VALUE not in text
    assert KEY_VALUE.encode() not in stored(lib)
