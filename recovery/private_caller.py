"""One private synthetic caller. Only the trusted launcher supplies a network profile."""

import asyncio
import hashlib
import ipaddress
import json
import logging
import math
import os
import re
import secrets
import ssl
import time
import uuid
from array import array
from pathlib import Path

import aiohttp
from aiohttp import web
from livekit import rtc

ROOT = Path("/run/speedair/livekit-admission")
ADMIT = "/livekit/v1/speedair/spreeair/admission"
MIC = rtc.TrackSource.SOURCE_MICROPHONE


def require(condition):
    if not condition:
        raise PermissionError("private rehearsal denied")


def unique(items):
    require(len(items) == len(dict(items)))
    return dict(items)


def check_expiry(value, upper, ttl):
    now = time.time()
    require(type(value) in (float, int) and now < value <= min(upper, now + ttl))


def audit(event, **fields):
    print(
        json.dumps(dict(event=event, at_ms=time.time_ns() // 1000000, **fields)),
        flush=True,
    )


def body(action, sid=None):
    data = {"action": action, "request_id": str(uuid.uuid4())}
    if action == "start":
        require(sid is None)
    else:
        require(action in ("join", "end") and re.fullmatch("[0-9a-f]{32}", sid or ""))
        data["session_id"] = sid
        if action == "join":
            data["slot"] = "a"
    return json.dumps(data, separators=(",", ":")).encode("ascii")


def selected(stats, address):
    count = 0
    for items in (stats.publisher_stats, stats.subscriber_stats):
        selected_ids = {
            i.transport.transport.selected_candidate_pair_id
            for i in items
            if i.HasField("transport")
            and i.transport.transport.selected_candidate_pair_id
        }
        remote = {
            i.remote_candidate.rtc.id: i.remote_candidate.candidate
            for i in items
            if i.HasField("remote_candidate")
        }
        pairs = {
            i.candidate_pair.rtc.id: i.candidate_pair.candidate_pair
            for i in items
            if i.HasField("candidate_pair")
        }
        for key in selected_ids:
            dest = remote[pairs[key].remote_candidate_id]
            require(
                dest.protocol.lower() == "tcp"
                and dest.address == address
                and dest.port == 30781
            )
            count += 1
    require(count)
    return count


def microphone(p):
    return (
        p.can_subscribe
        and p.can_publish
        and list(p.can_publish_sources) == [MIC]
        and not p.can_publish_data
        and not p.can_update_metadata
        and not p.can_manage_agent_session
    )


def ready(p):
    # Both sides join with no media rights. Reject anything other than that
    # closed state or the exact final microphone grant.
    require(
        not (
            p.hidden
            or p.can_subscribe_metrics
            or p.can_publish_data
            or p.can_update_metadata
            or p.can_manage_agent_session
        )
    )
    if not p.can_publish and not p.can_subscribe and not p.can_publish_sources:
        return False
    require(microphone(p))
    return True


async def wait_for_grants(room, worker, changed):
    me = room.local_participant
    caller_sid = me.sid
    worker_sid = None
    while True:
        require(
            not changed.is_set()
            and me.sid == caller_sid
            and set(room.remote_participants) <= {worker}
        )
        allowed = ready(me.permissions)
        peer = room.remote_participants.get(worker)
        if peer is not None:
            worker_sid = worker_sid or peer.sid
            require(worker_sid and peer.sid == worker_sid)
            if ready(peer.permissions) and allowed:
                return peer
        elif worker_sid:
            raise PermissionError()
        await asyncio.sleep(0.035)


def digest(sid):
    return hashlib.sha256(sid.encode("ascii")).hexdigest()[:16]


async def pipe(src, dst):
    async for msg in src:
        require(msg.type == aiohttp.WSMsgType.BINARY)
        await dst.send_bytes(msg.data)


class Caller:
    def __init__(self, address, sni, worker, until, root=ROOT):
        require(ipaddress.IPv4Address(address).is_private)
        require(re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,250}", sni))
        require(re.fullmatch(r"[A-Za-z0-9_-]{1,128}", worker))
        check_expiry(until, math.inf, 90)
        self.until = until
        self.address = address
        self.worker = worker
        self.sni = sni
        self.root = root
        self.sent = set()
        self.closed = asyncio.Event()
        self.detached = asyncio.Event()
        self.remote_closed = False
        self.local = secrets.token_urlsafe(32)
        self.claimed = False

    async def once(self, req, handler):
        # Runs inside aiohttp's retry loop, even on an ambiguous upgrade.
        route = (req.method, req.url.port, req.url.path)
        require(
            req.url.host == self.address
            and route not in self.sent
            and time.time() < self.until
        )
        if req.method == "GET":
            require(
                route == ("GET", 18496, "/rtc/v1") and time.time() < self.ticket_expiry
            )
        else:
            require(route == ("POST", 18492, ADMIT) and not req.url.query_string)
            route += (self.action,)
            require(route not in self.sent)
        self.sent.add(route)
        return await handler(req)

    async def post(self, action, sid=None):
        self.action = action
        async with (
            asyncio.timeout(5),
            self.http.post(
                f"https://{self.address}:18492{ADMIT}",
                data=body(action, sid),
                headers={"Content-Type": "application/json"},
                allow_redirects=False,
                ssl=self.admission,
            ) as response,
        ):
            require(response.status == {"start": 201, "join": 200, "end": 204}[action])
            audit(action, status=response.status)
            if action == "end":
                return
            require(response.content_type == "application/json")
            data = bytearray()
            async for chunk in response.content.iter_chunked(8192):
                require(len(data) + len(chunk) <= 8192)
                data.extend(chunk)
            obj = json.loads(data, object_pairs_hook=unique)
            require(type(obj) is dict)
            return obj

    async def bridge(self, req):
        # The RTC SDK gets only a random local capability. The remote ticket
        # never enters its URL, logs, reconnect loop or validation requests.
        if (
            self.claimed
            or req.headers.get("Authorization") != "Bearer " + self.local
            or list(req.query) != ["join_request"]
        ):
            raise web.HTTPForbidden()
        self.claimed = True
        async with self.http.ws_connect(
            f"wss://{self.address}:18496/rtc/v1",
            params={"join_request": req.query["join_request"]},
            ssl=self.edge,
            server_hostname=self.sni,
            headers={
                "Authorization": "Bearer " + self.ticket,
                "Host": self.sni + ":18496",
            },
            max_msg_size=262144,
        ) as back:
            audit("wss_open")
            front = web.WebSocketResponse(max_msg_size=262144)
            await front.prepare(req)
            tasks = [
                asyncio.create_task(pipe(x, y))
                for x, y in ((front, back), (back, front))
            ]
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            finally:
                self.remote_closed = back.closed
                audit("wss_stop", remote=back.closed)
                self.closed.set()
                for t in tasks:
                    t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                # Stop the SDK before closing its local socket so that a server
                # cutoff does not trigger a resume. A second upgrade is always denied.
                try:
                    await asyncio.wait_for(self.detached.wait(), 1)
                finally:
                    await front.close()
            return front

    async def media(self, join, url):
        room = rtc.Room()
        tracks = asyncio.Queue()
        changed = asyncio.Event()
        room.on("track_subscribed", lambda *args: tracks.put_nowait(args))
        room.on("participant_disconnected", lambda *_: changed.set())
        room.on("reconnecting", lambda *_: changed.set())
        room.on("reconnected", lambda *_: changed.set())
        room.on("disconnected", lambda *_: changed.set())
        source = stream = sender = None
        try:
            async with asyncio.timeout(30):
                await room.connect(
                    url, self.local, options=rtc.RoomOptions(auto_subscribe=False)
                )
                me = room.local_participant
                require(
                    room.name == join["room"]
                    and me.identity == join["identity"]
                    and me.sid
                )
                peer = await wait_for_grants(room, self.worker, changed)
                audit(
                    "bound",
                    room=digest(await room.sid),
                    caller=digest(me.sid),
                    worker=digest(peer.sid),
                )

                def subscribe(pub, person):
                    if person.sid == peer.sid and pub.source == MIC:
                        pub.set_subscribed(True)
                    else:
                        changed.set()

                room.on("track_published", subscribe)
                for pub in peer.track_publications.values():
                    subscribe(pub, peer)
                source = rtc.AudioSource(24000, 1, queue_size_ms=80)
                track = rtc.LocalAudioTrack.create_audio_track("synthetic", source)
                await me.publish_track(track, rtc.TrackPublishOptions(source=MIC))

                async def send():
                    buf = array(
                        "h",
                        (int(10000 * math.sin(math.tau * i / 60)) for i in range(480)),
                    ).tobytes()
                    while (
                        not self.closed.is_set()
                        and not changed.is_set()
                        and time.time() < self.until
                    ):
                        require(
                            room.remote_participants.get(self.worker) is peer
                            and len(room.remote_participants) == 1
                            and ready(me.permissions)
                            and ready(peer.permissions)
                        )
                        await source.capture_frame(rtc.AudioFrame(buf, 24000, 1, 480))

                sender = asyncio.create_task(send())
                audio, pub, who = await tracks.get()
                require(
                    who.sid == peer.sid and pub.source == MIC and not changed.is_set()
                )
                stream = rtc.AudioStream(audio, sample_rate=24000, num_channels=1)
                count = 0
                async for f in stream:
                    samples = memoryview(f.frame.data.tobytes()).cast("h")
                    power = abs(
                        sum(
                            x
                            * complex(
                                math.cos(i * math.tau / 30), math.sin(i * math.tau / 30)
                            )
                            for i, x in enumerate(samples)
                        )
                    ) / len(samples)
                    if power > 800:
                        count += len(samples)
                    if count >= 2400:
                        break
                require(count >= 2400 and not sender.done() and not changed.is_set())
                pairs = selected(await room.get_rtc_stats(), self.address)
                audit(
                    "media",
                    sent_hz=400,
                    received_hz=800,
                    samples=count,
                    selected_tcp_pairs=pairs,
                )
            await self.closed.wait()
            require(self.remote_closed)
            if sender.done() and not sender.cancelled() and sender.exception():
                raise sender.exception()
        finally:
            if sender:
                # A cancelled capture_frame can leave an outstanding FFI callback.
                changed.set()
                _, pending = await asyncio.wait({sender}, timeout=0.15)
                for task in pending:
                    task.cancel()
                await asyncio.gather(sender, return_exceptions=True)
            async with asyncio.timeout(2):
                await room.disconnect()
                self.detached.set()
                if stream:
                    await stream.aclose()
                if source:
                    await source.aclose()

    async def run(self):
        custody = (
            Path(os.environ["CREDENTIALS_DIRECTORY"])
            if self.root == ROOT
            else self.root
        )
        self.admission = ssl.create_default_context(cafile=custody / "ca.pem")
        self.admission.load_cert_chain(custody / "client.pem", custody / "client.key")
        self.edge = ssl.create_default_context(cafile=custody / "edge-ca.pem")
        self.edge.load_cert_chain(custody / "client.pem", custody / "client.key")

        async def reject(*args):
            raise PermissionError()

        trace = aiohttp.TraceConfig()
        trace.on_request_redirect.append(reject)
        relay = web.Application()
        relay.router.add_get("/rtc/v1", self.bridge, allow_head=False)
        runner = web.AppRunner(relay, access_log=None, shutdown_timeout=1)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", 0).start()
            url = "ws://127.0.0.1:" + str(runner.addresses[0][1])
            async with aiohttp.ClientSession(
                trust_env=False,
                middlewares=[self.once],
                trace_configs=[trace],
                auto_decompress=False,
            ) as self.http:
                async with asyncio.timeout(self.until - time.time()) as budget:
                    start = await self.post("start")
                    require(set(start) == {"session_id", "expires"})
                    check_expiry(start["expires"], self.until, 90)
                    self.until = start["expires"]
                    budget.reschedule(
                        min(
                            budget.when(),
                            asyncio.get_running_loop().time()
                            + self.until
                            - time.time(),
                        )
                    )
                    join = await self.post("join", start["session_id"])
                    require(set(join) == {"ticket", "room", "identity", "expires"})
                    check_expiry(join["expires"], self.until, 15)
                    self.ticket_expiry = join["expires"]
                    self.ticket = join["ticket"]
                    require(re.fullmatch("[a-zA-Z0-9_-]{22,256}", self.ticket))
                    require(
                        all(
                            re.fullmatch("[a-zA-Z0-9_-]{1,128}", join[k])
                            for k in ("room", "identity")
                        )
                    )
                    require(join["identity"] != self.worker)
                    await self.media(join, url)
                    require(len(self.sent) == 3)
        finally:
            await runner.cleanup()


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        require((os.getuid(), os.getgid()) == (999, 986))
        profile = ROOT / "profile.json"
        require(
            profile.stat().st_uid == 0
            and not profile.stat().st_mode & 0o022
            and not profile.is_symlink()
        )
        config = json.loads(profile.read_bytes(), object_pairs_hook=unique)
        require(set(config) == {"address", "sni", "worker", "until_ms", "netns_inode"})
        require(config["netns_inode"] == os.stat("/proc/self/ns/net").st_ino)
        caller = Caller(
            config["address"],
            config["sni"],
            config["worker"],
            config["until_ms"] / 1000,
        )
        # One generation per dedicated runtime directory. The host gate and
        # server-side ledger must independently reject replay after restore.
        (ROOT / "attempt" / "consumed").touch(mode=0o600, exist_ok=False)
        asyncio.run(caller.run())
        audit("caller_stopped")
    except Exception as exc:  # noqa: BLE001 - never emit protected SDK messages
        audit("caller_closed", reason=type(exc).__name__)
        raise SystemExit(1) from None
