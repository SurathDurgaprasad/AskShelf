"""Refresh on a schedule, and pictures returned by tools."""
import shutil
import sqlite3
import time

import pytest
from conftest import H
from test_review_fixes_stage3 import add, server, state, yes  # noqa

from rag import Problem, mcp_sources, ocr, sources
from rag.indexer import Indexer
from rag.store import Store


@pytest.fixture
def folder(lib, base, tmp_path):
    path = tmp_path / "docs"
    path.mkdir()
    (path / "a.txt").write_text("alpha")
    sources.add_folder(lib, base, str(path))
    return path


def names(lib, base):
    return [d.name for d in lib.documents(base)]


def test_nothing_is_refreshed_unless_switched_on(lib, base, folder):
    (folder / "b.txt").write_text("beta")
    assert sources.refresh_due(lib, now=time.time() + 10 * 24 * 3600) == 0 and names(lib, base) == ["a.txt"]


def test_a_source_is_refreshed_when_its_time_comes(lib, base, folder):
    lib.update_base(base, refresh_hours=1)
    sources.refresh_due(lib)  # the first pass after switching it on
    (folder / "b.txt").write_text("beta")
    assert sources.refresh_due(lib) == 0 and names(lib, base) == ["a.txt"]
    assert sources.refresh_due(lib, now=time.time() + 3601) == 1 and names(lib, base) == ["a.txt", "b.txt"]


def test_a_failing_source_waits_for_its_next_turn(lib, base, folder):
    lib.update_base(base, refresh_hours=1)
    shutil.rmtree(folder)
    later = time.time() + 3601
    assert sources.refresh_due(lib, now=later) == 1
    assert "not reachable" in sources.list_sources(lib, base)[0].last_error
    assert sources.refresh_due(lib, now=time.time()) == 0 and names(lib, base) == ["a.txt"]


@pytest.mark.parametrize("value", [-1, 169, True, "1", 1.5])
def test_the_schedule_setting_is_checked(lib, base, value):
    with pytest.raises(Problem):
        lib.update_base(base, refresh_hours=value)


def test_the_schedule_is_set_through_the_api(client):
    b = client.post("/api/bases", json={"name": "HR"}, headers=H).json()["id"]
    assert client.patch(f"/api/bases/{b}", json={"refresh_hours": 24}, headers=H).json()["refresh_hours"] == 24


def test_the_scheduler_runs_by_itself(lib, base, folder, fake):
    lib.update_base(base, refresh_hours=1)
    (folder / "b.txt").write_text("beta")
    with lib.store.tx() as db:
        db.execute("UPDATE sources SET refreshed_at = refreshed_at - 3601")  # as if an hour had passed
    scheduler = sources.Scheduler(lib, Indexer(lib, fake), every=0.05)
    scheduler.start()
    try:
        end = time.monotonic() + 10
        while len(names(lib, base)) < 2 and time.monotonic() < end:
            time.sleep(0.05)
        assert names(lib, base) == ["a.txt", "b.txt"]
    finally:
        scheduler.stop()


def test_a_database_from_before_gains_the_new_columns(tmp_path):
    store = Store(tmp_path)
    with sqlite3.connect(store.path) as db:
        db.execute("ALTER TABLE bases DROP COLUMN refresh_hours")
        db.execute("ALTER TABLE sources DROP COLUMN refreshed_at")
        db.execute("PRAGMA user_version = 4")
    with Store(tmp_path).tx() as db:
        db.execute("SELECT refresh_hours FROM bases")
        db.execute("SELECT refreshed_at FROM sources")


@pytest.fixture
def reading(monkeypatch):
    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(ocr, "image_text", lambda png: "The chart shows 41 pallets.")


@pytest.mark.parametrize("how,documents", [("only", 1), ("with text", 2)])
def test_pictures_from_a_tool_are_read(lib, base, server, state, yes, reading, how, documents):
    state[1](pictures=how)
    report = mcp_sources.add_tool(lib, base, server["id"], "get_stock", {"warehouse": "north"}, yes)
    assert (report.added, report.unreadable) == (documents, 0)
    found = [str(lib.passages(base, d.id)) for d in lib.documents(base)]
    assert any("41 pallets" in text for text in found)
