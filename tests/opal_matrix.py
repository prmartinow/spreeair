"""Opt-in metered voice probe. Pipe 16 kHz mono PCM16 of a synthetic BER status question."""
import asyncio
import json
import logging
import os
import sys
from time import monotonic
from unittest.mock import patch

import httpx
from starlette.websockets import WebSocketState

from spreeair import hotline, stream


PROMPT = """Du bist die deutschsprachige SpreeAir-Hotline. Zur aktuellen Lage in Berlin immer
lage aufrufen. Warte still auf das Ergebnis, ohne Ankündigung und ohne Zwischenmeldungen.
Nenne anschließend in genau einer kurzen Antwort die Lage und den Standort des Infoschalters."""


class Caller:
    client_state = application_state = WebSocketState.CONNECTED

    def __init__(self, clip):
        self.audio = bytes(32000) + clip
        self.start = monotonic()
        self.frame = 0
        self.last = self.done = 0
        self.events = []

    def event(self, *data):
        self.events.append([round(monotonic() - self.start, 2), *data])

    async def receive(self):
        await asyncio.sleep(max(0, self.start + self.frame / 50 - monotonic()))
        if self.done and monotonic() - max(self.last, self.done) > 2:
            return {"type": "websocket.disconnect"}
        offset = self.frame * 640
        self.frame += 1
        return {"type": "websocket.receive", "bytes": self.audio[offset:offset+640].ljust(640, b"\0")}

    async def send_bytes(self, data):
        if monotonic() - self.last > .35:
            self.event("audio")
        self.last = monotonic()

    async def send_json(self, msg):
        kind = msg["type"]
        if kind == "tool":
            self.event(msg["name"], msg["status"])
        elif kind == "transcript":
            if msg["role"] == "user":
                self.event("caller")
            else:
                text = msg["text"].lower()
                if "blau" in text:
                    self.done = monotonic()
                self.event("answer" if "blau" in text else "other", len(text))
        elif kind in {"error", "idle"}:
            self.event(kind)


async def probe(clip, delay, asynchronous, keepalive, speculative=True):
    caller = Caller(clip)

    async def airline(request):
        assert request.method == "GET"
        if request.url.path.endswith("/lage"):
            await asyncio.sleep(delay)
            return httpx.Response(200, json={"meldungen": [
                {"zeit": "17:00", "text": "Bodenpersonal im Streik. Der Infoschalter ist in Halle Blau."}]})
        return httpx.Response(404)

    model = hotline.RealtimeModel

    def configure(**kwargs):
        options = dict(kwargs["experiments"])
        for flag, enabled in (("async-tools:1", asynchronous), ("tool-keepalive:1", keepalive)):
            options.pop(flag, None)
            if enabled:
                options[flag] = True
        options.pop("speculative-inference:1", None)
        if speculative:
            options["speculative-inference:1"] = {"tools": list(hotline.PUBLIC_LOOKUPS)}
        kwargs["experiments"] = options
        return model(**kwargs)

    def factory(**kwargs):
        partner = hotline.Partner("fixture", transport=httpx.MockTransport(airline), allow_writes=False)
        with patch.object(hotline, "Partner", return_value=partner), \
                patch.object(hotline, "RealtimeModel", configure), \
                patch.object(hotline, "_instructions", return_value=PROMPT):
            return hotline.create_session(**kwargs)

    await stream.bridge(caller, factory, language="de", resume_question="", limit=24)
    print(json.dumps(dict(delay=delay, asynchronous=asynchronous, keepalive=keepalive,
                          speculative=speculative, elapsed=round(monotonic()-caller.start, 2),
                          events=caller.events)), flush=True)


async def run(clip, *, control=False):
    assert 32000 <= len(clip) <= 160000
    assert "SPREEAIR_KEY" not in os.environ
    os.environ["SPREEAIR_KEY"] = "mock-only"
    logging.disable(logging.CRITICAL)
    async with asyncio.timeout(220):
        for delay in (.05, 5):
            if control:
                await probe(clip, delay, False, False, speculative=False)
                continue
            for pair in ((False, False), (True, False), (False, True), (True, True)):
                await probe(clip, delay, *pair)


if __name__ == "__main__" and sys.argv[1:] in (["--metered"], ["--metered", "--control"]):
    asyncio.run(run(sys.stdin.buffer.read(160001), control="--control" in sys.argv))
