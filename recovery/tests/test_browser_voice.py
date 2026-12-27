"""Unix-socket mock behind the production web application."""

import asyncio
import secrets
import time
import uuid
from contextlib import asynccontextmanager

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from app.browser_voice import COOKIE, BrowserVoice
from app.server import build


@asynccontextmanager
async def mock(root, *, duration=1, profile="mock", observer=None, ready_delay=0):
    seen = []

    async def handle(req):
        ws = web.WebSocketResponse()
        await ws.prepare(req)
        msg = await ws.receive_json()
        assert set(msg) == {"binding", "request_id", "profile", "lang", "consent"}
        assert uuid.UUID(msg["request_id"]).version == 4 and len(msg["binding"]) == 32
        assert msg["profile"] == profile and msg["consent"] is True
        events = []
        seen.append(events)
        if ready_delay:
            # No microphone frames are allowed while the issuer is starting.
            try:
                await asyncio.wait_for(ws.receive(), timeout=ready_delay)
            except TimeoutError:
                pass
            else:
                raise AssertionError("media before issuer readiness")
        await ws.send_json(
            {
                "phase": "ready",
                "caller_sid": "PA_123",
                "worker_sid": "PA_456",
                "until_ms": int((time.time() + duration) * 1000),
            }
        )
        async for part in ws:
            assert part.type == aiohttp.WSMsgType.BINARY and len(part.data) == 960
            events.append(max(map(abs, memoryview(part.data).cast("h"))))
            await ws.send_bytes(part.data)
            if observer:
                observer(len(events))
        return ws

    server = web.Application()
    server.router.add_get("/internal/v1/opal/stream", handle)
    runner = web.AppRunner(server, access_log=None)
    await runner.setup()
    path = str(root / "socket")
    await web.UnixSite(runner, path).start()
    try:
        yield BrowserVoice(profile, path), seen
    finally:
        await runner.cleanup()


def test_bound_voice(tmp_path):
    async def run():
        password = secrets.token_urlsafe(24)
        headers = {"Host": "demo.p12w.xyz", "Origin": "https://demo.p12w.xyz"}
        async with (
            mock(tmp_path) as (voice, seen),
            TestClient(
                TestServer(build(tmp_path, password, demo=True, browser_voice=voice))
            ) as client,
        ):
            base = "/spreeair/"

            async def post(path, status=200, **kwargs):
                r = await client.post(base + path, headers=headers, **kwargs)
                assert r.status == status
                return r

            async def denied(h):
                try:
                    await client.ws_connect(base + "voice/audio", headers=h)
                except aiohttp.WSServerHandshakeError as err:
                    assert err.status == 403
                else:
                    raise AssertionError("upgrade accepted")

            await denied(headers)
            await post(
                "voice/", 403, data={"page": "none", "lang": "en", "generation": "0"}
            )
            login = await (await post("api/entry", json={"password": password})).json()
            assert login["voice"] == "mock"
            page = login["page"]
            form = {"page": page, "generation": "0", "lang": "en"}
            await post("voice/", 403, data=form | {"generation": "1"})
            await post("voice/", 403, data=form | {"adviser": ""})
            await post("voice/", 403, data=form | {"adviser": "gpt-6-luna"})

            nonce = ""

            async def permit():
                nonlocal nonce
                r = await post("voice/", data=form)
                assert "microphone=(self)" in r.headers["Permissions-Policy"]
                nonce = (await r.text()).split('data-nonce="')[1].split('"')[0]
                cookie = r.cookies[COOKIE]
                assert (
                    cookie["secure"]
                    and cookie["httponly"]
                    and cookie["samesite"] == "Strict"
                )
                return headers | {"Cookie": COOKIE + "=" + cookie.value}

            h = await permit()
            await denied(h | {"Origin": "https://other.invalid"})
            async with client.ws_connect(base + "voice/audio", headers=h) as ws:
                await ws.send_str("consent:mock:" + nonce)
                assert 0 < (await ws.receive_json())["ready_ms"] <= 1000
                await ws.send_bytes(b"x" * 960)
                assert await ws.receive_bytes() == b"x" * 960
                await denied(h)
                assert (await ws.receive(timeout=2)).type == aiohttp.WSMsgType.CLOSE
            await denied(h)
            async with client.ws_connect(
                base + "voice/audio", headers=await permit()
            ) as ws:
                await ws.send_str("consent:preview:" + nonce)
                assert (await ws.receive()).type == aiohttp.WSMsgType.CLOSE
            async with client.ws_connect(
                base + "voice/audio", headers=await permit()
            ) as ws:
                await ws.send_str("consent:mock:" + nonce)
                await ws.receive_json()
                await ws.send_bytes(b"bad")
                assert (await ws.receive()).type == aiohttp.WSMsgType.CLOSE
            headers["X-Page"] = page
            async with client.ws_connect(
                base + "voice/audio", headers=await permit()
            ) as ws:
                await ws.send_str("consent:mock:" + nonce)
                await ws.receive_json()
                await post("api/logout", json={"generation": 0})
                assert (await ws.receive(timeout=1)).type == aiohttp.WSMsgType.CLOSE
            assert len(seen) == 3 and list(map(len, seen)) == [1, 0, 0]
            await post("voice/", 403, data=form)

    asyncio.run(run())


def test_reject_invalid_issuer_deadlines(tmp_path):
    async def verify(profile, duration):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        import pytest

        from core.session import Denied

        async with mock(tmp_path, profile=profile, duration=duration) as (voice, _):
            browser = SimpleNamespace(
                receive=asyncio.Event().wait, send_json=AsyncMock()
            )
            with pytest.raises(Denied):
                await voice.stream(browser, "de", lambda call: True, None)
            browser.send_json.assert_not_awaited()

    asyncio.run(verify("mock", 12))
    asyncio.run(verify("preview", -1))
    asyncio.run(verify("preview", 2**53))


def test_preview_invitation_does_not_limit_media(tmp_path):
    async def run():
        password = secrets.token_urlsafe(24)
        headers = {"Host": "demo.p12w.xyz", "Origin": "https://demo.p12w.xyz"}
        async with (
            mock(tmp_path, profile="preview", duration=1800) as (voice, seen),
            TestClient(
                TestServer(build(tmp_path, password, demo=True, browser_voice=voice))
            ) as client,
        ):
            login = await client.post(
                "/spreeair/api/entry", headers=headers, json={"password": password}
            )
            page = (await login.json())["page"]
            invitation = await client.post(
                "/spreeair/voice/",
                headers=headers,
                data={"page": page, "generation": "0", "lang": "en"},
            )
            assert invitation.cookies[COOKIE]["max-age"] == "90"
            nonce = (await invitation.text()).split('data-nonce="')[1].split('"')[0]
            headers["Cookie"] = COOKIE + "=" + invitation.cookies[COOKIE].value
            async with client.ws_connect("/spreeair/voice/audio", headers=headers) as ws:
                await ws.send_str("consent:preview:" + nonce)
                assert 1790000 < (await ws.receive_json())["ready_ms"] <= 1800000
                await ws.send_bytes(b"x" * 960)
                assert await ws.receive_bytes() == b"x" * 960
                logout = await client.post(
                    "/spreeair/api/logout",
                    headers=headers | {"X-Page": page},
                    json={"generation": 0},
                )
                assert logout.status == 200
                assert (await ws.receive(timeout=1)).type == aiohttp.WSMsgType.CLOSE
            assert len(seen) == 1

    asyncio.run(run())
