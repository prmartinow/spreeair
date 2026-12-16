from secrets import token_urlsafe
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from spreeair import playback, speech
from spreeair.app import create_app


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("SPREEAIR_WEBHOOK_SECRET", raising=False)
    with TestClient(create_app()) as c:
        yield c


pytestmark = pytest.mark.usefixtures("rehearsal_clock")


def start(client, scenario="standard"):
    state = client.post("/api/calls", json={"scenario": scenario}).json()
    return "/api/calls/" + state["id"]


def test_private_simulator(client):
    assert "Passenger hotline" in client.get("/").text
    assert client.get("/assets/app.js").status_code == 200
    assert client.post("/api/calls", json={"scenario": "invalid"}).status_code == 422
    assert client.get("/api/calls/expired").status_code == 404
    assert client.post("/api/calls", headers={"Origin": "https://example.com"}, json={}).status_code == 403
    assert client.get("/", headers={"host": "example.com"}).status_code == 400
    assert client.post("/integrations/deepslate", json={}).status_code == 404


def test_replay_and_isolation(client):
    url, other = start(client, "seat_lost"), start(client)
    a = client.post(url + "/turn", json={"version": 0, "utterance": "4826"}).json()
    assert a["offer"]["id"] == "SP204"
    request = {"version": 1, "decision": a["decision"], "utterance": "Confirm flight"}
    b = client.post(url + "/turn", json=request).json()
    assert b["offer"]["id"] == "SP318" and not b["booking"]["receipt"]
    assert client.post(url + "/turn", json=request).status_code == 409
    request.update(version=2, decision=b["decision"])
    c = client.post(url + "/turn", json=request).json()
    assert c["booking"]["receipt"] == "TK-318"
    assert client.get(url).json() == c
    assert client.get(other).json()["booking"]["status"] == "unverified"


def test_audio_bound_to_latest_reply(client, monkeypatch):
    url = start(client)
    heard = []

    def synth(reply):
        heard.append(reply)
        return b"RIFF"

    monkeypatch.setattr(playback, "synthesize", synth)
    status = client.post(url + "/turn", json={"version": 0, "utterance": "4826"}).json()
    assert client.get(url + "/audio/0").status_code == 409
    response = client.get(url + "/audio/1")
    assert response.headers["content-type"] == "audio/wav"
    assert response.headers["cache-control"] == "no-store"
    assert heard == [status["reply"]]


def test_empty_or_invalid_clip_is_never_an_action(client):
    url = start(client)
    before = client.get(url).json()

    def clip(data):
        return client.post("/api/transcribe", content=data, headers={"Content-Type": "application/octet-stream"})

    assert clip(b"").json() == {"text": ""}
    assert clip(b"x").status_code == 422
    assert clip(bytes(speech.MAX_BYTES + 2)).status_code == 413
    assert client.post("/api/transcribe", json={}).status_code == 415
    assert client.get(url).json() == before


def test_hosted_tool_cannot_invent_approval(monkeypatch):
    secret = token_urlsafe()
    monkeypatch.setenv("SPREEAIR_WEBHOOK_SECRET", secret)
    with TestClient(create_app()) as client:
        envelope = dict(type="tool_webhook", name="spreeair_turn", callId=str(uuid4()),
                        sessionId="demo", transport={"type": "websocket"})

        def say(text):
            response = client.post(
                "/integrations/deepslate",
                json=dict(envelope, parameters={"utterance": text}),
                headers={"Authorization": "Bearer " + secret},
            )
            assert response.status_code == 200
            return response.text

        assert "SP 204" in say("4826")
        assert "I can’t verify approval" in say("please confirm flight")
        assert "CS-4826" in say("talk to a person")
        envelope["callId"] = str(uuid4())
        assert "four-digit" in say("please confirm flight")


def test_expired_card_and_audio_are_withdrawn(client, rehearsal_clock, monkeypatch):
    url = start(client)
    state = client.post(url + "/turn", json={"version": 0, "utterance": "4826"}).json()
    assert state["expires_in"] == 5400
    rehearsal_clock[0] = rehearsal_clock[0].replace(hour=19, minute=30)
    monkeypatch.setattr(playback, "synthesize", lambda _: pytest.fail("obsolete audio"))
    assert client.get(url + "/audio/1").status_code == 409
    current = client.get(url).json()
    assert current["version"] == 2 and not current["offer"] and not current["decision"]
    assert "SP 204" not in current["reply"]
    assert current["booking"]["attempts"] == 0
