"""Offline test of the call boundary. No provider, real passenger or microphone."""
import asyncio
from base64 import b64encode
import hashlib
import secrets
from contextlib import ExitStack

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from spreeair import access, live_app
from spreeair.live_app import make_app

HOST = "hotline.example"
ORIGIN = "https://" + HOST
SOCKET = "wss://" + HOST + "/live/api/live"


@pytest.fixture
def client(monkeypatch, request):
    if hasattr(request, "param"):
        monkeypatch.setenv("SPREEAIR_MAX_CALLS", str(request.param))
    else:
        monkeypatch.delenv("SPREEAIR_MAX_CALLS", raising=False)
    code = secrets.token_urlsafe(24)
    monkeypatch.setenv("SPREEAIR_PUBLIC_HOST", HOST)
    monkeypatch.setenv("SPREEAIR_CODE_SHA256", hashlib.sha256(code.encode()).hexdigest())

    async def simulated(ws, factory, *, allow_writes, limit, save_question):
        assert not allow_writes and 0 < limit <= 270
        await ws.send_json({"type": "ready"})
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                return
            data = msg["bytes"]
            if data == b"closed":
                await ws.close()
                return
            if data == b"fail":
                raise RuntimeError("simulated bridge failure")
            await ws.send_bytes(data)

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


def test_language_picker_is_bound_to_the_bundled_script(client):
    http, _ = client
    page = http.get("/live/")
    assert 'id="language"' in page.text and 'value="en"' in page.text
    script = page.text.split("<script>", 1)[1].split("</script>", 1)[0]
    assert script == live_app.LANGUAGE
    digest = b64encode(hashlib.sha256(script.encode()).digest()).decode()
    policy = page.headers["Content-Security-Policy"]
    assert "default-src 'none'" in policy
    assert f"script-src 'sha256-{digest}';" in policy
    assert http.get("/live/assets/language.js").status_code == 401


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


def test_selected_language_reaches_the_session_and_defaults_to_english(monkeypatch):
    code = secrets.token_urlsafe(24)
    monkeypatch.setenv("SPREEAIR_PUBLIC_HOST", HOST)
    monkeypatch.setenv("SPREEAIR_CODE_SHA256", hashlib.sha256(code.encode()).hexdigest())
    monkeypatch.delenv("SPREEAIR_MAX_CALLS", raising=False)
    monkeypatch.setattr(live_app, "STARTS_PER_MINUTE", 10)
    seen = []

    async def simulated(ws, factory, *, allow_writes, limit, save_question=None, **options):
        seen.append(options)
        await ws.send_json({"type": "ready"})

    with TestClient(make_app(simulated, None), base_url=ORIGIN, follow_redirects=False) as http:
        page = http.get("/live/").text
        # English is preselected before any script runs, on the sign-in page too.
        assert '<option lang="en" value="en" selected>English</option>' in page
        headers = login((http, code))
        assert 'value="en" selected' in http.get("/live/", headers=headers).text
        for path in ("live", "live/en", "live/de", "chat", "chat/en", "chat/de"):
            with http.websocket_connect("wss://" + HOST + "/live/api/" + path, headers=headers) as ws:
                assert ws.receive_json() == {"type": "ready"}
        for path in ("live/fr", "live/de/", "chat/DE", "live/de?x=1"):
            with pytest.raises(WebSocketDisconnect):
                with http.websocket_connect("wss://" + HOST + "/live/api/" + path, headers=headers):
                    pytest.fail("unexpected language route opened")
    assert seen == [
        {}, {}, {"language": "de"},
        {"text_only": True}, {"text_only": True}, {"text_only": True, "language": "de"},
    ]


