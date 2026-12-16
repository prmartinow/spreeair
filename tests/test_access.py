"""Private rehearsal checks with disposable, randomly generated credentials."""

from hashlib import sha256
from secrets import token_urlsafe

import pytest
from fastapi.testclient import TestClient

from spreeair import access
from spreeair.speech import MAX_BYTES


HOST = "hotline.example"
ORIGIN = "https://" + HOST


@pytest.fixture
def code(monkeypatch):
    value = token_urlsafe(24)
    monkeypatch.setenv("SPREEAIR_PUBLIC_HOST", HOST)
    monkeypatch.delenv("SPREEAIR_PUBLIC_PATH", raising=False)
    monkeypatch.setenv("SPREEAIR_CODE_SHA256", sha256(value.encode()).hexdigest())
    monkeypatch.delenv("SPREEAIR_WEBHOOK_SECRET", raising=False)
    return value


@pytest.fixture
def client(code):
    with TestClient(access.create_app(), base_url=ORIGIN, follow_redirects=False) as c:
        yield c


def submit(client, code):
    return client.post("/login", data={"code": code}, headers={"Origin": ORIGIN})


@pytest.mark.parametrize(("name", "value"), [
    ("SPREEAIR_CODE_SHA256", None), ("SPREEAIR_CODE_SHA256", "incomplete"),
    ("SPREEAIR_CODE_SHA256", sha256(b"").hexdigest()),
    ("SPREEAIR_PUBLIC_HOST", None), ("SPREEAIR_PUBLIC_HOST", ORIGIN),
    ("SPREEAIR_PUBLIC_HOST", "*.example"), ("SPREEAIR_PUBLIC_HOST", HOST + "/"),
    ("SPREEAIR_PUBLIC_PATH", ""), ("SPREEAIR_PUBLIC_PATH", "/demo"),
    ("SPREEAIR_PUBLIC_PATH", "//other/"), ("SPREEAIR_PUBLIC_PATH", "/../"),
    ("SPREEAIR_PUBLIC_PATH", "/path/sub/"), ("SPREEAIR_PUBLIC_PATH", "/web%2fother/"),
])
def test_bad_configuration_fails_closed(code, monkeypatch, name, value):
    if value is None:
        monkeypatch.delenv(name)
    else:
        monkeypatch.setenv(name, value)
    with pytest.raises(RuntimeError, match=name):
        access.create_app()


def test_only_the_entry_page_is_public(client):
    page = client.get("/")
    assert "Entry code" in page.text and "Passenger hotline" not in page.text
    assert "<script" not in page.text and "/assets/" not in page.text
    assert page.headers["cache-control"] == "no-store"
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    for path in ("/assets/app.js", "/assets/index.html", "/api/calls/missing", "/docs"):
        assert client.get(path).status_code == 401
    for path in ("/api/calls", "/api/transcribe", "/integrations/deepslate"):
        assert client.post(path, headers={"Origin": ORIGIN}).status_code == 401
    assert client.get("/login").status_code == 405


def test_reject_insecure_transport_and_wrong_host(client):
    assert client.get("http://" + HOST, headers={"X-Forwarded-Proto": "https"}).status_code == 400
    assert client.get("/", headers={"host": "other.example"}).status_code == 400


def test_entry_code_only_in_same_origin_form(client, code):
    for headers in ({}, {"Origin": "https://other.example"}, {"Origin": "null"}):
        assert client.post("/login", headers=headers, data={"code": code}).status_code == 403
    assert client.post("/login", json={"code": code}, headers={"Origin": ORIGIN}).status_code == 400
    assert submit(client, "x" * 2048).status_code == 413
    wrong = token_urlsafe()
    denied = submit(client, wrong)
    assert denied.status_code == 401 and wrong not in denied.text
    assert not client.cookies


def test_expiring_host_only_session_and_csrf(client, code, monkeypatch):
    monkeypatch.setattr(access, "monotonic", lambda: 1)
    response = submit(client, code)
    assert response.status_code == 303 and response.headers["location"] == "/"
    cookie = response.headers["set-cookie"].lower()
    assert "domain=" not in cookie and code.lower() not in cookie
    assert all(v in cookie for v in ("__host-", "path=/", "secure", "httponly", "samesite=strict"))
    assert "Passenger hotline" in client.get("/").text
    assert client.get("/assets/app.js").status_code == 200
    assert client.post("/api/calls", json={}).status_code == 403
    assert client.post("/api/calls", json={}, headers={"Origin": "https://other.example"}).status_code == 403
    assert client.post("/api/calls", json={}, headers={"Origin": ORIGIN}).status_code == 200
    monkeypatch.setattr(access, "monotonic", lambda: 1 + access.LIFETIME)
    assert client.get("/assets/app.js").status_code == 401
    assert "Entry code" in client.get("/").text


def test_bad_attempts_limited_and_expire(client, code, monkeypatch):
    monkeypatch.setattr(access, "monotonic", lambda: 1)
    for _ in range(5):
        assert submit(client, "incorrect").status_code == 401
    assert submit(client, code).status_code == 429
    monkeypatch.setattr(access, "monotonic", lambda: 62)
    assert submit(client, code).status_code == 303


def test_hosted_request_limits(client, code):
    assert submit(client, code).status_code == 303
    client.headers["origin"] = ORIGIN
    for path in ("/api/calls", "/api/calls/any/turn"):
        assert client.post(path, content=b"x" * 8193).status_code == 413
    assert client.post("/api/transcribe", content=bytes(MAX_BYTES + 1)).status_code == 413
    for _ in range(60):
        assert client.post("/api/transcribe", content=b"x").status_code == 415
    assert client.post("/api/transcribe", content=b"x").status_code == 429


def test_prefix_stripped_by_proxy_scopes_login_assets_and_session(code, monkeypatch):
    monkeypatch.setenv("SPREEAIR_PUBLIC_PATH", "/demo/")

    # Mirror a proxy that forwards only the contents of the demo directory.
    demo = access.create_app()

    async def proxy(scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith("/demo/"):
            path = scope["path"].removeprefix("/demo")
            scope = {**scope, "path": path, "raw_path": path.encode()}
        await demo(scope, receive, send)

    with TestClient(proxy, base_url=ORIGIN, follow_redirects=False) as c:
        c.headers["origin"] = ORIGIN
        page = c.get("/demo/")
        assert 'action="/demo/login"' in page.text
        login = c.post("/demo/login", data={"code": code})
        assert login.status_code == 303 and login.headers["location"] == "/demo/"
        cookie = login.headers["set-cookie"]
        assert cookie.startswith("__Secure-spreeair=")
        assert "Path=/demo/" in cookie and "domain=" not in cookie.lower()
        assert all(v in cookie.lower() for v in ("secure", "httponly", "samesite=strict"))
        assert "Entry code" in c.get("/").text
        assert c.get("/assets/app.js").status_code == 401
        home = c.get("/demo/").text
        assert 'src="./assets/app.js"' in home and 'href="./assets/style.css"' in home
        assert c.get("/demo/assets/app.js").status_code == 200
        call = c.post("/demo/api/calls", json={}).json()
        assert c.get("/demo/api/calls/" + call["id"]).status_code == 200
        assert c.get("/api/calls/" + call["id"]).status_code == 401
        assert c.post("/demo/api/calls/", json={}).status_code == 404
