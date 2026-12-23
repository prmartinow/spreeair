"""Loopback rehearsal, one LiveKit session. Only scripted assistant text becomes audio."""

import asyncio
import datetime
import secrets
from pathlib import Path

from livekit import api, rtc
from livekit.agents import Agent, AgentSession
from livekit.agents.voice.room_io import AudioInputOptions, RoomOptions

CACHE = Path(__file__).resolve().parents[2] / ".cache"
URL = "ws://127.0.0.1:7880"


class Studio:
    def __init__(self):
        self.key = secrets.token_hex(10)
        self.secret = secrets.token_hex(32)

    async def start(self):
        self.server = await asyncio.create_subprocess_exec(
            str(CACHE / "bin/livekit-server"),
            "--config-body",
            "port: 7880\nbind_addresses: [127.0.0.1]\nrtc:\n  node_ip: 192.0.2.1\n  use_external_ip: false\n  tcp_port: 7881\n  udp_port: 7882\n  enable_loopback_candidate: true\n",
            env={"LIVEKIT_KEYS": self.key + ": " + self.secret},
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        for _ in range(50):
            try:
                _, w = await asyncio.open_connection("127.0.0.1", 7880)
                w.close()
                await w.wait_closed()
                if self.server.returncode is None:
                    return
            except OSError:
                await asyncio.sleep(0.05)
        raise RuntimeError("local room service unavailable")

    async def stop(self):
        if self.server.returncode is None:
            self.server.terminate()
        await self.server.wait()

    def token(self, name, identity):
        grant = api.VideoGrants(
            room_join=True,
            room=name,
            can_publish=True,
            can_subscribe=True,
            can_publish_data=False,
            can_publish_sources=["microphone"],
        )
        return (
            api.AccessToken(self.key, self.secret)
            .with_identity(identity)
            .with_ttl(datetime.timedelta(seconds=15))
            .with_grants(grant)
            .to_jwt()
        )


async def audio(text, lang):
    # Fixed local formant synthesizer. No statistical model, network or caller input.
    base = CACHE / "speech/usr"
    libs = base / "lib/x86_64-linux-gnu"
    proc = await asyncio.create_subprocess_exec(
        str(base / "bin/espeak"),
        "--path=" + str(libs),
        "-v",
        lang,
        "--stdout",
        text,
        stdout=asyncio.subprocess.PIPE,
        env={"LD_LIBRARY_PATH": f"{libs}:{libs}/pulseaudio"},
    )
    data, _ = await proc.communicate()
    if proc.returncode or data[:4] != b"RIFF":
        raise RuntimeError("audio fixture failed")
    for off in range(44, len(data), 882):
        b = data[off : off + 882]
        yield rtc.AudioFrame(b, 22050, 1, len(b) // 2)


class Voice:
    def __init__(self, studio, name, *, scripted=True):
        self.studio = studio
        self.name = name
        self.identity = secrets.token_hex(16)
        self.room = rtc.Room()
        self.session = AgentSession(turn_detection="manual") if scripted else None
        self.closed = False
        self.frames = 0
        self.activity = None

    async def start(self):
        await self.room.connect(URL, self.studio.token(self.name, "assistant"))
        await self.session.start(
            agent=Agent(instructions="Offline playback only."),
            room=self.room,
            record=False,
            room_options=RoomOptions(
                participant_identity=self.identity,
                close_on_disconnect=False,
                audio_input=AudioInputOptions(pre_connect_audio=False),
                text_input=False,
                text_output=False,
            ),
        )
        self.room.on("participant_connected", self.link)
        self.room.on("track_subscribed", self.track)

    def link(self, p):
        if (
            not self.closed
            and p.identity == self.identity
            and self.room.remote_participants.get(self.identity) is p
        ):
            self.session.room_io.set_participant(self.identity)

    def track(self, track, pub, p):
        if p.identity == self.identity and track.kind == rtc.TrackKind.KIND_AUDIO:
            self.listener = asyncio.create_task(self.count(track))

    async def count(self, track):
        stream = rtc.AudioStream(track)
        try:
            async for event in stream:
                self.frames += 1
                if self.activity and max(map(abs, event.frame.data)) > 800:
                    self.activity()
        finally:
            await stream.aclose()

    def ticket(self):
        if self.closed:
            raise ValueError()
        return {"url": URL, "ticket": self.studio.token(self.name, self.identity)}

    async def speak(self, text, lang):
        if not self.closed:
            await self.session.say(
                text,
                audio=audio(text, lang),
                allow_interruptions=True,
                add_to_chat_ctx=False,
            )

    async def close(self):
        if self.closed:
            return
        self.closed = True
        if hasattr(self, "listener"):
            self.listener.cancel()
            await asyncio.gather(self.listener, return_exceptions=True)
        if self.session:
            await self.session.aclose()
        await self.room.disconnect()
        async with api.LiveKitAPI(URL, self.studio.key, self.studio.secret) as client:
            try:
                await client.room.delete_room(api.DeleteRoomRequest(room=self.name))
            except api.TwirpError as exc:
                if exc.code != "not_found":
                    raise
