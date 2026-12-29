import json
import sys

import pytest
from conftest import FIX

from rag import NotFound, Problem, confirm, mcp_sources, sources, vault
from rag.library import Library
from rag.search import Search
from rag.store import Store

KEY_VALUE = "s3cr3t-value"
COMMAND = f'"{sys.executable}" "{FIX / "fake_mcp.py"}" legacy'
LEAVE, BADGE, TABLE = "mem://notes/leave.md", "mem://notes/badge.txt", "mem://files/table.bin"


class Person:
    """Answers the confirmation window and remembers what it said."""

    def __init__(self, answer=True):
        self.answer, self.asked = answer, []

    def __call__(self, message):
        self.asked.append(message)
        return self.answer


@pytest.fixture
def yes():
    return Person()


@pytest.fixture
def state(tmp_path):
    path = tmp_path / "state.json"
    return path, lambda **values: path.write_text(json.dumps(values), encoding="utf-8")


@pytest.fixture
def server(lib, base, yes, state):
    return mcp_sources.add_server(lib, base, "Fake", yes, command=COMMAND,
                                  env={"FAKE_KEY": KEY_VALUE, "FAKE_STATE": str(state[0])})


def found(lib, base, words):
    return [h.text for h in Search(lib.store).find(base, words, None)]


def test_the_person_sees_the_exact_command_and_the_key_names(lib, base, yes, server):
    [message] = yes.asked
    assert "fake_mcp.py" in message and "legacy" in message and "FAKE_KEY" in message and KEY_VALUE not in message
    assert server == mcp_sources.list_servers(lib, base)[0]
    assert server["kind"] == "program" and server["env_names"] == ["FAKE_KEY", "FAKE_STATE"]
    assert KEY_VALUE not in json.dumps(server)


def test_declining_runs_nothing_and_saves_nothing(lib, base, tmp_path):
    pids = tmp_path / "pids"
    with pytest.raises(Problem, match="not allowed"):
        mcp_sources.add_server(lib, base, "Fake", Person(False), command=COMMAND, env={"FAKE_PIDFILE": str(pids)})
    assert not pids.exists() and mcp_sources.list_servers(lib, base) == []


def test_neither_the_key_nor_the_command_is_stored_readably(lib, base, server):
    stored = b"".join(p.read_bytes() for p in lib.store.folder.iterdir())
    assert KEY_VALUE.encode() not in stored and b"fake_mcp.py" not in stored


@pytest.mark.parametrize("kwargs,why", [
    (dict(name="Fake"), "command or an address"),
    (dict(name="Fake", command=COMMAND, url="https://a.example/mcp"), "command or an address"),
    (dict(name="a/b", command=COMMAND), "name"),
    (dict(name="Fake", command=COMMAND, env={"bad name": "x"}), "bad name"),
    (dict(name="Fake", command="no-such-program"), "no-such-program"),
    (dict(name="Fake", command=COMMAND, token="t"), "web address"),
    (dict(name="Fake", url="http://example.com/mcp"), "https://"),
    (dict(name="Fake", url="https://a.example/mcp", token="a\r\nb"), "access key"),
    (dict(name="Fake", command=COMMAND + " " + "x" * 3000), "too long"),
])
def test_bad_setups_are_refused_before_anyone_is_asked(lib, base, yes, kwargs, why):
    with pytest.raises(Problem, match=why):
        mcp_sources.add_server(lib, base, confirm=yes, **kwargs)
    assert yes.asked == [] and mcp_sources.list_servers(lib, base) == []


def test_a_server_that_does_not_work_is_not_saved(lib, base, yes):
    with pytest.raises(Problem, match="stopped"):
        mcp_sources.add_server(lib, base, "Fake", yes, command=COMMAND.replace("legacy", "crash"))
    assert mcp_sources.list_servers(lib, base) == []


def test_two_servers_cannot_share_a_name(lib, base, yes, server):
    with pytest.raises(Problem, match="already"):
        mcp_sources.add_server(lib, base, "fake", yes, command=COMMAND)


