"""Network namespace only. Test the SpeedAir caller with an independent tone peer."""

import asyncio
import json
import os
import secrets
import ssl
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

import aiohttp
from aiohttp import web
from livekit import api, rtc

from adapters.voice import CACHE, URL, Studio
from private_caller import ADMIT, MIC, Caller, pipe
from tests.native_media import pcm, tone

IP = "192.0.2.1"
DNS = "edge.invalid"


def certificates(root):
    def issue(name, san):
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=" + name,
                "-addext",
                "subjectAltName=" + san,
                "-keyout",
                f"{name}.key",
                "-out",
                f"{name}.pem",
            ],
            cwd=root,
            check=True,
            stderr=subprocess.DEVNULL,
        )

    issue("client", "DNS:client.invalid")
    issue("server", "IP:" + IP + ",DNS:" + DNS)
    for name in ("ca", "edge-ca"):
        (root / (name + ".pem")).symlink_to(root / "server.pem")

    def tls(client):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(root / "server.pem", root / "server.key")
        if client:
            ctx.load_verify_locations(root / "client.pem")
            ctx.verify_mode = ssl.CERT_REQUIRED
        return ctx

    return tls(True), tls(False)


async def packaged(root, expiry):
    # The shell fixture creates private, disposable /run and user namespaces.
    assert Path("/proc/self/uid_map").read_text().split()[:3] == ["0", "1001", "1"]
    assert Path("/proc/1/ns/net").stat().st_ino == os.stat("/proc/self/ns/net").st_ino
    public = Path("/run/speedair/livekit-admission")
    public.mkdir(parents=True)
    (public / "attempt").mkdir(mode=0o700)
    os.chown(public / "attempt", 999, 986)
    (public / "profile.json").write_text(
        json.dumps(
            {
                "address": IP,
                "sni": DNS,
                "worker": "voice",
                "until_ms": expiry * 1000,
                "netns_inode": os.stat("/proc/self/ns/net").st_ino,
            }
        )
    )
    cred = Path("/run/fixture")
    cred.mkdir()
    for name in ("client.key", "ca.pem", "client.pem", "edge-ca.pem"):
        dst = cred / name
        dst.write_bytes((root / name).read_bytes())
        dst.chmod(0o400)
        os.chown(dst, 999, 986)
    for expected in [0, 1]:
        proc = await asyncio.create_subprocess_exec(
            "setpriv",
            "--reuid=999",
            "--regid=986",
            "--clear-groups",
            "--no-new-privs",
            "/run/test-client/bin/python3.12",
            "-IB",
            "/run/test-client/private_caller.py",
            cwd="/run",
            env={"CREDENTIALS_DIRECTORY": str(cred), "PATH": "/usr/bin:/bin"},
            stdout=asyncio.subprocess.PIPE,
        )
        try:
            stdout, _ = await proc.communicate()
            events = [json.loads(line) for line in stdout.splitlines()]
            print([e["event"] for e in events], flush=True)
            assert proc.returncode == expected
            if expected == 0:
                assert [e["event"] for e in events] == [
                    "start",
                    "join",
                    "wss_open",
                    "bound",
                    "media",
                    "wss_stop",
                    "caller_stopped",
                ]
                assert events[4]["selected_tcp_pairs"] > 0 and events[5]["remote"]
            else:
                assert len(events) == 1 and events[0]["reason"] == "FileExistsError"
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()


