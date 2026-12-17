"""Authenticated voice and text access to the competition airline."""

import asyncio
import logging
import os
from collections import deque
from contextlib import suppress
from functools import partial
from hashlib import sha256
from pathlib import Path
from secrets import token_urlsafe
from time import monotonic

from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import FileResponse, RedirectResponse, Response

from starlette.websockets import WebSocketDisconnect, WebSocketState

from .access import LOGIN, configured_gate

STARTS_PER_MINUTE = 3
QUESTION_TTL = 15 * 60
WEB = Path(__file__).resolve().parents[1] / "web"
ASSETS = {"language.js", "live.js", "live.css", "processor.js", "style.css", "mark.svg", "dm-sans.woff2"}
LANGUAGE = (WEB / "language.js").read_text(encoding="utf-8")
PICKER = """<select id="language" aria-label="Sprache" data-aria="Language" autocomplete="off">
      <option lang="en" value="en" selected>English</option>
      <option lang="de" value="de">Deutsch</option>
    </select>"""
PICKER_CSS = """#language {margin-left:auto; background:white; border:1px solid #d6dcda; border-radius:10px;
      color:#152f40; font:600 14px/1.3 system-ui,sans-serif; height:40px; padding:0 10px; cursor:pointer}"""
ENTRY = LOGIN.replace('<html lang="en">', '<html lang="de">').replace(
    "</style>", PICKER_CSS + "</style>"
).replace("</header>", PICKER + "</header>").replace("Private rehearsal", "Live").replace(
    "PRIVATE REHEARSAL", "LIVE · BER"
).replace("Strike day at BER", "SpreeAir Hotline").replace(
    "Use the code from your host to open the passenger hotline simulator.",
    '<span data-en="For the competition team only. Enter your team access code.">'
    'Nur für das Wettbewerbsteam. Bitte den Teamcode eingeben.</span>',
).replace("Entry code", '<span data-en="Access code">Zugangscode</span>').replace(
    "Open simulator", '<span data-en="Open hotline">Zur Hotline</span>'
)


def create_app():
    # Keep provider URLs, passenger details and transcripts out of service logs.
    for name in ("livekit", "deepslate", "httpx", "httpcore"):
        logger = logging.getLogger(name)
        logger.handlers = [logging.NullHandler()]
        logger.propagate = False
    from .hotline import create_session
    from .partner import BookingCoordinator
    from .stream import bridge

    required = ("SPREEAIR_KEY", "DEEPSLATE_VENDOR_ID", "DEEPSLATE_ORGANIZATION_ID",
                "DEEPSLATE_API_KEY", "DEEPSLATE_HOSTED_VOICE_ID")
    if not all(os.getenv(key, "").strip() for key in required):
        raise RuntimeError("Missing hotline credentials")
    writable = os.getenv("SPREEAIR_ALLOW_WRITES", "") == "confirmed"
    factory = partial(create_session, coordinator=BookingCoordinator())
    return make_app(bridge, factory, writable=writable)


def _login_fingerprint(gate, headers, expiry):
    # Match the gate's authenticated cookie, even when a parent path sends the
    # same cookie name. Keep only a digest in the rolling call history.
    for header in headers.getlist("cookie"):
        for pair in header.split(";"):
            name, _, token = pair.strip().partition("=")
            if name == gate.cookie and gate.sessions.get(token) == expiry:
                return sha256(token.encode()).digest()
    return None


