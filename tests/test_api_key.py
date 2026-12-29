import pytest

from conftest import KEY, H
from rag.server import access_key

CALLS = [("get", "/api/bases"), ("post", "/api/bases"), ("patch", "/api/bases/1"), ("delete", "/api/bases/1"),
         ("get", "/api/models"), ("post", "/api/bases/1/ask"), ("post", "/api/bases/1/files?name=a.txt"),
         ("get", "/api/nothing")]
WRONG = [{}, {"X-RAG": "1"}, {"Authorization": "Bearer wrong"}, {"Authorization": KEY},
         {"Authorization": b"Bearer \xe9\xe9"}]


@pytest.mark.parametrize("method,path", CALLS)
@pytest.mark.parametrize("headers", WRONG)
def test_api_refuses_without_the_key(client, lib, base, method, path, headers):
    r = client.request(method.upper(), path, headers=headers)
    assert r.status_code == 401
    assert [b.name for b in lib.list_bases()] == ["Test"]


def test_key_is_all_a_program_needs(client):
    assert client.post("/api/bases", json={"name": "HR"}, headers=H).status_code == 200
    assert client.get("/api/bases", headers=H).json()["bases"][0]["name"] == "HR"


@pytest.mark.parametrize("path", ["/", "/app.js", "/style.css"])
def test_page_files_need_no_key(client, path):
    assert client.get(path).status_code == 200


@pytest.mark.parametrize("extra", [{"Host": "evil.example"}, {"Origin": "http://evil.example"}])
def test_key_does_not_open_the_door_to_other_sites(client, extra):
    assert client.get("/api/bases", headers={**H, **extra}).status_code == 403


def test_access_key_is_made_once(tmp_path):
    first = access_key(tmp_path)
    assert len(first) >= 32 and access_key(tmp_path) == first
    assert (tmp_path / "api-key.txt").read_text().strip() == first


def test_an_emptied_key_file_gets_a_new_key(tmp_path):
    (tmp_path / "api-key.txt").write_text("\n")
    assert len(access_key(tmp_path)) >= 32


def test_browser_is_not_opened_when_the_port_is_taken():
    import socket

    import run
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        assert not run.port_free(taken.getsockname()[1])
