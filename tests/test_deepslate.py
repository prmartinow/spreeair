from secrets import token_urlsafe
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spreeair.deepslate import install


PATH = "/integrations/deepslate"


def payload(**changes):
    return {
        "type": "tool_webhook",
        "name": "spreeair_turn",
        "callId": str(uuid4()),
        "sessionId": "session-a",
        "transport": {"type": "websocket"},
        "parameters": {"utterance": "What about my bag?"},
        **changes,
    }


@pytest.fixture
def bridge(monkeypatch):
    secret = token_urlsafe()
    monkeypatch.setenv("SPREEAIR_WEBHOOK_SECRET", secret)
    calls = []

    def handle(key, text):
        calls.append((key, text))
        return {"reply": "I can check.", "phase": "internal"}

    app = FastAPI()
    install(app, handle)
    with TestClient(app) as client:
        yield client, {"Authorization": f"Bearer {secret}"}, calls


@pytest.mark.parametrize("secret", [None, "  "])
def test_disabled(monkeypatch, secret):
    monkeypatch.delenv("SPREEAIR_WEBHOOK_SECRET", raising=False)
    if secret is not None:
        monkeypatch.setenv("SPREEAIR_WEBHOOK_SECRET", secret)
    app = FastAPI()
    install(app, lambda *_: pytest.fail("disabled"))
    with TestClient(app) as client:
        assert client.post(PATH, json=payload()).status_code == 404


def test_rejects_unauthenticated_calls(bridge):
    client, _, calls = bridge
    for headers in [{}, {"Authorization": f"Bearer {token_urlsafe()}"}]:
        assert client.post(PATH, headers=headers, json=payload()).status_code == 401
    assert not calls


def test_scopes_by_provider_call_and_session(bridge):
    client, headers, calls = bridge
    first = payload()
    sip = {"type": "sip", "callingNumber": "anonymous"}
    for body in [first, dict(first, transport=sip), payload(), dict(first, sessionId="session-b")]:
        result = client.post(PATH, headers=headers, json=body)
        assert result.status_code == 200
        assert result.headers["content-type"].startswith("text/plain")
        assert result.text == "I can check."
    assert calls[0] == calls[1]
    assert len({key for key, _ in calls}) == 3
    for key, text in calls:
        assert key.startswith("deepslate:")
        assert text == "What about my bag?"


@pytest.mark.parametrize("change", [
    {"name": "rebook"},
    {"type": "call_event"},
    {"callId": "invalid"},
    {"sessionId": "  "},
    {"parameters": {"utterance": " "}},
    {"parameters": {"utterance": True}},
    {"parameters": {"utterance": "a" * 1001}},
    {"parameters": {"utterance": "Hi", "confirmed": True}},
])
def test_invalid_input_never_reaches_handler(bridge, change):
    client, headers, calls = bridge
    assert client.post(PATH, headers=headers, json=payload(**change)).status_code == 422
    assert not calls
