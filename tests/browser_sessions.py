"""Opt-in Chromium integration over a loopback-only HTTPS server."""

import hashlib
import os
from pathlib import Path
import secrets
import socket
import subprocess
import threading
import time

import pytest
import uvicorn

from spreeair.live_app import make_app


@pytest.fixture
def browser_run(tmp_path, monkeypatch):
    # Exercise the real origin checks, secure cookie and CSP on a reserved test host.
    code = secrets.token_urlsafe(24)
    monkeypatch.setenv("SPREEAIR_PUBLIC_HOST", "hotline.test")
    monkeypatch.setenv("SPREEAIR_CODE_SHA256", hashlib.sha256(code.encode()).hexdigest())
    monkeypatch.setenv("SPREEAIR_PUBLIC_PATH", "/")
    monkeypatch.setenv("SPREEAIR_MAX_CALLS", "5")
    key, cert = tmp_path / "key", tmp_path / "cert"
    subprocess.run([
        "openssl", "req", "-x509", "-nodes", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
        "-subj", "/CN=hotline.test", "-addext", "subjectAltName=DNS:hotline.test",
        "-days", "1", "-keyout", key, "-out", cert,
    ], check=True, stderr=subprocess.PIPE)

    def run(app, case):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            server = uvicorn.Server(uvicorn.Config(
                app, access_log=False, log_level="error", proxy_headers=False,
                ssl_keyfile=str(key), ssl_certfile=str(cert), ws="websockets-sansio",
            ))
            thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            try:
                for _ in range(150):
                    if server.started or not thread.is_alive():
                        break
                    time.sleep(.02)
                assert server.started
                subprocess.run([
                    "node", Path(__file__).with_suffix(".cjs"), str(sock.getsockname()[1]), case,
                ], env={**os.environ, "FIXTURE_CODE": code}, check=True, timeout=100)
            finally:
                server.should_exit = True
                thread.join(timeout=5)
                assert not thread.is_alive()

    return run


def test_language_across_sign_in(browser_run):
    browser_run(make_app(None, None), "language")