async def exercise(root):
    assert set(os.listdir("/sys/class/net")) == {"lo", "test0"} or {
        i.split(":")[0].strip()
        for i in Path("/proc/net/dev").read_text().splitlines()[2:]
    } == {"lo", "test0"}
    admission_tls, edge_tls = certificates(root)
    server = Studio()
    server.server = await asyncio.create_subprocess_exec(
        str(CACHE / "bin/livekit-server"),
        "--config-body",
        "port: 7880\nbind_addresses: [127.0.0.1]\nrtc:\n  node_ip: 192.0.2.1\n  use_external_ip: false\n  tcp_port: 30781\n  force_tcp: true\n",
        env={"LIVEKIT_KEYS": server.key + ": " + server.secret},
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    sid = uuid.uuid4().hex
    room = "trial-" + sid
    identity = "a-" + sid
    ticket = secrets.token_urlsafe(32)
    calls = []
    expiry = int(time.time()) + 23
    peer = rtc.Room()
    tracks = asyncio.Queue()
    peer.on("track_subscribed", lambda t, *_: tracks.put_nowait(t))
    done = asyncio.Event()

    async def admit(req):
        raw = await req.read()
        data = json.loads(raw)
        assert (
            uuid.UUID(data["request_id"]).version == 4
            and json.dumps(data, separators=(",", ":")).encode() == raw
        )
        calls.append(data["action"])
        if calls == ["start"]:
            assert set(data) == {"action", "request_id"}
            return web.json_response({"session_id": sid, "expires": expiry}, status=201)
        assert (
            calls == ["start", "join"]
            and data["session_id"] == sid
            and data["slot"] == "a"
        )
        return web.json_response(
            {
                "room": room,
                "identity": identity,
                "ticket": ticket,
                "expires": int(time.time()) + 10,
            }
        )

    def held_token(who):
        return (
            api.AccessToken(server.key, server.secret)
            .with_identity(who)
            .with_grants(
                api.VideoGrants(
                    room_join=True,
                    room=room,
                    can_publish=False,
                    can_subscribe=False,
                    can_publish_data=False,
                    can_update_own_metadata=False,
                )
            )
            .to_jwt()
        )

    async def grant():
        async with api.LiveKitAPI(URL, server.key, server.secret, failover=False) as lk:
            while True:
                people = (
                    await lk.room.list_participants(
                        api.ListParticipantsRequest(room=room)
                    )
                ).participants
                if len(people) == 2:
                    break
                await asyncio.sleep(0.04)
            assert {p.identity for p in people} == {identity, "voice"}
            for p in people:
                assert (
                    not p.permission.can_publish
                    and not p.permission.can_subscribe
                    and not p.tracks
                )
            await asyncio.sleep(0.45)
            for who in ("voice", identity):
                await lk.room.update_participant(
                    api.UpdateParticipantRequest(
                        room=room,
                        identity=who,
                        permission=api.ParticipantPermission(
                            can_publish=True,
                            can_subscribe=True,
                            can_publish_sources=[MIC],
                        ),
                    )
                )
                result = await lk.room.get_participant(
                    api.RoomParticipantIdentity(room=room, identity=who)
                )
                assert result.sid == next(p.sid for p in people if p.identity == who)
                assert result.permission.can_publish and list(
                    result.permission.can_publish_sources
                ) == [MIC]
                if who == "voice":
                    await asyncio.sleep(0.25)
                    assert tracks.empty()
            print("PASS closed join then staggered grants with stable SIDs", flush=True)

    async def edge(req):
        calls.append("upgrade")
        assert (
            req.headers["Authorization"] == "Bearer " + ticket
            and req.host == DNS + ":18496"
        )
        assert list(req.query) == ["join_request"]
        async with (
            aiohttp.ClientSession() as http,
            http.ws_connect(
                URL + "/rtc/v1",
                params=req.query,
                headers={"Authorization": "Bearer " + held_token(identity)},
            ) as back,
        ):
            front = web.WebSocketResponse()
            await front.prepare(req)
            tasks = [
                asyncio.create_task(pipe(x, y))
                for x, y in ((front, back), (back, front))
            ]
            try:
                await done.wait()
                await asyncio.sleep(0.8)
                await front.close()
            finally:
                for t in tasks:
                    t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            return front

    async def echo():
        track = await tracks.get()
        stream = rtc.AudioStream(track, sample_rate=24000, num_channels=1)
        source = rtc.AudioSource(24000, 1, queue_size_ms=80)
        try:
            async for event in stream:
                if tone(event.frame.data.tobytes(), 400) > 800:
                    break
            else:
                raise AssertionError("no input")
            await peer.local_participant.publish_track(
                rtc.LocalAudioTrack.create_audio_track("reply", source),
                rtc.TrackPublishOptions(source=MIC),
            )
            for _ in range(50):
                await source.capture_frame(rtc.AudioFrame(pcm(800), 24000, 1, 480))
            done.set()
        finally:
            await source.aclose()
            await stream.aclose()

    runners = []
    try:
        for port, tls, method, path, fn in [
            (18492, admission_tls, "POST", ADMIT, admit),
            (18496, edge_tls, "GET", "/rtc/v1", edge),
        ]:
            app = web.Application()
            app.router.add_route(method, path, fn)
            runner = web.AppRunner(app, access_log=None, shutdown_timeout=1)
            runners.append(runner)
            await runner.setup()
            await web.TCPSite(runner, IP, port, ssl_context=tls).start()
        await asyncio.sleep(0.45)
        assert server.server.returncode is None
        await peer.connect(URL, held_token("voice"))
        caller = Caller(IP, DNS, "voice", expiry, root)
        async with asyncio.timeout(19), asyncio.TaskGroup() as group:
            group.create_task(grant())
            group.create_task(echo())
            group.create_task(
                packaged(root, expiry) if os.getenv("TEST_PACKAGE") else caller.run()
            )
        assert calls == ["start", "join", "upgrade"] and done.is_set()
        print("PASS private caller isolated mTLS, WSS, TCP and decoded 400/800 Hz")
    finally:
        done.set()
        await peer.disconnect()
        for runner in runners:
            await runner.cleanup()
        await server.stop()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        asyncio.run(exercise(Path(temp)))
