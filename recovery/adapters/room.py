"""One injected, read-only native worker for an isolated development room."""

from adapters.native import NativeSession
from adapters.public import PublicLookup
from adapters.reason import Request, durable
from adapters.voice import URL, Voice
from core.session import Denied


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
        self.public = PublicLookup(
            self.current,
            goals=interaction.goals,
            reason=self.reason,
            emit=interaction.event,
            activity=interaction.idle.activity,
            language=lambda: self.x.lang,
        )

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
        self.public.receive(kind, value)
        self.x.event(kind, value)

    async def reason(self, key, topic, rev):
        return await durable(
            self.x.call.thread, Request(goal=key, target=topic, revision=rev)
        )

    async def start(self):
        await self.room.connect(URL, self.studio.token(self.name, "assistant"))
        self.room.on("track_subscribed", self.track)
        self.room.on("participant_connected", self.link)
        await self.settings.start(
            self.native,
            self.room,
            self.identity,
            self.public.lookup,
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
