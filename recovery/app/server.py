"""Shared hotline UI. The default launcher is restricted to local rehearsal."""

import asyncio
import collections
import contextlib
import hmac
import json
import math
import os
import re
import secrets
import tempfile
import time
import weakref
from pathlib import Path

from aiohttp import web

from adapters import journal
from app import adviser, telemetry
from app.runtime import Runtime
from core.session import Denied
from domains.spreeair.cases import ROLES, competition_enabled, rebooking_enabled

HERE = Path(__file__).resolve().parents[1]
ASSETS = {
    f: HERE.parent / "web" / f
    for f in ("style.css", "live.css", "language.js", "mark.svg", "dm-sans.woff2")
}
ASSETS.update({f: HERE / "web" / f for f in ("index.html", "pilot.css", "pilot.js")})
ASSETS["livekit.js"] = HERE.parent / ".cache/livekit.js"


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


DIRECTORY = Path("/directory/passengers.json")


def passenger_directory(exercises):
    """Overlay test activity only on a unique, exact match in the private snapshot."""
    try:
        with DIRECTORY.open("rb") as source:
            data = json.loads(source.read(1024 * 1024))
        rows = data["rows"]
        if (
            type(rows) is not list
            or not rows
            or type(data["total"]) is not int
            or len(rows) != data["total"]
            or set(data) != {"total", "rows"}
        ):
            return exercises
        fields = {"name", "year", "city", "flight", "destination"}
        for row in rows:
            if type(row) is not dict or set(row) not in (
                fields - {"year"},
                fields,
                fields | {"birthplace"},
            ):
                return exercises
            if any(
                type(s) is not str
                or not s.isprintable()
                or not s.strip()
                or len(s) > 120
                for s in row.values()
            ):
                return exercises
            if (
                ("year" in row and not re.fullmatch(r"[0-9]{4}", row["year"]))
                or not re.fullmatch(r"SPR ?[0-9]{1,5}", row["flight"])
                or not re.fullmatch(r"[A-Z]{3}", row["destination"])
            ):
                return exercises
            row["flight"] = row["flight"].replace(" ", "")
            row.update(status="directory", history=[])
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        return exercises

    # A missing year can hide a duplicate. Keep the two views independent.
    if any("year" not in row for row in rows):
        return {"passengers": rows, "exercises": exercises}

    for role in exercises:
        matches = [r for r in rows if all(r[k] == role[k] for k in fields)]
        if len(matches) == 1:
            matches[0].update(role)
    return rows


def validate_entry_code(password):
    if (
        not password
        or len(password) < 8
        or not password.isprintable()
        or not password.strip()
    ):
        raise ValueError("Provide a printable entry code (8+ characters)")


