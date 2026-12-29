import sys

import pytest
from conftest import FIX, H, KEY

from rag import confirm
from rag.indexer import Indexer
from rag.search import Search
from rag.server import create_app

KEY_VALUE = "s3cr3t-value"
SETUP = {"name": "Fake", "command": f'"{sys.executable}" "{FIX / "fake_mcp.py"}" modern', "env": {"FAKE_KEY": KEY_VALUE}}


@pytest.fixture
def api(lib, fake, base):
    from fastapi.testclient import TestClient

    allowed = []
    app = create_app(lib, Search(lib.store), fake, Indexer(lib, fake), 8766, KEY,
                     confirm=lambda message: allowed.append(message) or True)
    client = TestClient(app, base_url="http://127.0.0.1:8766", headers=H)
    client.url, client.asked = f"/api/bases/{base}/servers", allowed
    return client


def test_the_whole_flow(api, lib, base):
    replies = [api.post(api.url, json=SETUP)]
    server = replies[0].json()
    one = f"{api.url}/{server['id']}"
    assert server["kind"] == "program" and len(api.asked) == 1
    replies += [api.get(api.url), api.get(f"{one}/offers")]
    assert replies[-1].json()["tools"][0]["name"] == "get_stock"
    replies.append(api.post(f"{one}/resources", json={"uris": ["mem://notes/leave.md"]}))
    assert replies[-1].json()["added"] == 1
    replies.append(api.post(f"{one}/tools", json={"tool": "get_stock", "arguments": {"warehouse": "north"}}))
    assert replies[-1].json()["added"] == 1 and len(api.asked) == 2
    listed = api.get(f"/api/bases/{base}/sources")
    replies.append(listed)
    assert [s["kind"] for s in listed.json()["sources"]] == ["mcp", "mcp"]
    for source in listed.json()["sources"]:
        replies.append(api.post(f"/api/bases/{base}/sources/{source['id']}/refresh"))
        assert replies[-1].status_code == 200
    replies += [api.get(f"/api/bases/{base}/documents"), api.post(f"/api/bases/{base}/search", json={"question": "bolts"})]
    assert replies[-1].json()["sources"]
    assert all(KEY_VALUE not in r.text for r in replies)
    assert api.delete(one).status_code == 200 and lib.documents(base) == []


@pytest.mark.parametrize("path,body", [
    ("", {"command": "x"}), ("", {"name": "F", "command": 5}), ("", {"name": "F", "url": "http://example.com"}),
    ("/1/resources", {"uris": "mem://notes/leave.md"}), ("/1/tools", {"tool": "get_stock", "arguments": "north"}),
    ("/1/tools", {"arguments": {}}),
])
def test_bad_input_is_a_clear_400(api, path, body):
    api.post(api.url, json=SETUP)
    reply = api.post(api.url + path, json=body)
    assert reply.status_code == 400 and reply.json()["error"]


def test_unknown_server_is_404_and_a_key_is_needed(api):
    assert api.get(api.url + "/99/offers").status_code == 404
    assert api.get(api.url, headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_without_permission_nothing_is_added(client, base):
    url = f"/api/bases/{base}/servers"
    reply = client.post(url, json=SETUP, headers=H)
    assert reply.status_code == 400 and "not allowed" in reply.json()["error"]
    assert client.get(url, headers=H).json() == {"servers": []}


def test_the_real_window_is_the_default(lib, fake, base, monkeypatch):
    from fastapi.testclient import TestClient

    shown = []
    monkeypatch.setattr(confirm, "_box", lambda text: shown.append(text) and False)
    app = create_app(lib, Search(lib.store), fake, Indexer(lib, fake), 8766, KEY)
    TestClient(app, base_url="http://127.0.0.1:8766").post(f"/api/bases/{base}/servers", json=SETUP, headers=H)
    assert len(shown) == 1


def test_the_page_can_manage_servers(client):
    page, js = client.get("/").text, client.get("/app.js").text
    assert 'id="add-server"' in page and 'id="servers"' in page and 'name="token" type="password"' in page
    assert "a Windows window" in page
    assert "/servers" in js and "/offers" in js and "innerHTML" not in js