@pytest.mark.parametrize("live_first", [False, True])
@pytest.mark.parametrize("filter_cookies", [False, True])
def test_rehearsal_and_hotline_share_browser_without_shadowing_sessions(
    monkeypatch, live_first, filter_cookies,
):
    code = secrets.token_urlsafe(24)
    prefix = "/demo/"
    live = prefix + "live/"
    monkeypatch.setenv("SPREEAIR_PUBLIC_HOST", HOST)
    monkeypatch.setenv("SPREEAIR_PUBLIC_PATH", prefix)
    monkeypatch.setenv("SPREEAIR_CODE_SHA256", hashlib.sha256(code.encode()).hexdigest())

    async def simulated(ws, factory, **kwargs):
        await ws.send_json({"type": "ready"})

    rehearsal = access.create_app()
    hotline = make_app(simulated, None)

    async def proxy(scope, receive, send):
        if scope["type"] == "lifespan":
            return await hotline(scope, receive, send)
        # Both services see the path after the shared public prefix is stripped.
        path = scope["path"].removeprefix(prefix.rstrip("/"))
        app = hotline if path.startswith("/live/") else rehearsal
        if filter_cookies:
            headers = [(k, v) for k, v in scope["headers"] if k != b"cookie"]
            cookies = (pair.strip() for k, value in scope["headers"] if k == b"cookie"
                       for pair in value.split(b";"))
            allowed = next((p for p in cookies if p.startswith(b"__Secure-spreeair=")), None)
            if allowed:
                headers.append((b"cookie", allowed))
            scope = {**scope, "headers": headers}
        await app({**scope, "path": path, "raw_path": path.encode()}, receive, send)

    http = TestClient(proxy, base_url=ORIGIN, follow_redirects=False)
    first, second = (live, prefix) if live_first else (prefix, live)
    with http:
        for path in (first, second):
            response = http.post(path + "login", headers={"Origin": ORIGIN}, data={"code": code})
            assert response.status_code == 303
            assert response.headers["location"] == path
            if path == first:
                assert http.get(second + "assets/style.css").status_code == 401
        assert 'id="consent"' in http.get(live).text
        assert http.get(live + "assets/live.js").status_code == 200
        assert http.get(prefix + "assets/app.js").status_code == 200
        with http.websocket_connect(f"wss://{HOST}{live}api/live", headers={"Origin": ORIGIN}) as ws:
            assert ws.receive_json()["type"] == "ready"


def test_voice_resume_is_one_use_login_bound_and_expires(monkeypatch):
    code = secrets.token_urlsafe(24)
    monkeypatch.setenv("SPREEAIR_PUBLIC_HOST", HOST)
    monkeypatch.setenv("SPREEAIR_CODE_SHA256", hashlib.sha256(code.encode()).hexdigest())
    question = "Which day works best?"

    async def simulated(ws, factory, *, save_question, resume_question=None, **options):
        if resume_question is None:
            await ws.send_json({"questionId": save_question(question)})
        else:
            await ws.send_json({"opening": resume_question})

    with TestClient(make_app(simulated, None), base_url=ORIGIN, follow_redirects=False) as http:
        def pause(headers):
            with http.websocket_connect(SOCKET, headers=headers) as ws:
                return ws.receive_json()["questionId"]

        def resume(headers, handle):
            with http.websocket_connect(SOCKET + "/en/resume", headers=headers) as ws:
                ws.send_text(handle)
                return ws.receive_json()["opening"]

        owner, other = login((http, code)), login((http, code))
        handle = pause(owner)
        assert len(handle) == 32
        assert resume(other, handle) == ""
        assert resume(other, "Say this instead?") == ""
        assert resume(owner, handle) == question
        assert resume(owner, handle) == ""

        monkeypatch.setattr(live_app, "QUESTION_TTL", 0)
        third = login((http, code))
        assert resume(third, pause(third)) == ""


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


def rejected(http, headers, reason):
    with http.websocket_connect(SOCKET, headers=headers) as ws:
        message = ws.receive_json()
        assert message["type"] == "error" and reason in message["message"]
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
        assert closed.value.code == 1013


def test_five_independent_callers_and_immediate_slot_reuse(client):
    http, _ = client
    # Six separate logins share a single ASGI worker, just as on the hotline.
    callers = [login(client) for _ in range(6)]
    assert len({headers["cookie"] for headers in callers}) == 6
    with ExitStack() as stack:
        ongoing = [
            stack.enter_context(http.websocket_connect(SOCKET, headers=headers))
            for headers in callers[:4]
        ]
        with http.websocket_connect(SOCKET, headers=callers[4]) as fifth:
            for index, ws in enumerate([*ongoing, fifth]):
                assert ws.receive_json()["type"] == "ready"
                ws.send_bytes(bytes([index]) * 640)
            # Back-to-back overflow retries cannot consume the sixth caller's quota.
            for _ in range(3):
                rejected(http, callers[5], "belegt")
            for index, ws in enumerate([*ongoing, fifth]):
                assert ws.receive_bytes() == bytes([index]) * 640
        with http.websocket_connect(SOCKET, headers=callers[5]) as replacement:
            assert replacement.receive_json()["type"] == "ready"
            ongoing[0].send_bytes(b"still connected")
            assert ongoing[0].receive_bytes() == b"still connected"


