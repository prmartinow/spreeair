"""Offline test of the call boundary. No provider, real passenger or microphone."""
import asyncio
import hashlib
import secrets

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from spreeair.live_app import make_app

HOST = "hotline.example"
ORIGIN = "https://" + HOST
SOCKET = "wss://" + HOST + "/live/api/live"


@pytest.fixture
def client(monkeypatch):
    code = secrets.token_urlsafe(24)
    monkeypatch.setenv("SPREEAIR_PUBLIC_HOST", HOST)
    monkeypatch.setenv("SPREEAIR_CODE_SHA256", hashlib.sha256(code.encode()).hexdigest())

    async def simulated(ws, factory, *, allow_writes, limit):
        assert not allow_writes and 0 < limit <= 270
        await ws.send_json({"type": "ready"})
        msg = await ws.receive()
        if msg.get("bytes") == b"closed":
            await ws.close()

    app = make_app(simulated, None)
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as http:
        yield http, code


def login(client):
    http, code = client
    res = http.post("/live/login", headers={"Origin": ORIGIN}, data={"code": code})
    assert res.status_code == 303 and res.headers["location"] == "/live/"
    assert "Path=/live/" in res.headers["set-cookie"]
    cookie = res.headers["set-cookie"].split(";")[0]
    return {"origin": ORIGIN, "cookie": cookie}


def test_separate_competition_gate(client):
    http, code = client
    assert "Zugangscode" in http.get("/live/").text
    assert http.get("/live/assets/live.js").status_code == 401
    assert http.post("/login", headers={"Origin": ORIGIN}, data={"code": code}).status_code == 401
    with pytest.raises(WebSocketDisconnect):
        with http.websocket_connect(SOCKET, headers={"origin": ORIGIN}):
            pytest.fail("anonymous socket opened")
    headers = login(client)
    assert 'id="consent"' in http.get("/live/", headers=headers).text
    assert http.get("/live/assets/live.js", headers=headers).status_code == 200
    assert http.get("/live/assets/app.js", headers=headers).status_code == 404


def test_socket_handshake_rejects_bad_origin_cookie_host_and_scheme(client):
    http, _ = client
    headers = login(client)
    for url, overrides in [
        (SOCKET, {"origin": "null"}), (SOCKET, {"origin": "https://foreign.example"}),
        (SOCKET, {"cookie": "invalid"}), (SOCKET, {"host": "foreign.example"}),
        (SOCKET.replace("wss:", "ws:"), {}), (SOCKET + "?code=x", {}),
    ]:
        with pytest.raises(WebSocketDisconnect):
            with http.websocket_connect(url, headers=headers | overrides):
                pytest.fail("invalid socket opened")


def test_only_one_call_at_a_time(client):
    http, _ = client
    headers = login(client)
    with http.websocket_connect(SOCKET, headers=headers) as a:
        assert a.receive_json()["type"] == "ready"
        with http.websocket_connect(SOCKET, headers=headers) as b:
            assert b.receive_json()["type"] == "error"
        a.send_bytes(bytes(640))
        with pytest.raises(WebSocketDisconnect):
            a.receive_json()


def test_audio_frames_and_interruption():
    pytest.importorskip("livekit.agents")
    from livekit import rtc
    from spreeair.stream import Speaker

    async def run():
        packets = []
        speaker = Speaker(packets.append)
        frame = rtc.AudioFrame(bytes(960), 24000, 1, 480)
        await speaker.capture_frame(frame)
        speaker.flush()
        result = await asyncio.wait_for(speaker.wait_for_playout(), 0.5)
        assert not result.interrupted and result.playback_position == 0.02
        await speaker.capture_frame(frame)
        speaker.clear_buffer()
        result = await asyncio.wait_for(speaker.wait_for_playout(), 0.5)
        assert result.interrupted and result.playback_position <= 0.02
        assert packets == [bytes(960), bytes(960), {"type": "clear"}]

    asyncio.run(run())


def test_transport_already_closed(client):
    http, _ = client
    headers = login(client)
    with http.websocket_connect(SOCKET, headers=headers) as ws:
        ws.receive_json()
        ws.send_bytes(b"closed")
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    with http.websocket_connect(SOCKET, headers=headers) as ws:
        assert ws.receive_json()["type"] == "ready"
