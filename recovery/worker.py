"""One explicitly dispatched, voice job. The image fixes the transport profile."""

import asyncio
import json
import logging
import os
import re
import signal
import stat
import sys
import time
from dataclasses import dataclass
from functools import partial
from hashlib import sha256
from hmac import compare_digest
from pathlib import Path

from livekit import rtc
from livekit.agents import AgentServer, AutoSubscribe, WorkerPermissions, cli
from livekit.protocol import agent

from adapters.native import ASTRA, GPT, OPAL, NativeSession
from adapters.opal import OpalSettings
from adapters.public import PublicLookup
from worker_profile import MODEL, NAME, OPAL_BINDING, TRIAL

ROOT = Path("/run/spreeair-livekit")
PROVIDER = Path("/run/credentials/openai/OPENAI_API_KEY")
SIGNAL = "ws://127.0.0.1:7880"
MOCK = "http://127.0.0.1:8787/v1"
MIC = rtc.TrackSource.SOURCE_MICROPHONE


def require(ok):
    if not ok:
        raise PermissionError("worker authorization closed")


def unique(pairs):
    require(len(dict(pairs)) == len(pairs))
    return dict(pairs)


def record(name):
    raw = (ROOT / name).read_bytes()
    require(len(raw) <= 8192)
    result = json.loads(raw, object_pairs_hook=unique)
    require(type(result) is dict)
    return result


def protected(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(fd)
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == 10001
            and stat.S_IMODE(info.st_mode) == 0o400
        )
        value = f.read(8193).strip()
        require(0 < len(value) <= 8192 and all(32 < b < 127 for b in value))
        return value.decode("ascii")


def valid_id(value):
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", value)


@dataclass(frozen=True)
class Lease:
    generation: str
    attempt_id: str
    room: str
    room_sid: str
    caller: str
    caller_sid: str
    worker_identity: str
    expires_ms: int
    version: int
    mode: str
    livekit_url: str
    mock_url: str
    lang: str = "en"

    def media_seconds(self, until_ms):
        require(type(until_ms) is int and 0 < until_ms <= self.expires_ms)
        remaining = until_ms / 1000 - time.time()
        require(remaining > 0 and (self.mode == "opal-preview" or remaining <= 10))
        return remaining

    def validate(self):
        require(type(self.version) is int and self.version == 1)
        require(self.livekit_url == SIGNAL and self.lang in ("de", "en"))
        if TRIAL:
            require(
                MODEL == OPAL
                and self.mode in ("opal-trial", "opal-preview")
                and self.mock_url == ""
            )
        else:
            require(self.mode == "mock" and self.mock_url == MOCK)
        require(
            all(
                valid_id(x)
                for x in (
                    self.generation,
                    self.attempt_id,
                    self.room,
                    self.room_sid,
                    self.caller,
                    self.caller_sid,
                    self.worker_identity,
                )
            )
        )
        require(self.caller != self.worker_identity and type(self.expires_ms) is int)
        # Preview leases end at the issuer's prepaid/access cutoff.
        require(time.time() * 1000 < self.expires_ms < 2**53)
        if self.mode != "opal-preview":
            require(self.expires_ms - time.time() * 1000 <= 90000)
        return self

    def matches(self, job):
        return (
            job.type == agent.JT_ROOM
            and job.agent_name == NAME
            and valid_id(job.id)
            and valid_id(job.dispatch_id)
            and job.room.name == self.room
            and job.room.sid == self.room_sid
            and not job.enable_recording
            and not job.HasField("participant")
            and json.loads(job.metadata, object_pairs_hook=unique)
            == {"generation": self.generation, "attempt_id": self.attempt_id}
        )

    @property
    def closed(self):
        return Path("/tmp") / ("closed-" + self.attempt_id)

    def state(self):
        self.validate()
        require(not self.closed.exists() and Lease(**record("lease.json")) == self)
        state = record("current.json")
        require(
            state.keys()
            == {
                "generation",
                "attempt_id",
                "phase",
                "worker_id",
                "dispatch_id",
                "job_id",
                "worker_sid",
                "until_ms",
            }
        )
        require(
            (state["generation"], state["attempt_id"])
            == (self.generation, self.attempt_id)
        )
        require(
            type(state["until_ms"]) is int
            and time.time() * 1000 < state["until_ms"] <= self.expires_ms
        )
        phase = state["phase"]
        require(phase in ("armed", "pending", "assigned", "media"))
        for field in ("worker_id", "dispatch_id", "job_id", "worker_sid"):
            needed = phase in ("assigned", "media") and (
                field != "worker_sid" or phase == "media"
            )
            require(valid_id(state[field]) if needed else state[field] == "")
        return state