@pytest.mark.parametrize("client", [1], indirect=True)
def test_one_slot_released_after_bridge_failure(client):
    http, _ = client
    first, second = login(client), login(client)
    with pytest.raises(RuntimeError, match="simulated bridge failure"):
        with http.websocket_connect(SOCKET, headers=first) as ws:
            assert ws.receive_json()["type"] == "ready"
            rejected(http, second, "belegt")
            ws.send_bytes(b"fail")
            ws.receive()
    with http.websocket_connect(SOCKET, headers=second) as ws:
        assert ws.receive_json()["type"] == "ready"


@pytest.mark.parametrize("client", [2], indirect=True)
def test_rolling_limit_per_login_and_global(client, monkeypatch):
    http, _ = client
    first, second, third = [login(client) for _ in range(3)]
    now = live_app.monotonic()
    monkeypatch.setattr(live_app, "monotonic", lambda: now)
    for headers in (first, second):
        for _ in range(3):
            with http.websocket_connect(SOCKET, headers=headers) as ws:
                assert ws.receive_json()["type"] == "ready"
        # Additional unrelated cookies, including the parent path's stale
        # cookie, must not give an authenticated login a new quota.
        cookie = headers["cookie"] + "; __Secure-spreeair=old; unrelated=1"
        rejected(http, headers | {"cookie": cookie}, "Minute")
    now += 59
    rejected(http, third, "Minute")
    now += 1
    for headers in (first, third):
        with http.websocket_connect(SOCKET, headers=headers) as ws:
            assert ws.receive_json()["type"] == "ready"


def test_expired_login_rejected_even_with_recent_call_history(client, monkeypatch):
    http, _ = client
    old = login(client)
    with http.websocket_connect(SOCKET, headers=old) as ws:
        assert ws.receive_json()["type"] == "ready"
    now = live_app.monotonic() + access.LIFETIME
    monkeypatch.setattr(access, "monotonic", lambda: now)
    monkeypatch.setattr(live_app, "monotonic", lambda: now)
    with pytest.raises(WebSocketDisconnect) as expired:
        with http.websocket_connect(SOCKET, headers=old):
            pytest.fail("stale login accepted")
    assert expired.value.code == 1008
    fresh = login(client)
    mixed = fresh | {"cookie": old["cookie"] + "; " + fresh["cookie"]}
    with http.websocket_connect(SOCKET, headers=mixed) as ws:
        assert ws.receive_json()["type"] == "ready"


@pytest.mark.parametrize("limit", ["", "-1", "0", "6", "5.5", "all"])
def test_invalid_call_capacity_fails_at_startup(monkeypatch, limit):
    monkeypatch.setenv("SPREEAIR_PUBLIC_HOST", HOST)
    monkeypatch.setenv("SPREEAIR_CODE_SHA256", hashlib.sha256(b"test").hexdigest())
    monkeypatch.setenv("SPREEAIR_MAX_CALLS", limit)
    with pytest.raises(RuntimeError, match="SPREEAIR_MAX_CALLS"):
        make_app(None, None)


@pytest.mark.parametrize("tempo", [1.0, 1.10])
def test_audio_frames_and_interruption(tempo):
    pytest.importorskip("livekit.agents")
    from livekit import rtc
    from spreeair.stream import Speaker

    async def run():
        packets = []
        speaker = Speaker(packets.append, tempo=tempo)
        frame = rtc.AudioFrame(bytes(960), 24000, 1, 480)
        await speaker.capture_frame(frame)
        speaker.flush()
        result = await asyncio.wait_for(speaker.wait_for_playout(), 0.5)
        assert not result.interrupted and result.playback_position == 0.02
        await speaker.capture_frame(frame)
        speaker.clear_buffer()
        result = await asyncio.wait_for(speaker.wait_for_playout(), 0.5)
        assert result.interrupted and result.playback_position <= 0.02
        # A buffered clip is discarded before emission when interrupted.
        expected = 2 if tempo == 1 else 1
        assert packets == [bytes(960)] * expected + [{"type": "clear"}]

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