def test_offers_show_resources_and_tools(lib, base, server):
    offers = mcp_sources.offers(lib, base, server["id"])
    assert [r["uri"] for r in offers["resources"]] == [LEAVE, BADGE, TABLE]
    assert [(t["name"], t["readOnly"]) for t in offers["tools"]] == [("get_stock", True), ("fail", False)]
    assert offers["added"] == []


def test_chosen_resources_are_indexed(lib, base, server):
    report = mcp_sources.add_resources(lib, base, server["id"], [LEAVE, TABLE])
    assert (report.added, report.unreadable) == (2, 0)
    assert [d.name for d in lib.documents(base)] == ["Fake - Leave rules.md", "Fake - Stock table.csv"]
    assert "22 days" in found(lib, base, "paid leave")[0]
    assert "count = 7" in found(lib, base, "bolts")[0]  # read by the CSV reader, from a binary reply
    [a, b] = sources.list_sources(lib, base)
    assert (a.kind, a.location, a.last_error) == ("mcp", f"Fake · {LEAVE}", "")
    assert mcp_sources.offers(lib, base, server["id"])["added"] == [LEAVE, TABLE]


def test_refresh_adds_nothing_when_nothing_changed_and_updates_what_did(lib, base, server, state):
    mcp_sources.add_resources(lib, base, server["id"], [BADGE])
    [source] = sources.list_sources(lib, base)
    report = sources.refresh(lib, base, source.id)
    assert (report.added, report.updated, report.removed) == (0, 0, 0)
    state[1](badge="Visitor badges are kept at gate two.")
    assert sources.refresh(lib, base, source.id).updated == 1
    assert "gate two" in found(lib, base, "visitor badges")[0]
    assert mcp_sources.add_resources(lib, base, server["id"], [BADGE]).added == 0
    assert len(sources.list_sources(lib, base)) == 1 and len(lib.documents(base)) == 1


def test_a_resource_the_server_lost_keeps_its_copy_and_says_why(lib, base, server, state):
    mcp_sources.add_resources(lib, base, server["id"], [BADGE])
    [source] = sources.list_sources(lib, base)
    state[1](gone=[BADGE])
    with pytest.raises(Problem, match="Resource not found"):
        sources.refresh(lib, base, source.id)
    assert "Resource not found" in sources.list_sources(lib, base)[0].last_error
    assert found(lib, base, "visitor badges")


def test_one_unreadable_resource_does_not_stop_the_others(lib, base, server, state):
    state[1](gone=[BADGE])
    report = mcp_sources.add_resources(lib, base, server["id"], [BADGE, LEAVE])
    assert (report.added, report.unreadable) == (1, 1)
    assert [bool(s.last_error) for s in sources.list_sources(lib, base)] == [True, False]


def test_only_listed_resources_can_be_chosen(lib, base, server):
    for bad in (["mem://secret"], [], "mem://notes/leave.md", [5]):
        with pytest.raises(Problem):
            mcp_sources.add_resources(lib, base, server["id"], bad)


def test_a_tool_is_confirmed_once_and_its_result_saved(lib, base, server, yes):
    report = mcp_sources.add_tool(lib, base, server["id"], "get_stock", {"warehouse": "north"}, yes)
    assert report.added == 1
    message = yes.asked[-1]
    assert "get_stock" in message and '"warehouse": "north"' in message and "only reads" in message
    [doc] = lib.documents(base)
    assert doc.name == "Fake - get_stock (north).json" and doc.passages == 2
    assert [loc for loc, _ in lib.passages(base, doc.id)] == ["Record 1", "Record 2"]
    assert KEY_VALUE not in " ".join(t for _, t in lib.passages(base, doc.id))  # blanked even in content
    [source] = sources.list_sources(lib, base)
    asked = len(yes.asked)
    sources.refresh(lib, base, source.id)
    assert len(yes.asked) == asked and len(lib.documents(base)) == 1


def test_a_declined_tool_is_not_called_or_saved(lib, base, server):
    with pytest.raises(Problem, match="not allowed"):
        mcp_sources.add_tool(lib, base, server["id"], "get_stock", {"warehouse": "north"}, Person(False))
    assert sources.list_sources(lib, base) == [] and lib.documents(base) == []


