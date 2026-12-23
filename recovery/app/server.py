"""Non-deployable private rehearsal. No live or public listener mode."""

import asyncio
import collections
import contextlib
import hmac
import os
import time
import weakref
from pathlib import Path

from aiohttp import web

from adapters import journal
from adapters.voice import CACHE, Studio
from app.runtime import Runtime
from core.session import Denied

HERE = Path(__file__).resolve().parents[1]
ASSETS = {
    f: HERE.parent / "web" / f
    for f in ("style.css", "live.css", "language.js", "mark.svg", "dm-sans.woff2")
}
ASSETS.update({f: HERE / "web" / f for f in ("index.html", "pilot.css", "pilot.js")})
ASSETS["livekit.js"] = CACHE / "livekit.js"


@web.middleware
async def private(req, handler):
    try:
        if req.host not in ("127.0.0.1:8797", "localhost:8797"):
            raise Denied()
        if req.headers.get("Origin", "http://" + req.host) != "http://" + req.host:
            raise Denied()
        res = await handler(req)
    except (Denied, KeyError, ValueError, TypeError):
        res = web.json_response({"error": "denied"}, status=403)
    res.headers.update(
        {
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'self'; connect-src 'self' ws://127.0.0.1:7880 http://127.0.0.1:7880; media-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'",
        }
    )
    return res