def opal_binding():
    values = {k: v for k, v in os.environ.items() if k.startswith("DEEPSLATE_")}
    if TRIAL:
        require(
            values.keys()
            == {
                "DEEPSLATE_API_KEY",
                "DEEPSLATE_VENDOR_ID",
                "DEEPSLATE_ORGANIZATION_ID",
                "DEEPSLATE_HOSTED_VOICE_ID",
            }
        )
        settings = OpalSettings.from_binding(values)
        require(settings.key != "offline" and all(valid_id(x) for x in settings.hosted))
        require(
            all(
                v == v.strip() and v.isascii() and v.isprintable()
                for v in values.values()
            )
        )
    else:
        require(values == OPAL_BINDING)
    return values


def check_environment(digest=None):
    if TRIAL:
        # SDK transport exceptions may include the URL carrying protected IDs.
        logging.disable(logging.CRITICAL)
    opal_binding()
    for name in os.environ:
        if name.startswith(("LIVEKIT_", "OPENAI_", "AZURE_OPENAI_", "LK_OPENAI_")):
            require(digest is not None and name in ("LIVEKIT_TOKEN", "LIVEKIT_URL"))
        require(name.lower() not in ("http_proxy", "https_proxy", "all_proxy"))
    if digest:
        require(
            compare_digest(
                sha256(os.environ["LIVEKIT_TOKEN"].encode()).digest(), digest
            )
        )
        require(os.environ["LIVEKIT_URL"] == SIGNAL)


def setup(proc, *, lease, digest, deadline):
    check_environment(digest)
    proc.userdata.update(lease=lease, deadline=deadline)


def microphone_only(p):
    return (
        p.can_publish
        and p.can_subscribe
        and list(p.can_publish_sources) == [MIC]
        and not p.can_publish_data
        and not p.can_update_metadata
        and not p.can_manage_agent_session
    )


class Evidence:
    """Strict synthetic acknowledgement. Never infer effective settings from a start echo."""

    def __init__(self, stop):
        self.stop = stop
        self.session = None
        self.delegation = None
        self.response = None
        self.complete = False

    def __call__(self, event):
        try:
            self.check(event)
        except (KeyError, TypeError, ValueError, PermissionError, AttributeError):
            self.stop()

    def check(self, e):
        kind = e["type"]
        require(kind not in ("error", "session.closed", "session.updated"))
        if kind == "session.started":
            require(self.session is None and valid_id(e["session"]["id"]))
            self.session = e["session"]["id"]
        elif kind == "session.delegation.created":
            d = e["delegation"]
            require(
                self.session
                and not self.delegation
                and d["target"] == "responses"
                and valid_id(d["id"])
            )
            self.delegation = d["id"]
        elif kind == "response.event":
            require(self.delegation and e["delegation_id"] == self.delegation)
            event = e["event"]
            response = event["response"]
            require(
                response["model"] == ASTRA and response["reasoning"]["effort"] == "high"
            )
            if event["type"] == "response.created":
                require(not self.response and valid_id(response["id"]))
                self.response = response["id"]
            else:
                require(
                    event["type"] == "response.completed"
                    and not self.complete
                    and self.response
                    and response["id"] == self.response
                    and response["status"] == "completed"
                )
                # Only the offline controller supplies this additional observed tuple.
                require(
                    e["fixture_effective"]
                    == {
                        "session_id": self.session,
                        "model": GPT,
                        "voice": "marin",
                        "delegation": "responses",
                    }
                )
                self.complete = True
        elif kind == "session.output_audio.delta":
            require(self.complete)