def test_a_failing_or_unknown_tool_is_not_saved(lib, base, server, yes):
    with pytest.raises(Problem) as e:
        mcp_sources.add_tool(lib, base, server["id"], "fail", {}, yes)
    assert "Refused for key" in str(e.value) and KEY_VALUE not in str(e.value)
    for tool, args in (("nope", {}), ("get_stock", "north"), ("get_stock", {"warehouse": "x" * 5000})):
        with pytest.raises(Problem):
            mcp_sources.add_tool(lib, base, server["id"], tool, args, yes)
    assert sources.list_sources(lib, base) == []


def test_removing_a_server_removes_its_text(lib, base, server, yes):
    mcp_sources.add_resources(lib, base, server["id"], [LEAVE])
    mcp_sources.add_tool(lib, base, server["id"], "get_stock", {"warehouse": "north"}, yes)
    mcp_sources.delete_server(lib, base, server["id"])
    assert lib.documents(base) == [] and sources.list_sources(lib, base) == []
    assert mcp_sources.list_servers(lib, base) == [] and found(lib, base, "leave bolts") == []


def test_removing_a_source_or_knowledge_base_cleans_up(lib, base, server):
    mcp_sources.add_resources(lib, base, server["id"], [LEAVE])
    sources.delete_source(lib, base, sources.list_sources(lib, base)[0].id)
    assert lib.documents(base) == []
    lib.delete_base(base)
    with lib.store.tx() as db:
        assert db.execute("SELECT count(*) FROM servers").fetchone()[0] == 0


def test_a_server_belongs_to_one_knowledge_base(lib, base, server):
    other = lib.create_base("Other")
    for call in (lambda: mcp_sources.offers(lib, other, server["id"]),
                 lambda: mcp_sources.delete_server(lib, other, server["id"]),
                 lambda: mcp_sources.add_resources(lib, other, server["id"], [LEAVE])):
        with pytest.raises(NotFound):
            call()


def test_a_data_folder_from_another_account_says_what_to_do(lib, base, server, monkeypatch):
    mcp_sources.add_resources(lib, base, server["id"], [LEAVE])

    def locked(blob):
        raise Problem("Saved on another PC or Windows account. Remove it and add it again.")

    monkeypatch.setattr(vault, "unprotect", locked)
    assert "Remove it" in mcp_sources.list_servers(lib, base)[0]["target"]
    with pytest.raises(Problem, match="Remove it"):
        sources.refresh(lib, base, sources.list_sources(lib, base)[0].id)
    mcp_sources.delete_server(lib, base, server["id"])


def test_vault_round_trip_and_tampering():
    blob = vault.protect({"token": "abc123"})
    assert b"abc123" not in blob and vault.unprotect(blob) == {"token": "abc123"}
    with pytest.raises(Problem):
        vault.unprotect(blob[:-4] + b"0000")


def test_only_one_confirmation_window_at_a_time(monkeypatch):
    def box(text):
        with pytest.raises(Problem, match="already open"):
            confirm.ask_user("second")
        return True

    monkeypatch.setattr(confirm, "_box", box)
    assert confirm.ask_user("first") is True


def test_a_stage_two_database_gains_the_new_tables(tmp_path):
    store = Store(tmp_path / "old")
    with store.tx() as db:
        db.execute("DROP TABLE mcp_sources")
        db.execute("DROP TABLE servers")
        db.execute("PRAGMA user_version = 3")
    lib = Library(Store(tmp_path / "old"))
    assert mcp_sources.list_servers(lib, lib.create_base("B")) == []


def test_rows_sent_as_separate_blocks_still_become_records(lib, base, server, yes, state):
    state[1](blocks=True)
    mcp_sources.add_tool(lib, base, server["id"], "get_stock", {"warehouse": "north"}, yes)
    [doc] = lib.documents(base)
    assert doc.name.endswith(".json") and [loc for loc, _ in lib.passages(base, doc.id)] == ["Record 1", "Record 2"]
