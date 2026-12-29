def test_page_is_served_and_never_uses_innerhtml(client):
    page = client.get("/")
    assert page.status_code == 200 and "app.js" in page.text
    assert page.headers["content-security-policy"].startswith("default-src 'self'")
    js = client.get("/app.js").text
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js
    assert client.get("/style.css").status_code == 200


def test_settings_has_the_ai_switch_and_says_what_it_means(client):
    page = client.get("/").text
    assert 'name="ai_access" type="checkbox"' in page
    assert "AI tools may read this knowledge base" in page and "leaves this PC" in page
    assert "ai_access" in client.get("/app.js").text


def test_settings_has_the_cag_switch_and_says_what_it_costs(client):
    page = client.get("/").text
    assert 'name="cag" type="checkbox"' in page
    assert "about 8 pages" in page and "few minutes" in page
    js = client.get("/app.js").text
    assert "elements.cag.checked" in js and 'a.mode === "cag"' in js