async def run_job(ctx):
    lease = ctx.proc.userdata["lease"]
    deadline = ctx.proc.userdata["deadline"]
    stop = asyncio.Event()
    room = ctx.room
    session = None
    public = None
    media_until = None

    def halt(*_):
        stop.set()

    def bound(state):
        return (
            state["worker_id"] == ctx.worker_id
            and state["job_id"] == ctx.job.id
            and state["dispatch_id"] == ctx.job.dispatch_id
        )

    def current():
        if stop.is_set() or time.monotonic() >= deadline:
            return False
        state = lease.state()
        caller = room.remote_participants.get(lease.caller)
        worker = room.local_participant
        return (
            state["phase"] == "media"
            and bound(state)
            and (media_until is None or state["until_ms"] == media_until)
            and worker.identity == lease.worker_identity
            and worker.sid == state["worker_sid"]
            and caller is not None
            and caller.sid == lease.caller_sid
            and caller.kind == rtc.ParticipantKind.PARTICIPANT_KIND_STANDARD
            and len(room.remote_participants) == 1
            and microphone_only(worker.permissions)
            and microphone_only(caller.permissions)
        )

    async def close(*_):
        halt()
        if public and lease.mode == "opal-preview":
            public.release()
        lease.closed.touch()
        try:
            if session:
                await session.close()
        finally:
            if room.isconnected():
                await room.disconnect()

    ctx.add_shutdown_callback(close)
    try:
        async with asyncio.timeout(max(0, deadline - time.monotonic())) as budget:
            require(lease.matches(ctx.job) and ctx._info.url == lease.livekit_url)
            while (state := lease.state())["phase"] == "pending":
                await asyncio.sleep(0.025)
            require(state["phase"] == "assigned" and bound(state))
            room.on("disconnected", halt)
            room.on("reconnecting", halt)
            room.on("participant_disconnected", halt)
            await ctx.connect(auto_subscribe=AutoSubscribe.SUBSCRIBE_NONE)
            require(room.name == lease.room and await room.sid == lease.room_sid)
            require(room.local_participant.identity == lease.worker_identity)
            require(set(room.remote_participants) == {lease.caller})
            caller = await ctx.wait_for_participant(identity=lease.caller)
            require(caller.sid == lease.caller_sid)
            while not stop.is_set():
                state = lease.state()
                require(bound(state))
                if state["phase"] == "media":
                    require(state["worker_sid"] == room.local_participant.sid)
                    if current():
                        if TRIAL:
                            media_until = state["until_ms"]
                            remaining = lease.media_seconds(media_until)
                            deadline = min(deadline, time.monotonic() + remaining)
                            budget.reschedule(
                                asyncio.get_running_loop().time()
                                + max(0, deadline - time.monotonic())
                            )
                        break
                else:
                    require(state["phase"] == "assigned")
                await asyncio.sleep(0.025)
            require(current())
            room.on("participant_connected", halt)
            room.on(
                "participant_permissions_changed",
                lambda p, grant: None if microphone_only(grant) else halt(),
            )

            def subscribe(publication, participant):
                if (
                    participant.sid != lease.caller_sid
                    or publication.source != MIC
                    or not current()
                ):
                    halt()
                    return
                publication.set_subscribed(True)

            room.on("track_published", subscribe)
            for publication in caller.track_publications.values():
                subscribe(publication, caller)
            require(current())
            if MODEL == OPAL:
                binding = opal_binding()
                key = binding["DEEPSLATE_API_KEY"]
                options = {
                    "opal": (
                        binding["DEEPSLATE_VENDOR_ID"],
                        binding["DEEPSLATE_ORGANIZATION_ID"],
                        binding["DEEPSLATE_HOSTED_VOICE_ID"],
                    )
                }
            else:
                require(MODEL == GPT)
                key = protected(PROVIDER)
                options = {"observe": Evidence(halt)}
            require(TRIAL or key == "offline")
            if lease.mode == "opal-preview":
                from adapters.desk import VoiceDesk

                if os.getenv("SPREEAIR_VOICE_REBOOK") == "1":
                    from adapters.spoken import SpokenDesk

                    require(os.getenv("SPREEAIR_COMPETITION") == "read")
                    public = SpokenDesk(
                        current,
                        language=lambda: lease.lang,
                        sids=[lease.caller_sid, state["worker_sid"]],
                    )
                    options["spoken"] = True
                else:
                    public = VoiceDesk(current, language=lambda: lease.lang)
                options["booking"] = public.options
            else:
                public = PublicLookup(current, language=lambda: lease.lang)
            session = NativeSession(deadline, current, public.receive)

            await session.start(
                room,
                lease.caller,
                MODEL,
                key,
                public.lookup,
                lease.lang,
                fixture=None if TRIAL else 8787,
                session_host=False,
                **options,
            )
            if options.get("spoken"):
                public.session = session.session
            session.session.on("error", halt)
            session.session.on("close", halt)
            require(current())
            while current() and not session.closed:
                await asyncio.sleep(0.025)
    except (TimeoutError, PermissionError, OSError, ValueError, TypeError):
        pass
    finally:
        try:
            async with asyncio.timeout(3):
                await close()
        finally:
            ctx.shutdown(reason="end of isolated job")


