import sqlite3

import pytest

from conftest import H
from rag import Problem
from rag.library import Library
from rag.store import Store


def test_switch_is_off_until_turned_on(lib, base):
    assert lib.get_base(base).ai_access is False
    assert lib.update_base(base, ai_access=True).ai_access is True
    assert lib.list_bases()[0].ai_access is True
    assert lib.update_base(base, ai_access=False).ai_access is False


@pytest.mark.parametrize("value", ["yes", 1, None])
def test_switch_takes_only_true_or_false(lib, base, value):
    with pytest.raises(Problem):
        lib.update_base(base, ai_access=value)


def test_stage_1_data_opens_with_every_switch_off(tmp_path):
    old = Store(tmp_path)
    Library(old).create_base("HR")
    with sqlite3.connect(old.path) as db:
        db.execute("ALTER TABLE bases DROP COLUMN ai_access")
        db.execute("PRAGMA user_version = 0")  # stage 1 never set it
    [base] = Library(Store(tmp_path)).list_bases()
    assert (base.name, base.ai_access) == ("HR", False)


def test_switch_through_the_api(client):
    made = client.post("/api/bases", json={"name": "HR"}, headers=H).json()
    assert made["ai_access"] is False
    r = client.patch(f"/api/bases/{made['id']}", json={"ai_access": True}, headers=H)
    assert r.json()["ai_access"] is True
