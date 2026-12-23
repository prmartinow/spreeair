"""One injected, read-only native worker for an isolated development room."""

import asyncio
import time

from adapters.native import NativeSession
from adapters.reason import Request, durable
from adapters.voice import URL, Voice
from core.session import Denied
from domains.spreeair import service


class OpalRoom(Voice):
    """The offline application injects only synthetic settings and a loopback port."""

    def __init__(self, interaction, settings, *, fixture=None):
        super().__init__(
            interaction.app.studio, interaction.call.thread, scripted=False
        )
        self.x = interaction
        self.settings = settings
        self.fixture = fixture
        self.native = NativeSession(interaction.expires, self.current, self.receive)
        self.pending = set()

    def current(self):
        try:
            self.x.check()
        except Denied:
            return False
        return not self.closed and not self.x.idle.paused and self.x.voice is self

    def receive(self, kind, value):
        if kind == "audio_state":
            self.x.idle.activity("agent", value == "speaking")
            if value == "speaking":
                self.x.playout.begin()
            return
        if kind == "caller":
            # Revoke superseded work before the provider issues a new tool call.
            for target in service.intent(value):
                if target in {"Hamburg", "Berlin", "bags"}:
                    self.x.goals.ask("bags" if target == "bags" else "route", target)
        self.x.event(kind, value)

    async def lookup(self, topic):
        if not self.current() or topic not in ("Hamburg", "Berlin", "bags"):
            raise Denied()
        key = "bags" if topic == "bags" else "route"
        goals = self.x.goals
        prior = goals.read().get("goals", {}).get(key)
        if prior and prior["target"] != topic:
            return "Superseded. Do not speak this result."
        if prior and prior["status"] != "open":
            return "Already answered. Do not repeat."
        rev = prior["revision"] if prior else goals.ask(key, topic)
        token = key, rev
        if token in self.pending:
            return "Already in progress. Do not repeat."
        self.pending.add(token)
        self.x.idle.activity(token, True)
        start = time.monotonic()
        self.x.event("lookup", topic)
        try:
            async with asyncio.timeout(6):
                result = await durable(
                    self.x.call.thread, Request(goal=key, target=topic, revision=rev)
                )
            if not self.current() or not goals.admit(
                key, rev, "open", time.monotonic(), start + 6
            ):
                return "Superseded. Do not speak this result."
            self.x.event(
                "result",
                dict(
                    target=topic,
                    choice=result.choice,
                    conflicts=result.conflicts,
                    evidence=result.evidence,
                    ms=round(1000 * (time.monotonic() - start)),
                ),
            )
            if not goals.admit(key, rev, "ready", time.monotonic(), start + 6):
                raise Denied()
            return service.answer(topic, self.x.lang)
        finally:
            self.pending.discard(token)
            self.x.idle.activity(token, False)

    async def start(self):
        await self.room.connect(URL, self.studio.token(self.name, "assistant"))
        self.room.on("track_subscribed", self.track)
        self.room.on("participant_connected", self.link)
        await self.settings.start(
            self.native,
            self.room,
            self.identity,
            self.lookup,
            self.x.lang,
            fixture=self.fixture,
        )
        self.session = self.native.session

    def link(self, p):
        if self.native.session and self.native.session.room_io:
            super().link(p)

    async def speak(self, text, lang):
        raise Denied()

    async def close(self):
        if not self.closed:
            self.x.idle.activity("agent", False)
            self.x.playout.clear()
            try:
                await self.native.close()
            finally:
                self.session = None
                await super().close()