@pytest.mark.parametrize("case", ["voices", "mixed", "tie", "pending", "idle", "question"])
def test_concurrent_namesakes(monkeypatch, browser_run, case):
    """Only the model and airline transport are scripted. Browser and agent are real."""
    import asyncio
    from datetime import date
    from functools import partial
    import json
    from unittest.mock import AsyncMock, Mock

    import httpx
    from deepslate.core.session import DeepslateSession

    from spreeair import hotline
    from spreeair.partner import BookingCoordinator, Partner
    from spreeair.stream import bridge
    from test_partner import MockAirline

    for key in ("DEEPSLATE_VENDOR_ID", "DEEPSLATE_ORGANIZATION_ID", "DEEPSLATE_API_KEY",
                "DEEPSLATE_HOSTED_VOICE_ID", "SPREEAIR_KEY"):
        monkeypatch.setenv(key, "test-placeholder")
    desk = MockAirline()
    desk.reset_airline()
    desk.people["P-2"] = {**desk.person, "id": "P-2",
                          "wohnort": "Leipzig" if case == "tie" else "Bremen"}
    shared = BookingCoordinator()
    approvals = []
    both = asyncio.Event()
    reads = []

    async def transport(request):
        if request.method != "POST":
            if desk.posts and request.url.path.endswith("/P-1"):
                reads.append(time.monotonic())
            return desk.airline(request)
        assert request.url.path.endswith("/bahn-gutschein")
        body = json.loads(request.content)
        pid = body["passagierId"]
        desk.posts.append(pid)
        if case == "pending":
            return httpx.Response(202, json={"status": "PENDING", "vorgangId": "V-9"})
        if len(desk.posts) == 2:
            both.set()
        await asyncio.wait_for(both.wait(), 4)
        return httpx.Response(200, json={"passagierId": pid, "gutscheinId": "B-101" if pid == "P-1" else "B-202"})

    monkeypatch.setattr(hotline, "Partner", partial(
        Partner, transport=httpx.MockTransport(transport), today=date(2026, 12, 16)))
    inputs = {
        "Klara Müller": ("suche", {"vorname": "Klara", "nachname": "Müller"}),
        "1971": ("verifiziere", {"geburtsjahr": 1971}),
        "Leipzig": ("verifiziere", {"geburtsjahr": 1971, "wohnort": "Leipzig"}),
        "Bremen": ("verifiziere", {"geburtsjahr": 1971, "wohnort": "Bremen"}),
        "Train please": ("vorbereiten", {"aktion": "bahn-gutschein"}),
        "Yes, please": ("bestaetigen", {"bestaetigt": True}),
        "SPR 21": ("verifiziere", {"geburtsjahr": 1971, "wohnort": "Leipzig", "ursprungsflug": "SPR 21"}),
    }

    inputs["Help"] = ("regeln", {})

    async def question(session, text, trigger):
        tool, args = inputs[text]
        if tool == "bestaetigen":
            approvals.append((session, bool(shared.hold.get("P-1"))))
        rt = session._listener
        turn = session.turn = getattr(session, "turn", -1) + 2
        await rt.on_response_begin(turn)
        await rt.on_tool_call(str(turn), tool, args, turn)
        await rt.on_response_end(turn)

    async def microphone(session, audio, rate, channels):
        # The fake microphone encodes each utterance as a distinct PCM level.
        assert (rate, channels) == (16000, 1)
        level = int.from_bytes(audio[-2:], "little", signed=True)
        marker = round(level / 2048)
        if marker not in range(1, len(inputs) + 1) or marker == getattr(session, "marker", 0):
            return
        session.marker = marker
        session.voice = True
        text = list(inputs)[marker - 1]
        rt = session._listener
        await rt.on_vad_state_event("SPEECH_STARTING", "SPEECH", 0, marker)
        await rt.on_user_transcription(text, "en", marker)
        await rt.on_vad_state_event("SPEECH_ENDING", "SILENCE", 20, marker)
        await asyncio.sleep(0)
        await question(session, text, None)

    async def result(session, call_id, body):
        result = json.loads(body)
        status = result["status"]
        if status in {"geburtsjahr_noetig", "wohnort_noetig", "ursprungsflug_noetig"}:
            assert set(result) == {"status", "hinweis"}
        line = {
            "geburtsjahr_noetig": "Birth year?",
            "wohnort_noetig": "Your town?",
            "ursprungsflug_noetig": "Original flight?",
            "ok": "Verified passenger",
            "bestaetigung_noetig": result.get("frage_en"),
            "erfolg": result.get("beleg", {}).get("gutscheinId"),
            "fehler": "Human review available",
            "unklar": "Still unresolved",
        }[status]
        if case == "question" and status == "ok":
            line = "I can look into that. What is your full name?"
        turn = int(call_id) + 1
        rt = session._listener
        await rt.on_response_begin(turn)
        await rt.on_text_fragment(line, turn)
        if getattr(session, "voice", False):
            await rt.on_audio_chunk(bytes(960), 24000, 1, line, turn)
            await rt.on_model_speech_progress(turn, line, 960, True)
        await rt.on_response_end(turn)

    monkeypatch.setattr(DeepslateSession, "start", Mock())
    monkeypatch.setattr(DeepslateSession, "initialize", AsyncMock())
    speech = AsyncMock()
    monkeypatch.setattr(DeepslateSession, "send_direct_speech", speech)
    monkeypatch.setattr(DeepslateSession, "send_audio", microphone)
    monkeypatch.setattr(DeepslateSession, "send_text", question)
    monkeypatch.setattr(DeepslateSession, "send_tool_response", result)
    factory = partial(hotline.create_session, coordinator=shared)
    browser_run(make_app(bridge, factory, writable=True), case)
    if case == "question":
        assert not approvals and not desk.posts
        assert [call.args[0] for call in speech.await_args_list] == [
            hotline.GREETING, hotline.GREETING, "What is your full name?",
        ]
    elif case == "idle":
        assert len(approvals) == 1 and not desk.posts
        speech.assert_awaited_once_with(hotline.GREETING, True, False)
    elif case == "tie":
        assert not approvals and not desk.posts
    else:
        assert len(approvals) == 2 and approvals[0][0] is not approvals[1][0]
        if case == "pending":
            assert [held for _, held in approvals] == [False, True]
            assert desk.posts == ["P-1"] and reads
            assert shared.hold["P-1"] == {"bahn-gutschein"}
        else:
            assert sorted(desk.posts) == ["P-1", "P-2"]
            assert shared.done == {"P-1": {"bahn-gutschein"}, "P-2": {"bahn-gutschein"}}