class SingleServer(AgentServer):
    async def drain(self, *args, **kwargs):
        self.lease.closed.touch()
        return await super().drain(*args, **kwargs)


def make_server(lease, token):
    check_environment()
    require(lease.state()["phase"] == "armed")
    deadline = time.monotonic() + lease.expires_ms / 1000 - time.time()
    server = SingleServer(
        ws_url=lease.livekit_url,
        token=token,
        host="127.0.0.1",
        port=8081,
        num_idle_processes=0,
        max_retry=0,
        drain_timeout=2,
        shutdown_process_timeout=5,
        session_end_timeout=5,
        permissions=WorkerPermissions(
            can_publish=False,
            can_subscribe=False,
            can_publish_data=False,
            can_update_metadata=False,
        ),
        setup_fnc=partial(
            setup,
            lease=lease,
            digest=sha256(token.encode()).digest(),
            deadline=deadline,
        ),
    )
    server.lease = lease
    claimed = False

    async def authorize_job(request):
        nonlocal claimed
        try:
            eligible = (
                not claimed
                and server.id != "unregistered"
                and not server.draining
                and time.monotonic() < deadline
                and lease.state()["phase"] == "pending"
                and lease.matches(request.job)
            )
        except (PermissionError, ValueError, TypeError, OSError):
            eligible = False
        if not eligible:
            await request.reject()
            return
        claimed = True
        await request.accept(identity=lease.worker_identity)

    async def guard():
        try:
            while time.monotonic() < deadline:
                lease.state()
                await asyncio.sleep(0.05)
        except (PermissionError, ValueError, TypeError, OSError):
            pass
        lease.closed.touch()
        if not server.draining:
            # Let the SDK drain before aclose. Closing first breaks its status channel.
            os.kill(os.getpid(), signal.SIGTERM)

    @server.on("worker_started")
    def started():
        server.guard = asyncio.create_task(guard())

    server.rtc_session(run_job, agent_name=NAME, on_request=authorize_job)
    return server


def main():
    require(sys.argv[1:] == ["start"] and os.getuid() == os.getgid() == 10001)
    lease = Lease(**record("lease.json")).validate()
    token = protected(ROOT / "worker.token")
    require(len(token.split(".")) == 3)
    # This marker supplements controller admission only within this container.
    Path("/tmp", "started-" + lease.attempt_id).touch(exist_ok=False)
    cli.run_app(make_server(lease, token))


if __name__ == "__main__":
    from worker import main as launch

    try:
        launch()
    except (OSError, PermissionError, ValueError, TypeError, KeyError):
        sys.exit("worker launch denied")
