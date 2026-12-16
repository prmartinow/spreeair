"""Passenger hotline rehearsal app. The user starts a fresh, isolated simulation each time."""

from collections import OrderedDict
from pathlib import Path
from secrets import token_urlsafe
from threading import Lock
from time import monotonic

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import deepslate, speech, playback
from .airline import SCENARIOS, Airline
from .call import Call, StaleTurn


class Sessions:
    """Bound memory and expire idle sessions in this single-worker simulator."""

    def __init__(self, clock):
        self.clock = clock
        self.items = OrderedDict()
        self.lock = Lock()

    def get(self, key: str, scenario: str | None = None, *, direct=True) -> Call:
        with self.lock:
            now = monotonic()
            while self.items and next(iter(self.items.values()))[0] < now - 1800:
                self.items.popitem(last=False)
            if key in self.items:
                _, call = self.items.pop(key)
            elif scenario in SCENARIOS:
                call = Call(Airline(scenario, clock=self.clock), direct=direct)
                if len(self.items) >= 128:
                    self.items.popitem(last=False)
            else:
                raise HTTPException(404, "This call expired. Start a new call.")
            self.items[key] = (now, call)
            return call


class Start(BaseModel):
    scenario: str = "standard"


class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    utterance: str = Field(min_length=1, max_length=1000)
    version: int = Field(ge=0, strict=True)
    decision: str = Field(default="", max_length=80)


def create_app(*, gate=None, clock=None):
    app = FastAPI(title="SpreeAir", docs_url=None, redoc_url=None, openapi_url=None)
    web = Path(__file__).resolve().parents[1] / "web"
    browser = Sessions(clock)
    hosted = Sessions(clock)

    # The optional provider endpoint uses its own secret, session store and rules.
    def from_provider(key: str, text: str):
        return hosted.get(key, "standard", direct=False).turn(text)

    deepslate.install(app, from_provider)
    if gate is None:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"])
    else:
        app.middleware("http")(gate)

    @app.middleware("http")
    async def browser_headers(request: Request, call_next):
        origin = request.headers.get("origin")
        if gate is None and origin and request.url.path.startswith("/api/"):
            if origin != str(request.base_url).rstrip("/"):
                return JSONResponse({"detail": "Use the local demo."}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        if gate is not None:
            response.headers.setdefault(
                "Content-Security-Policy",
                "default-src 'self'; frame-ancestors 'none'; form-action 'self'; "
                "object-src 'none'; base-uri 'none'",
            )
        return response

    @app.get("/")
    def home():
        return FileResponse(web / "index.html")

    @app.post("/api/calls")
    def start(body: Start):
        if body.scenario not in SCENARIOS:
            raise HTTPException(422, "Unknown rehearsal.")
        key = token_urlsafe(24)
        call = browser.get(key, body.scenario)
        return {"id": key, "speech": speech.is_ready(), "playback": playback.is_ready(), **call.data()}

    @app.get("/api/calls/{key}")
    def current(key: str):
        call = browser.get(key)
        with call.lock:
            return call.data()

    @app.post("/api/calls/{key}/turn")
    def turn(key: str, body: Turn):
        try:
            return browser.get(key).turn(body.utterance, version=body.version, decision=body.decision)
        except StaleTurn:
            raise HTTPException(409, "A newer turn was received. Review your current offer.")

    @app.get("/api/calls/{key}/audio/{version}")
    def audio(key: str, version: int):
        call = browser.get(key)
        with call.lock:
            call.refresh_offer()
            if version != call.version:
                raise HTTPException(409, "That reply is out of date.")
            reply = call.reply
        try:
            audio = playback.synthesize(reply)
            with call.lock:
                call.refresh_offer()
                if version != call.version:
                    raise HTTPException(409, "That reply is out of date.")
            return Response(audio, media_type="audio/wav")
        except RuntimeError:
            raise HTTPException(503, "Offline playback unavailable.")

    @app.post("/api/transcribe")
    async def transcribe(request: Request):
        if request.headers.get("content-type") != "application/octet-stream":
            raise HTTPException(415, "Expected raw microphone audio.")
        audio = bytearray()
        async for part in request.stream():
            if len(audio) + len(part) > speech.MAX_BYTES:
                raise HTTPException(413, "Please keep the recording under 30 seconds.")
            audio.extend(part)
        try:
            text = await run_in_threadpool(speech.transcribe, bytes(audio))
        except ValueError:
            raise HTTPException(422, "Please record that again.")
        except RuntimeError:
            raise HTTPException(503, "Speech recognition is unavailable. Type your reply.")
        return {"text": text}

    app.mount("/assets", StaticFiles(directory=web), name="assets")
    return app


app = create_app()
