"""One protected, bounded browser audio channel. No provider or SFU credentials."""

import asyncio
import os
import re
import secrets
import time
import uuid
from pathlib import Path

import aiohttp
from aiohttp import web

from app import rebooking
from app.adviser import Adviser, available, planning_enabled
from app.demo import HOST
from core.playout import Playout
from core.session import Denied
from domains.spreeair.cases import competition_enabled, rebooking_enabled

ROOT = "/spreeair/voice/"
COOKIE = "__Secure-spreeair-voice"
SOCKET = "/browser/issuer.sock"
HTML = Path(__file__).resolve().parents[1] / "web" / "voice.html"


DESK = "/voice-desk/desk.sock"


class VoiceOffer:
    """Bound to the authenticated WSS and its one internal participant pair."""

    def __init__(self, ws, sids, lang, valid, model=""):
        self.adviser = Adviser(model)
        self.context = None
        self.idle = False
        self.ws, self.sids, self.lang, self.valid = ws, list(sids), lang, valid
        self.session = secrets.token_hex(16)
        self.playout = Playout()
        self.pending = self.ready = self.busy = None

    async def advice(self, value):
        if self.valid():
            await self.ws.send_json({"event": "advice", "value": value})

    def close(self):
        self.adviser.clear()
        self.playout.clear()
        if self.busy:
            self.busy.cancel()
        self.ready = self.pending = None

    async def turn(self, data):
        if (
            not self.valid()
            or data.pop("sids", None) != self.sids
            or data.pop("lang", None) != self.lang
        ):
            raise web.HTTPForbidden()
        # Only attach coarse inventory to an unused, verified context from this call.
        if set(data) == {"plan", "version"}:
            if (
                not self.context
                or type(data["version"]) is not int
                or data["version"] != self.adviser.version
                or self.busy
                or self.pending
                or self.ready
                or not planning_enabled(self.adviser.model)
            ):
                raise web.HTTPForbidden()
            context, self.context = self.context, None
            self.adviser.start(
                context, self.lang, data["version"], self.advice, inventory=data["plan"]
            )
            task = self.adviser.task
            if task:
                try:
                    note = await asyncio.shield(task)
                except asyncio.CancelledError:
                    if not task.cancelled():
                        raise
                else:
                    if (
                        self.valid()
                        and self.adviser.version == data["version"]
                        and note
                    ):
                        return {"guidance": note}
            return {}
        # Observations share this call's private transport. They cannot acknowledge
        # playout, answer an offer or interfere with a pending transaction.
        if set(data) == {"event", "value"}:
            if (
                data["event"]
                not in (
                    "caller",
                    "assistant",
                    "audio",
                    "investigation",
                    "result",
                    "lookup",
                    "case",
                    "goals",
                    "latency",
                    "suggestion",
                    "stale",
                )
                or not isinstance(data["value"], str)
                or len(data["value"]) > 1200
            ):
                raise web.HTTPForbidden()
            if data["event"] == "audio" and data["value"] in ("speech", "speaking"):
                self.idle = False
            if data["event"] == "audio" and data["value"] == "speech":
                self.context = None
                self.adviser.clear()
            await self.ws.send_json(data)
            return {"received": True}
        if set(data) == {"signal"} and data["signal"] in (
            "quiet",
            "resume",
            "interrupt",
        ):
            if data["signal"] == "quiet":
                if self.busy or (self.adviser.task and not self.adviser.task.done()):
                    return {"received": False}
                if self.idle:
                    # Backstop if a suspended browser never processed the first idle event.
                    await self.ws.close()
                    return {"received": True}
            self.idle = data["signal"] == "quiet"
            self.context = None
            self.adviser.clear()
            if data["signal"] == "interrupt":
                self.playout.clear()
                self.ready = self.pending = None
            await self.ws.send_json(data)
            return {"received": True}
        if self.busy:
            raise web.HTTPForbidden()
        self.busy = asyncio.current_task()
        try:
            if (
                set(data) == {"spoken"}
                and self.pending
                and data["spoken"] == self.pending["id"]
            ):
                marker = self.playout.begin()
                await self.ws.send_json({"played": marker})
                if (
                    await self.playout.finish(marker, timeout=2)
                    and self.valid()
                    and self.pending
                ):
                    self.ready = self.pending
                    self.pending = None
                    return {"rendered": True}
                self.pending = None
                return {"rendered": False}

            offer = self.ready or self.pending
            ready, self.ready, self.pending = self.ready, None, None
            if offer and data == {"decline": offer["id"]}:
                # A fixed negative answer consumes only this exact offer.
                await rebooking.ask(
                    self.session, self.lang, operation=offer["operation"], text="No"
                )
                if not self.valid():
                    raise web.HTTPForbidden()
                data = {"cancel": offer["id"]}
            if offer and data == {"cancel": offer["id"]}:
                message = rebooking.describe({"state": "invalid"}, self.lang)
                await self.ws.send_json({"outcome": message})
                return {"message": message}
            if (
                set(data) == {"answer", "text"}
                and ready
                and data["answer"] == ready["id"]
            ):
                args = {"operation": ready["operation"], "text": data["text"]}
            elif set(data) in ({"role", "number"}, {"role", "number", "changes"}):
                if data["number"] == "history":
                    raise web.HTTPForbidden()
                args = data
            else:
                raise web.HTTPForbidden()
            self.adviser.clear()
            self.context = None
            version = self.adviser.version
            result = await rebooking.ask(self.session, self.lang, **args)
            if not self.valid():
                raise web.HTTPForbidden()
            if args.get("number") == "context":
                if (
                    planning_enabled(self.adviser.model)
                    and result.get("state") == "context"
                    and version == self.adviser.version
                ):
                    self.context = result
                    return dict(result, planning_version=version)
                self.adviser.start(result, self.lang, version, self.advice)
                return result
            if result["state"] == "offer":
                self.pending = {
                    "id": secrets.token_hex(16),
                    "operation": result["operation"],
                }
                await self.ws.send_json({"offer": result["question"]})
                return {"id": self.pending["id"], "question": result["question"]}
            message = rebooking.describe(result, self.lang)
            await self.ws.send_json({"outcome": message})
            return {"message": message}
        finally:
            self.busy = None