def build(root, password, *, native_factory=None, demo=False, browser_voice=None):
    validate_entry_code(password)
    if browser_voice and not demo:
        raise ValueError("Protected demo only")
    studio = None
    if not demo:
        from adapters.voice import Studio

        studio = Studio()
    elif native_factory is not None:
        raise ValueError("No media in the chat demo")
    runtime = Runtime(root, studio, native_factory=native_factory)
    # A browser session owns its fictional passenger state. Only the opaque
    # page lookup and deterministic workflow database are process-wide.
    sandboxes = {}

    def discard(page):
        if browser_voice:
            browser_voice.stop(page)
        entry = sandboxes.pop(page, None)
        if entry:
            work, sandbox = entry
            for conn in (
                sandbox.pages.conn,
                sandbox.graph.db,
                sandbox.cases.db,
                sandbox.outbox.db,
            ):
                conn.close()
            work.cleanup()

    def admit():
        if not demo:
            return runtime.pages.admit()
        work = tempfile.TemporaryDirectory(dir=root)
        path = Path(work.name)
        journal.initialize_actions(path)
        sandbox = Runtime(path, None)
        token = sandbox.pages.admit()
        sandboxes[sandbox.pages.key(token)] = (work, sandbox)
        return token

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
            while attempts and attempts[0] <= now - 60:
                attempts.popleft()
            if len(attempts) >= 10:
                remaining = max(1, math.ceil(attempts[0] + 60 - now))
                return web.json_response(
                    {"error": "wait"},
                    status=429,
                    headers={"Retry-After": str(remaining)},
                )
            if demo and len(sandboxes) >= 12:
                return web.json_response({"error": "capacity"}, status=503)
            if not isinstance(data.get("password"), str):
                raise Denied()
            if not hmac.compare_digest(data["password"].encode(), password.encode()):
                attempts.append(now)
                raise Denied()
            info = {"page": admit(), "generation": 0}
            if demo and competition_enabled():
                info["competition"] = True
                info["rebook"] = rebooking_enabled()
            if browser_voice and browser_voice.available():
                info["voice"] = browser_voice.profile
            return web.json_response(info)
        page = runtime.pages.key(req.headers.get("X-Page", ""))
        instance = sandboxes[page][1] if demo else runtime
        if demo and (
            op in ("rejoin", "playback", "interrupt")
            or (op == "start" and data.get("mode") != "chat")
        ):
            raise Denied()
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
            if demo and page not in sandboxes:
                raise Denied()
            call = instance.pages.get(page, gen)
            if op == "directory":
                rows = instance.directory()
                if demo and rebooking_enabled():
                    from app import rebooking

                    async def history(role, row):
                        try:
                            async with asyncio.timeout(0.75):
                                reply = await rebooking.ask(
                                    "directory",
                                    "en",
                                    role=role.subject,
                                    number="history",
                                )
                            if reply.get("state") == "history":
                                row["history"] = [
                                    {"at": h["at"], "change": h["change"]}
                                    for h in reply["history"]
                                    if type(h["at"]) is int
                                    and h["change"]
                                    in (
                                        "booking_confirmed",
                                        "booking_pending",
                                        "booking_unknown",
                                        "booking_rejected",
                                        "callback_requested",
                                        "callback_pending",
                                        "callback_unknown",
                                        "callback_rejected",
                                    )
                                ]
                            else:
                                row["unavailable"] = True
                        except (TimeoutError, KeyError, ValueError, TypeError, OSError):
                            row["unavailable"] = True

                    await asyncio.gather(
                        *(history(r, row) for r, row in zip(ROLES, rows, strict=True))
                    )
                if demo and competition_enabled():
                    rows = passenger_directory(rows)
                return web.json_response(rows)
            x = instance.active.get(page)
            if op in ("end", "logout"):
                instance.pages.end(call, logout=op == "logout")
                instance.active.pop(page, None)
                if x:
                    await x.finish()
                if op == "logout":
                    discard(page)
                return web.json_response({"generation": gen + 1})
            if op == "start":
                if (
                    x
                    or data["mode"] not in ("chat", "voice")
                    or data["consent"] is not True
                ):
                    raise Denied()
                if browser_voice:
                    browser_voice.stop(page)
                x = instance.open(call, data["mode"], data["lang"])
                if demo and rebooking_enabled():
                    x.adviser.model = adviser.configured()
                try:
                    ticket = await x.connect()
                except Exception:
                    instance.pages.end(x.call, logout=True)
                    instance.active.pop(page, None)
                    await x.finish()
                    raise
                return web.json_response({"generation": gen + 1, **ticket})
            if call.thread and not x and op == "events":
                return web.json_response({"restore": True})
            if op == "restore":
                x = instance.recover(call, data["lang"])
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
            instance.pages.check(call, renew=True)
            if op == "events":
                if x.decision and x.decision[2] == x.sequence and not x.delivery:
                    x.delivery = secrets.token_urlsafe(24)
                return web.json_response(
                    {
                        "events": x.events,
                        "delivery": x.delivery if x.decision else None,
                        "booking": x.booking(),
                        "speech": x.playout.current,
                        "paused": x.idle.paused,
                        "goals": {} if x.reverify else x.goals.read().get("goals", {}),
                        "input": x.voice.frames if x.voice else None,
                        "advice": x.adviser.note,
                        "models": ["Competition API"]
                        + ([x.adviser.model] if x.adviser.model else [])
                        if x.desk
                        else ["Opal · loopback", "Pydantic AI · FunctionModel"]
                        if x.native
                        else [
                            "LiveKit · offline" if x.voice else "Chat · scripted",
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
                seen = data["seen"]
                if x.decision:
                    seen = (
                        x.sequence
                        if x.delivery and seen == [x.sequence, x.delivery]
                        else None
                    )
                elif type(seen) != int:
                    raise Denied()
                x.message(data["text"].strip(), seen)
            if op == "language":
                x.adviser.clear()
                x.decision = None
                if x.change and not x.change.done():
                    x.change.cancel()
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

    async def check_idle(runtime, page, x):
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

    def instances():
        return [s for _, s in sandboxes.values()] if demo else [runtime]

    async def sweep():
        while True:
            await asyncio.sleep(0.2)
            await asyncio.gather(
                *(
                    check_idle(s, p, x)
                    for s in instances()
                    for p, x in list(s.active.items())
                )
            )
            for s in instances():
                with s.pages.conn:
                    s.pages.conn.execute(
                        "delete from links where deadline<=?", (time.time(),)
                    )
                    s.pages.conn.execute(
                        "delete from pages where expires<=? or deadline<=?",
                        (time.time(), time.time()),
                    )
            for page, (_, s) in list(sandboxes.items()):
                if (
                    not lock_for(page).locked()
                    and not s.active
                    and not s.pages.conn.execute("select 1 from pages").fetchone()
                ):
                    discard(page)

    diagnostics = telemetry.Diagnostics()

    @web.middleware
    async def measure(req, handler):
        token = telemetry.CURRENT.set(diagnostics)
        try:
            return await handler(req)
        finally:
            telemetry.CURRENT.reset(token)

    async def resources(app):
        if studio:
            await studio.start()
        # Only the persistent rehearsal runtime owns active LiveKit intervals.
        # The protected web demo has disposable per-page databases.
        if not demo:
            duration = telemetry.Sender(telemetry.DURATION)
            if duration.enabled:
                runtime.outbox.sender = duration
        task = asyncio.create_task(sweep())
        try:
            yield
        finally:
            await diagnostics.traces.close()
            if runtime.outbox.sender:
                await runtime.outbox.sender.close()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            for s in instances():
                for x in s.active.values():
                    await x.finish()
            for page in list(sandboxes):
                discard(page)
            if studio:
                await studio.stop()

    async def asset(req):
        name = req.match_info.get("file", "index.html")
        if demo and name == "livekit.js":
            raise web.HTTPNotFound()
        if demo and name == "index.html":
            html = (
                ASSETS[name]
                .read_text()
                .replace('<script defer src="./assets/livekit.js"></script>', "")
            )
            return web.Response(
                text=html.replace(
                    '<html lang="en">', '<html lang="en" data-demo="chat">'
                ),
                content_type="text/html",
            )
        if browser_voice and name in ("voice.js", "pcm.js"):
            return web.FileResponse(HERE / "web" / name)
        if name not in ASSETS:
            raise web.HTTPNotFound()
        return web.FileResponse(ASSETS[name])

    prefix = "/spreeair" if demo else ""
    if demo:
        from app.demo import VOICE_PAGE, protected
    app = web.Application(
        middlewares=[protected if demo else private, measure], client_max_size=8192
    )
    if demo:

        async def health(req):
            return web.Response(text="ok")

        app.router.add_get("/healthz", health)
    app.cleanup_ctx.append(resources)
    app.router.add_get(prefix + "/", asset)
    app.router.add_get(prefix + "/assets/{file}", asset)
    app.router.add_post(prefix + "/api/{op}", api)
    if browser_voice:
        if browser_voice.spoken:
            app.cleanup_ctx.append(browser_voice.desk_socket)

        def valid(call):
            return (
                call.page in sandboxes
                and sandboxes[call.page][1].pages.get(call.page, call.generation)
                == call
            )

        async def voice_page(req):
            if (
                req.raw_path != "/spreeair/voice/"
                or req.content_type != "application/x-www-form-urlencoded"
            ):
                raise Denied()
            data = await req.post()
            fields = {"page", "generation", "lang"}
            if len(data) != len(set(data)) or set(data) != fields:
                raise Denied()
            page = runtime.pages.key(data["page"])
            async with lock_for(page):
                call = sandboxes[page][1].pages.get(page, int(data["generation"]))
                response = browser_voice.issue(
                    call,
                    data["lang"],
                    data["page"],
                    adviser.configured()
                    if browser_voice.spoken and browser_voice.profile == "preview"
                    else "",
                )
                req[VOICE_PAGE] = True
                return response

        async def voice_audio(req):
            return await browser_voice.open(req, valid)

        app.router.add_post("/spreeair/voice/", voice_page)
        app.router.add_get("/spreeair/voice/audio", voice_audio, allow_head=False)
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