def make_app(run, factory, *, writable=False):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    gate = configured_gate(mount="/live", template=ENTRY, script=LANGUAGE)
    configured = os.getenv("SPREEAIR_MAX_CALLS", "5")
    if configured not in {"1", "2", "3", "4", "5"}:
        raise RuntimeError("SPREEAIR_MAX_CALLS must be an integer from 1 to 5")
    capacity = int(configured)
    active = 0
    starts = deque()
    # One opaque handle per paused tab. Only a short assistant question is retained.
    questions = {}

    def save_question(login, expiry, question):
        key = (login, token_urlsafe(24))
        deadline = min(expiry, monotonic() + QUESTION_TTL)
        questions[key] = (deadline, question)
        asyncio.get_running_loop().call_later(deadline - monotonic(), questions.pop, key, None)
        return key[1]

    app.middleware("http")(gate)

    @app.middleware("http")
    async def headers(request: Request, call_next):
        if request.url.path in {"/", "/live"} and request.method in ("GET", "HEAD"):
            return RedirectResponse(gate.public_path, 307)
        result = await call_next(request)
        result.headers["Cache-Control"] = "no-store"
        result.headers["X-Content-Type-Options"] = "nosniff"
        result.headers["Referrer-Policy"] = "same-origin"
        result.headers["Permissions-Policy"] = "microphone=(self), camera=(), geolocation=()"
        result.headers.setdefault(
            "Content-Security-Policy",
            f"default-src 'self'; connect-src 'self' wss://{gate.host}; "
            "frame-ancestors 'none'; form-action 'self'; object-src 'none'; base-uri 'none'",
        )
        return result

    @app.get("/live/")
    async def home():
        return FileResponse(WEB / "live.html")

    @app.get("/live/assets/{asset}")
    async def assets(asset: str):
        if asset not in ASSETS:
            return Response(status_code=404)
        return FileResponse(WEB / asset)

    # The page appends the interface language. A bare path means English, the default.
    @app.websocket("/live/api/live")
    @app.websocket("/live/api/chat")
    @app.websocket("/live/api/live/en")
    @app.websocket("/live/api/chat/en")
    @app.websocket("/live/api/live/de")
    @app.websocket("/live/api/chat/de")
    @app.websocket("/live/api/live/en/resume")
    @app.websocket("/live/api/live/de/resume")
    @app.websocket("/live/api/chat/en/resume")
    @app.websocket("/live/api/chat/de/resume")
    async def connect(socket: WebSocket):
        nonlocal active
        # Starlette's HTTP middleware does not run on a WebSocket handshake.
        expiry = gate.session_expiry(socket.headers)
        if (socket.scope["scheme"] != "wss" or socket.headers.getlist("host") != [gate.host]
                or socket.headers.getlist("origin") != [f"https://{gate.host}"]
                or expiry <= monotonic() or socket.url.query):
            await socket.close(code=1008)
            return
        await socket.accept()
        now = monotonic()
        login = _login_fingerprint(gate, socket.headers, expiry)
        if login is None or expiry <= now:
            await socket.close(code=1008)
            return

        # On the single worker's event loop, check and reserve without awaiting.
        # Only admitted calls consume a start. A busy caller never waits in a queue.
        while starts and starts[0][0] <= now - 60:
            starts.popleft()
        if active >= capacity:
            error = "Alle Leitungen sind belegt. Bitte gleich erneut versuchen."
        elif (len(starts) >= STARTS_PER_MINUTE * capacity
              or sum(key == login for _, key in starts) >= STARTS_PER_MINUTE):
            error = "Zu viele Anrufe. Bitte in einer Minute erneut versuchen."
        else:
            error = None
        if error:
            await socket.send_json({"type": "error", "message": error})
            await socket.close(code=1013)
            return

        starts.append((now, login))
        active += 1
        try:
            path = socket.url.path.removesuffix("/resume")
            chat = path.startswith("/live/api/chat")
            options = {}
            if chat:
                options["text_only"] = True
            else:
                options["save_question"] = partial(save_question, login, expiry)
            if path.endswith("/de"):
                options["language"] = "de"
            if path != socket.url.path:
                # The browser can return a handle, never text for the agent to speak.
                # Keep handles out of URLs and consume only after admission.
                question = ""
                if not chat:
                    try:
                        async with asyncio.timeout(3):
                            frame = await socket.receive()
                    except TimeoutError:
                        await socket.close(code=1008)
                        return
                    if frame["type"] == "websocket.disconnect":
                        return
                    handle = frame.get("text")
                    if not isinstance(handle, str) or len(handle) > 32:
                        await socket.close(code=1008)
                        return
                    deadline, saved = questions.pop((login, handle), (0, ""))
                    if monotonic() < deadline:
                        question = saved
                options["resume_question"] = question
            limit = min(270, expiry - monotonic())
            if limit <= 0:
                await socket.close(code=1008)
                return
            await run(socket, factory, allow_writes=writable, limit=limit, **options)
        finally:
            active -= 1
        if (socket.client_state == WebSocketState.CONNECTED
                and socket.application_state == WebSocketState.CONNECTED):
            with suppress(WebSocketDisconnect):
                await socket.close()

    return app
