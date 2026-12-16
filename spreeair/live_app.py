"""Private competition hotline. Deploy separately from the offline rehearsal."""

import asyncio
import logging
import os
from contextlib import suppress
from collections import deque
from pathlib import Path
from time import monotonic

from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import FileResponse, RedirectResponse, Response

from starlette.websockets import WebSocketDisconnect, WebSocketState

from .access import LOGIN, _allow, configured_gate

WEB = Path(__file__).resolve().parents[1] / "web"
ASSETS = {"live.js", "live.css", "processor.js", "style.css", "mark.svg", "dm-sans.woff2"}
ENTRY = LOGIN.replace("Private rehearsal", "Anruf").replace(
    "PRIVATE REHEARSAL", "LIVE · BER"
).replace("Strike day at BER", "SpreeAir Hotline").replace(
    "Use the code from your host to open the passenger hotline simulator.",
    "Nur für das Wettbewerbsteam. Bitte den persönlichen Zugangscode eingeben.",
).replace("Entry code", "Zugangscode").replace("Open simulator", "Zur Hotline")


def create_app():
    # Keep provider URLs, passenger details and transcripts out of service logs.
    for name in ("livekit", "deepslate", "httpx", "httpcore"):
        logger = logging.getLogger(name)
        logger.handlers = [logging.NullHandler()]
        logger.propagate = False
    from .hotline import create_session
    from .stream import bridge

    required = ("SPREEAIR_KEY", "DEEPSLATE_VENDOR_ID", "DEEPSLATE_ORGANIZATION_ID",
                "DEEPSLATE_API_KEY", "DEEPSLATE_HOSTED_VOICE_ID")
    if not all(os.getenv(key, "").strip() for key in required):
        raise RuntimeError("Missing hotline credentials")
    writable = os.getenv("SPREEAIR_ALLOW_WRITES", "") == "confirmed"
    return make_app(bridge, create_session, writable=writable)


def make_app(run, factory, *, writable=False):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    gate = configured_gate(mount="/live", template=ENTRY)
    active = asyncio.Lock()
    calls = deque()
    app.middleware("http")(gate)

    @app.middleware("http")
    async def headers(request: Request, call_next):
        if request.url.path == "/live" and request.method in ("GET", "HEAD"):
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

    @app.websocket("/live/api/live")
    async def voice(socket: WebSocket):
        # Starlette's HTTP middleware does not run on a WebSocket handshake.
        token = socket.cookies.get(gate.cookie)
        expiry = gate.sessions.get(token, 0)
        if (socket.scope["scheme"] != "wss" or socket.headers.getlist("host") != [gate.host]
                or socket.headers.getlist("origin") != [f"https://{gate.host}"]
                or expiry <= monotonic() or socket.url.query):
            await socket.close(code=1008)
            return
        await socket.accept()
        if active.locked() or not _allow(calls, 6):
            await socket.send_json({"type": "error", "message":
                                    "Die Leitung ist belegt. Bitte gleich erneut versuchen."})
            await socket.close(code=1013)
            return
        async with active:
            await run(socket, factory, allow_writes=writable, limit=min(270, expiry - monotonic()))
        if (socket.client_state == WebSocketState.CONNECTED
                and socket.application_state == WebSocketState.CONNECTED):
            with suppress(WebSocketDisconnect):
                await socket.close()

    return app