async def relay(source, target, max_frames, offer=None):
    count = 0
    started = time.monotonic()
    async for msg in source:
        if offer and msg.type == aiohttp.WSMsgType.TEXT:
            if not msg.data.startswith("played:") or not offer.playout.observe(
                msg.data[7:]
            ):
                raise Denied()
            continue
        count += 1
        if (
            msg.type != aiohttp.WSMsgType.BINARY
            or len(msg.data) != 960
            or (max_frames is not None and count > max_frames)
            or count > 20 + 50 * (time.monotonic() - started)
        ):
            raise Denied()
        await target.send_bytes(msg.data)


class BrowserVoice:
    def __init__(self, profile, socket=SOCKET):
        if profile not in ("mock", "preview"):
            raise ValueError("Invalid voice profile")
        self.profile = profile
        self.socket = socket
        self.spoken = (
            profile == "preview"
            and rebooking_enabled()
            and os.getenv("SPREEAIR_VOICE_REBOOK") == "1"
        )
        self.offer = None
        self.pending = {}
        self.current = None

    async def desk_socket(self, app):
        # A separate Unix-only application. Never register /turn on the public router.
        async def turn(req):
            offer = self.offer
            if not offer:
                raise web.HTTPForbidden()
            data = await req.json()
            if not isinstance(data, dict) or self.offer is not offer:
                raise web.HTTPForbidden()
            return web.json_response(await offer.turn(data))

        private = web.Application(client_max_size=16384)
        private.router.add_post("/turn", turn)
        runner = web.AppRunner(private, access_log=None, handler_cancellation=True)
        await runner.setup()
        try:
            await web.UnixSite(runner, DESK).start()
            yield
        finally:
            await runner.cleanup()

    def available(self):
        return Path(self.socket).is_socket()

    def stop(self, page):
        self.pending.pop(page, None)
        if self.current and self.current[0] == page:
            self.current[1].cancel()

    def issue(self, call, lang, page, model=""):
        if model and (not self.spoken or self.profile != "preview"):
            raise Denied()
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
        self.pending[call.page] = (
            token,
            nonce,
            call,
            lang,
            time.monotonic() + 90,
            model,
        )
        # Only the protected POST document is allowed to capture audio.
        # Keep the existing tab-scoped session entirely in memory.
        desk = HTML.read_text()
        models = ",".join(available()) if self.spoken else ""
        html = (
            HTML.with_name("index.html")
            .read_text()
            .replace('<script defer src="./assets/livekit.js"></script>', "")
            .replace("./assets/", "/spreeair/assets/")
            .replace("<!-- voice -->", desk)
            .replace(
                '<html lang="de">',
                f'<html lang="{lang}" data-demo="chat" data-language="{lang}" data-adviser="{model}" data-advisers="{models}" data-nonce="{nonce}" data-competition="{int(competition_enabled())}" data-rebook="{int(rebooking_enabled())}" data-spoken="{int(self.spoken)}" data-profile="{self.profile}" data-page="{page}" data-generation="{call.generation}">',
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
        for key, nonce, call, lang, expiry, model in self.pending.values():
            if secrets.compare_digest(key, token):
                break
        else:
            raise Denied()
        if expiry <= time.monotonic() or not validate(call):
            raise Denied()
        self.pending.pop(call.page)
        self.current = (call.page, asyncio.current_task())
        try:
            # The single-use invitation expires at admission. Once admitted,
            # the issuer controls media lifetime and logout still cancels it.
            async with asyncio.timeout(expiry - time.monotonic()):
                await ws.prepare(req)
                if (
                    await ws.receive_str(timeout=2)
                ) != f"consent:{self.profile}:{nonce}":
                    raise Denied()
            await self.stream(ws, lang, validate, call, model)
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
            if self.offer:
                self.offer.close()
                self.offer = None
            self.current = None
            await ws.close()
        return ws

    async def stream(self, ws, lang, validate, call, model=""):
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
                        or not 0 < until < 2**53
                        or ids[0] == ids[1]
                        or not all(
                            re.fullmatch(r"PA_[A-Za-z0-9_-]{1,64}", s) for s in ids
                        )
                        or not validate(call)
                    ):
                        raise Denied()
                    remaining = until / 1000 - time.time()
                    if remaining < 0.001 or (self.profile == "mock" and remaining > 10):
                        raise Denied()
                    timer.reschedule(asyncio.get_running_loop().time() + remaining)
                    if self.spoken:
                        self.offer = VoiceOffer(
                            ws,
                            ids,
                            lang,
                            lambda: (
                                not ws.closed
                                and not peer.closed
                                and validate(call)
                                and asyncio.get_running_loop().time() < timer.when()
                            ),
                            model,
                        )
                    await ws.send_json({"ready_ms": int(remaining * 1000)})
                    jobs = [
                        asyncio.create_task(
                            relay(
                                src,
                                dst,
                                500 if self.profile == "mock" else None,
                                self.offer if src is ws else None,
                            )
                        )
                        for src, dst in ((ws, peer), (peer, ws))
                    ]
                    try:
                        await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
                    finally:
                        for job in jobs:
                            job.cancel()
                        await asyncio.gather(*jobs, return_exceptions=True)