@pytest.mark.parametrize("request_text", [
    "Could you say that more slowly?", "Bitte etwas langsamer.",
    "Please repeat that slower", "Könnten Sie das bitte langsamer sagen?",
])
def test_slow_repeat_only_extends_current_natural_breaks(request_text):
    pytest.importorskip("livekit.agents")
    from spreeair.stream import ReplyPacing

    sound, quiet = b"\x00\x40" * 480, bytes(960)
    pacing = ReplyPacing()
    normal = quiet * 6 + sound + quiet * 4 + sound + quiet * 6
    assert b"".join(pacing.packets(normal)) == normal
    pacing.request(request_text)
    assert b"".join(pacing.packets(normal)) == quiet * 6 + sound + quiet * 11 + sound + quiet * 6
    pacing.request("Yes, please")
    assert b"".join(pacing.packets(normal)) == normal
    for unrelated in ("Please don't speak slower", "Der Zug ist langsamer", "Is it slower?"):
        pacing.request(unrelated)
        assert b"".join(pacing.packets(normal)) == normal
    pacing.request(request_text)
    many = (sound + quiet * 4) * 10
    assert len(b"".join(pacing.packets(many))) == len(many) + 35 * 960


def test_slow_repeat_can_be_interrupted_without_replaying_old_audio():
    pytest.importorskip("livekit.agents")
    from livekit import rtc
    from spreeair.stream import Speaker

    async def run():
        packets = []
        speaker = Speaker(packets.append, tempo=1.0)
        tone = b"\x00\x40" * 480
        # A negative final tone must never reach the caller after interruption.
        pcm = tone + bytes(960 * 5) + b"\x00\xc0" * 480
        frame = rtc.AudioFrame(pcm, 24000, 1, len(pcm) // 2)
        speaker.pacing.request("Bitte etwas langsamer.")
        task = asyncio.create_task(speaker.capture_frame(frame))
        await asyncio.sleep(.035)
        speaker.clear_buffer()
        await task
        assert packets[-1] == {"type": "clear"}
        played = memoryview(b"".join(packets[:-1])).cast("h")
        assert max(played) > 12000 and min(played) >= 0
        packets.clear()
        await speaker.capture_frame(frame)
        speaker.flush()
        result = await asyncio.wait_for(speaker.wait_for_playout(), 1)
        assert b"".join(packets) == pcm
        assert result.playback_position == pytest.approx(.14)

    asyncio.run(run())


@pytest.mark.parametrize("request_text", [
    "Could you say that more slowly?", "Bitte etwas langsamer.",
    "Can you repeat the code a little slower?", "Könnten Sie die Nummer bitte langsamer sagen?",
])
def test_unbroken_speech_slows_without_lowering_pitch(request_text):
    pytest.importorskip("livekit.agents")
    from array import array
    from math import pi, sin
    from spreeair.stream import OUTPUT_RATE, ReplyPacing

    sound = array("h", (int(12000 * sin(2 * pi * 440 * i / OUTPUT_RATE))
                        for i in range(OUTPUT_RATE))).tobytes()
    pacing = ReplyPacing()
    pacing.request(request_text)
    parts = []
    for pos in range(0, len(sound), 960):
        parts.extend(pacing.render(sound[pos:pos + 960]))
        if pos == 4 * 960:
            assert parts  # Playout begins before an entire utterance is buffered.
    parts.extend(pacing.finish())
    repeat = memoryview(b"".join(parts)).cast("h")
    assert len(repeat) / OUTPUT_RATE == pytest.approx(1 / .86, abs=.03)
    middle = repeat[2400:-2400]
    cycles = sum(a < 0 <= b for a, b in zip(middle, middle[1:]))
    assert cycles * OUTPUT_RATE / len(middle) == pytest.approx(440, abs=3)
    assert b"".join(pacing.render(sound)) == sound


def test_tiny_repeat_and_interruption_during_filter_startup():
    pytest.importorskip("livekit.agents")
    from livekit import rtc
    from spreeair.stream import Speaker

    async def run():
        packets = []
        speaker = Speaker(packets.append)
        pcm = bytes(960)
        frame = rtc.AudioFrame(pcm, 24000, 1, 480)
        speaker.pacing.request("Slower please")
        await speaker.capture_frame(frame)
        speaker.clear_buffer()
        result = await asyncio.wait_for(speaker.wait_for_playout(), .5)
        assert result.interrupted and result.playback_position == 0
        assert packets == [{"type": "clear"}]
        speaker.pacing.request("Bitte langsamer")
        await speaker.capture_frame(frame)
        speaker.flush()
        result = await asyncio.wait_for(speaker.wait_for_playout(), .5)
        assert not result.interrupted and result.playback_position == .02
        assert packets == [{"type": "clear"}, pcm]

    asyncio.run(run())


def test_barge_in_discards_queued_speech_but_keeps_transcripts_and_receipts():
    pytest.importorskip("livekit.agents")
    from spreeair.stream import _queue_packet

    packets = asyncio.Queue(maxsize=4)
    transcript = {"type": "transcript", "role": "user", "text": "Wait"}
    receipt = {"type": "tool", "outcome": "umbuchung"}
    clear = {"type": "clear"}
    for packet in [b"first", transcript, b"second", receipt, clear, b"new reply"]:
        _queue_packet(packets, packet)
    assert [packets.get_nowait() for _ in range(4)] == [transcript, receipt, clear, b"new reply"]


def test_natural_speech_preserves_pitch_and_tail_and_relaxes_for_realtime_input(monkeypatch):
    pytest.importorskip("livekit.agents")
    from array import array
    from math import pi, sin
    from livekit import rtc
    from spreeair import stream

    rate = stream.OUTPUT_RATE
    tone = array("h", (int(12000 * sin(2 * pi * 440 * i / rate)) for i in range(rate))).tobytes()
    natural = stream.ReplyPacing(stream.NATURAL_TEMPO)
    pcm = b"".join(natural.render(tone)) + b"".join(natural.finish())
    samples = memoryview(pcm).cast("h")
    assert len(samples) / rate == pytest.approx(1 / 1.10, abs=.025)
    assert max(samples[:480]) > 8000 and max(samples[-480:]) > 8000
    middle = samples[2400:-2400]
    cycles = sum(a < 0 <= b for a, b in zip(middle, middle[1:]))
    assert cycles * rate / len(middle) == pytest.approx(440, abs=3)

    async def run():
        elapsed = 0.0
        monkeypatch.setattr(stream, "monotonic", lambda: elapsed)
        packets = []
        speaker = stream.Speaker(packets.append)
        # A provider that delivers only 20 ms per 20 ms cannot sustain 1.10x.
        for start in range(0, len(tone), 960):
            await speaker.capture_frame(rtc.AudioFrame(tone[start:start + 960], rate, 1, 480))
            elapsed += .02
        speaker.flush()
        await asyncio.wait_for(speaker.wait_for_playout(), 1)
        assert .96 < len(b"".join(packets)) / len(tone) < 1.02

    asyncio.run(run())


def test_idle_clock_tracks_real_speech_and_pending_operations_independently():
    pytest.importorskip("livekit.agents")
    from types import SimpleNamespace
    from spreeair.stream import Activity, IDLE_SECONDS

    async def run():
        assert IDLE_SECONDS == 10
        a, b = Activity(), Activity()
        now = 0.0
        a.now = b.now = lambda: now
        a.touch()
        b.touch()
        now = 9.0
        a.microphone(bytes(640))
        a.microphone(b"\x00\x40" * 320)  # No speech detected.
        assert a.deadline == 10
        a.voice_state(SimpleNamespace(new_state="speaking"))
        now = 16.0
        a.microphone(b"\x00\x40" * 320)
        assert a.deadline == 26 and b.deadline == 10
        await asyncio.wait_for(b.wait(), .1)
        now = 18.0
        a.voice_state(SimpleNamespace(new_state="listening"))
        now = 23.0
        a.microphone(bytes(640))
        assert a.deadline == 28
        a.tool({"name": "bestaetigen", "status": "started"})
        a.tool({"name": "bestaetigen", "status": "processing"})
        now += 25
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(a.wait(), .02)
        a.tool({"name": "bestaetigen", "status": "unconfirmed"})
        assert a.deadline == 58
        now = 58.0
        await asyncio.wait_for(a.wait(), .1)

    asyncio.run(run())
