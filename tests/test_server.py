from conftest import H


def make(client, name="HR"):
    return client.post("/api/bases", json={"name": name}, headers=H).json()["id"]


def test_create_upload_ask(client, fake):
    b = make(client)
    r = client.post(f"/api/bases/{b}/files?name=a.txt", content=b"Leave is 22 days.", headers=H)
    assert r.status_code == 200 and r.json()["status"] == "ready"
    fake.reply = "Leave is 22 days [1]."
    r = client.post(f"/api/bases/{b}/ask", json={"question": "How many days of leave?"}, headers=H).json()
    assert r["status"] == "answered" and r["sources"][0]["name"] == "a.txt"


def test_documents_passages_settings_and_delete(client):
    b = make(client)
    d = client.post(f"/api/bases/{b}/files?name=a.txt", content=b"hello", headers=H).json()["id"]
    assert client.get(f"/api/bases/{b}/documents", headers=H).json()["documents"][0]["passages"] == 1
    assert client.get(f"/api/bases/{b}/documents/{d}/passages", headers=H).json()["passages"] == [["Line 1", "hello"]]
    assert client.patch(f"/api/bases/{b}", json={"tone": "formal"}, headers=H).json()["tone"] == "formal"
    assert client.delete(f"/api/bases/{b}/documents/{d}", headers=H).status_code == 200
    assert client.delete(f"/api/bases/{b}", headers=H).status_code == 200
    assert client.get("/api/bases", headers=H).json()["bases"] == []


def test_models_listed(client):
    assert "qwen3-vl:4b-instruct" in client.get("/api/models", headers=H).json()["models"]


def test_errors_are_messages(client):
    make(client)
    r = client.post("/api/bases", json={"name": "HR"}, headers=H)
    assert r.status_code == 400 and r.json()["error"]
    r = client.post("/api/bases", json={}, headers=H)
    assert r.status_code == 400 and r.json()["error"]


def test_other_host_refused(client):
    assert client.get("/api/bases", headers={**H, "Host": "evil.test:8766"}).status_code == 403


def test_other_origin_refused(client):
    r = client.post("/api/bases", json={"name": "x"}, headers={**H, "Origin": "https://evil.test"})
    assert r.status_code == 403


def test_oversize_upload_refused(client, lib):
    b = make(client)
    r = client.post(f"/api/bases/{b}/files?name=a.txt", content=b"x" * (50 * 1024 * 1024 + 1), headers=H)
    assert r.status_code == 413 and lib.documents(b) == []


def test_unknown_base_is_404(client):
    assert client.get("/api/bases/999/documents", headers=H).status_code == 404
