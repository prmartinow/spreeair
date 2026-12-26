"""One protected, bounded browser audio channel. No provider or SFU credentials."""

import asyncio
import re
import secrets
import time
import uuid
from pathlib import Path

import aiohttp
from aiohttp import web

from app.demo import HOST
from core.session import Denied
from domains.spreeair.cases import competition_enabled, rebooking_enabled

ROOT = "/spreeair/voice/"
COOKIE = "__Secure-spreeair-voice"
SOCKET = "/browser/issuer.sock"
HTML = Path(__file__).resolve().parents[1] / "web" / "voice.html"


async def relay(source, target, max_frames):
    count = 0
    started = time.monotonic()
    async for msg in source:
        count += 1
        if (
            msg.type != aiohttp.WSMsgType.BINARY
            or len(msg.data) != 960
            or count > max_frames
            or count > 20 + 50 * (time.monotonic() - started)
        ):
            raise Denied()
        await target.send_bytes(msg.data)


class BrowserVoice:
    def __init__(self, profile, socket=SOCKET):
        if profile not in ("mock", "preview"):
            raise ValueError("Invalid voice profile")
        self.profile = profile
        self.max_seconds = 60 if profile == "preview" else 10
        self.socket = socket
        self.pending = {}
        self.current = None

    def available(self):
        return Path(self.socket).is_socket()

    def stop(self, page):
        self.pending.pop(page, None)
        if self.current and self.current[0] == page:
            self.current[1].cancel()

    def issue(self, call, lang, page):
        if (
            not self.available()
            or self.current
            or lang not in ("en", "de")
            or not re.fullmatch(r"[a-zA-Z0-9_-]{43}", page)
            or call.thread
        ):
            raise Denied()
        token = secrets.token_urlsafe(32)
        nonce = secrets.token_hex(16)
        self.pending[call.page] = (token, nonce, call, lang, time.monotonic() + 90)
        # Only the protected POST document is allowed to capture audio.
        # Keep the existing tab-scoped session entirely in memory.
        desk = HTML.read_text().replace("@SECONDS@", str(self.max_seconds))
        html = (
            HTML.with_name("index.html")
            .read_text()
            .replace('<script defer src="./assets/livekit.js"></script>', "")
            .replace("./assets/", "/spreeair/assets/")
            .replace("<!-- voice -->", desk)
            .replace(
                '<html lang="de">',
                f'<html lang="{lang}" data-demo="chat" data-language="{lang}" data-nonce="{nonce}" data-competition="{int(competition_enabled())}" data-rebook="{int(rebooking_enabled())}" data-profile="{self.profile}" data-page="{page}" data-generation="{call.generation}">',
            )
        )
        res = web.Response(text=html, content_type="text/html")
        res.set_cookie(
            COOKIE,
            token,
            path=ROOT,
            max_age=90,
            secure=True,
            httponly=True,
            samesite="Strict",
        )
        return res

    async def open(self, req, validate):
        token = req.cookies.get(COOKIE, "")
        if (
            self.current
            or req.raw_path != ROOT + "audio"
            or req.headers.getall("Origin", []) != ["https://" + HOST]
            or req.headers.get("Sec-WebSocket-Protocol")
            or not re.fullmatch(r"[a-zA-Z0-9_-]{43}", token)
        ):
            raise Denied()
        ws = web.WebSocketResponse(compress=False, max_msg_size=961, timeout=0.25)
        if not ws.can_prepare(req).ok:
            raise Denied()
        for key, nonce, call, lang, expiry in self.pending.values():
            if secrets.compare_digest(key, token):
                break
        else:
            raise Denied()
        if expiry <= time.monotonic() or not validate(call):
            raise Denied()
        self.pending.pop(call.page)
        self.current = (call.page, asyncio.current_task())
        try:
            async with asyncio.timeout_at(
                asyncio.get_running_loop().time()
                + min(22 + self.max_seconds, expiry - time.monotonic())
            ) as channel:
                await ws.prepare(req)
                if (
                    await ws.receive_str(timeout=2)
                ) != f"consent:{self.profile}:{nonce}":
                    raise Denied()
                await self.stream(ws, lang, validate, call, channel.when())
        except (
            aiohttp.ClientError,
            OSError,
            Denied,
            ValueError,
            TypeError,
            OverflowError,
            asyncio.CancelledError,
        ):
            pass
        finally:
            self.current = None
            await ws.close()
        return ws

    async def stream(self, ws, lang, validate, call, deadline):
        async def no_retry(request, handler):
            nonlocal sent
            if sent:
                raise Denied()
            sent = True
            return await handler(request)

        sent = False
        async with aiohttp.ClientSession(
            connector=aiohttp.UnixConnector(path=self.socket, force_close=True),
            trust_env=False,
            middlewares=(no_retry,),
        ) as session:
            async with asyncio.timeout(20) as timer:
                async with session.ws_connect(
                    "http://localhost/internal/v1/opal/stream",
                    compress=0,
                    max_msg_size=1024,
                    timeout=aiohttp.ClientWSTimeout(ws_close=0.25),
                ) as peer:
                    await peer.send_json(
                        {
                            "request_id": str(uuid.uuid4()),
                            "binding": secrets.token_hex(16),
                            "profile": self.profile,
                            "lang": lang,
                            "consent": True,
                        }
                    )
                    inbound = asyncio.create_task(ws.receive())
                    ready = asyncio.create_task(peer.receive_json())
                    try:
                        await asyncio.wait(
                            (inbound, ready), return_when=asyncio.FIRST_COMPLETED
                        )
                        if inbound.done():
                            raise Denied()
                        data = ready.result()
                    finally:
                        for task in (inbound, ready):
                            task.cancel()
                        await asyncio.gather(inbound, ready, return_exceptions=True)
                    if not isinstance(data, dict) or set(data) != {
                        "phase",
                        "caller_sid",
                        "worker_sid",
                        "until_ms",
                    }:
                        raise Denied()
                    ids = data["caller_sid"], data["worker_sid"]
                    until = data["until_ms"]
                    if (
                        data["phase"] != "ready"
                        or type(until) is not int
                        or ids[0] == ids[1]
                        or not all(
                            re.fullmatch(r"PA_[A-Za-z0-9_-]{1,64}", s) for s in ids
                        )
                        or not validate(call)
                    ):
                        raise Denied()
                    remaining = until / 1000 - time.time()
                    if not 0.001 <= remaining <= self.max_seconds:
                        raise Denied()
                    now = asyncio.get_running_loop().time()
                    remaining = min(remaining, deadline - now)
                    if remaining < 0.001:
                        raise Denied()
                    timer.reschedule(now + remaining)
                    await ws.send_json({"ready_ms": int(remaining * 1000)})
                    jobs = [
                        asyncio.create_task(relay(src, dst, self.max_seconds * 50))
                        for src, dst in ((ws, peer), (peer, ws))
                    ]
                    try:
                        await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
                    finally:
                        for job in jobs:
                            job.cancel()
                        await asyncio.gather(*jobs, return_exceptions=True)