def build(root, password, *, native_factory=None):
    if not password or len(password) < 8:
        raise ValueError("Provide a private offline entry code (8+ characters)")
    runtime = Runtime(root, Studio(), native_factory=native_factory)
    attempts = collections.deque()
    locks = weakref.WeakValueDictionary()

    def lock_for(page):
        return locks.setdefault(page, asyncio.Lock())

    async def api(req):
        if req.content_type != "application/json":
            raise Denied()
        data = await req.json()
        op = req.match_info["op"]
        if not isinstance(data, dict):
            raise Denied()
        if op == "entry":
            now = time.monotonic()
            while attempts and attempts[0] < now - 60:
                attempts.popleft()
            if len(attempts) >= 10 or not isinstance(data.get("password"), str):
                raise Denied()
            if not hmac.compare_digest(data["password"].encode(), password.encode()):
                attempts.append(now)
                raise Denied()
            return web.json_response({"page": runtime.pages.admit(), "generation": 0})
        page = runtime.pages.key(req.headers.get("X-Page", ""))
        gen = data.pop("generation", None)
        if type(gen) != int:
            raise Denied()
        schema = {
            "directory": set(),
            "start": {"lang", "mode", "consent"},
            "events": set(),
            "message": {"text", "lang", "seen"},
            "interrupt": set(),
            "playback": {"speech"},
            "end": set(),
            "logout": set(),
            "restore": {"lang"},
            "resume": set(),
            "rejoin": set(),
            "language": {"lang"},
        }
        if schema.get(op) != set(data) or data.get("lang", "en") not in ("en", "de"):
            raise Denied()
        async with lock_for(page):
            call = runtime.pages.get(page, gen)
            if op == "directory":
                return web.json_response(runtime.directory())
            x = runtime.active.get(page)
            if op in ("end", "logout"):
                runtime.pages.end(call, logout=op == "logout")
                runtime.active.pop(page, None)
                if x:
                    await x.finish()
                return web.json_response({"generation": gen + 1})
            if op == "start":
                if (
                    x
                    or data["mode"] not in ("chat", "voice")
                    or data["consent"] is not True
                ):
                    raise Denied()
                x = runtime.open(call, data["mode"], data["lang"])
                try:
                    ticket = await x.connect()
                except Exception:
                    runtime.pages.end(x.call, logout=True)
                    runtime.active.pop(page, None)
                    await x.finish()
                    raise
                return web.json_response({"generation": gen + 1, **ticket})
            if call.thread and not x and op == "events":
                return web.json_response({"restore": True})
            if op == "restore":
                x = runtime.recover(call, data["lang"])
                paused = x.idle.paused
                ticket = {} if paused else await x.connect()
                if not paused:
                    x.remind()
                return web.json_response(
                    {
                        "generation": x.call.generation,
                        "paused": paused,
                        "verify": x.reverify,
                        **ticket,
                    }
                )
            if not x or x.call != call:
                raise Denied()
            x.check()
            runtime.pages.check(call, renew=True)
            if op == "events":
                return web.json_response(
                    {
                        "events": x.events,
                        "speech": x.playout.current,
                        "paused": x.idle.paused,
                        "goals": {} if x.reverify else x.goals.read().get("goals", {}),
                        "input": x.voice.frames if x.voice else None,
                        "models": ["Opal · loopback", "Pydantic AI · FunctionModel"]
                        if x.native
                        else [
                            "LiveKit · offline" if x.voice else "Chat · offline",
                            "Pydantic AI · FunctionModel",
                        ],
                        "usage": x.usage.snapshot(),
                        "cost": 0,
                    }
                )
            if op == "message":
                if (
                    not isinstance(data["text"], str)
                    or not 1 <= len(data["text"].strip()) <= 1000
                ):
                    raise Denied()
                x.lang = data["lang"]
                if type(data["seen"]) != int:
                    raise Denied()
                x.message(data["text"].strip(), data["seen"])
            if op == "language":
                x.lang = data["lang"]
            if op == "playback":
                if not isinstance(data["speech"], str):
                    raise Denied()
                x.observed_audio(data["speech"])
            if op == "interrupt":
                x.interrupt()
            if op in ("resume", "rejoin"):
                if x.idle.paused != (op == "resume"):
                    raise Denied()
                ticket = await x.connect()
                if op == "rejoin":
                    x.remind()
                return web.json_response(ticket)
            return web.json_response({})

    async def check_idle(page, x):
        guard = lock_for(page)
        if guard.locked():
            return
        async with guard:
            if runtime.active.get(page) is not x:
                return
            try:
                x.check()
                await x.idle.tick(x)
            except Denied:
                runtime.active.pop(page, None)
                with contextlib.suppress(Denied):
                    runtime.pages.end(x.call, logout=True)
                await x.finish()

    async def sweep():
        while True:
            await asyncio.sleep(0.2)
            await asyncio.gather(
                *(check_idle(p, x) for p, x in list(runtime.active.items()))
            )
            with runtime.pages.conn:
                runtime.pages.conn.execute(
                    "delete from links where deadline<=?", (time.time(),)
                )
                runtime.pages.conn.execute(
                    "delete from pages where expires<=?", (time.time(),)
                )

    async def resources(app):
        await runtime.studio.start()
        task = asyncio.create_task(sweep())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            for x in runtime.active.values():
                await x.finish()
            await runtime.studio.stop()

    async def asset(req):
        name = req.match_info.get("file", "index.html")
        if name not in ASSETS:
            raise web.HTTPNotFound()
        return web.FileResponse(ASSETS[name])

    app = web.Application(middlewares=[private], client_max_size=8192)
    app.cleanup_ctx.append(resources)
    app.router.add_get("/", asset)
    app.router.add_get("/assets/{file}", asset)
    app.router.add_post("/api/{op}", api)
    return app


if __name__ == "__main__":
    import fcntl
    import getpass

    os.umask(0o077)
    import socket

    if {name for _, name in socket.if_nameindex()} != {"lo", "test0"}:
        raise SystemExit("Use the isolated fixture namespace")
    root = Path(os.environ.get("TEST_RUNTIME", HERE / ".runtime"))
    root.mkdir(exist_ok=True)
    guard = (root / "writer").open("a")
    fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
    app = build(root, os.environ.pop("REHEARSAL_PASSWORD", None) or getpass.getpass())
    journal.setup(root)
    try:
        web.run_app(app, host="127.0.0.1", port=8797, access_log=None, print=None)
    finally:
        journal.DBOS.destroy()
