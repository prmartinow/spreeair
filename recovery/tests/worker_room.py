"""In an isolated image only. Disposable local SFU and local speech peer."""

import asyncio
import base64
import datetime
import json
import os
import secrets
import signal
import socket as net
import ssl
import sys
import time

import aiohttp
from aiohttp import web
from livekit import api, rtc
from livekit.protocol import agent as protocol
from livekit.protocol.agent_dispatch import JRP_NEVER

from adapters.voice import URL, Studio
from tests.native_media import opal_socket, pcm, tone
from worker import ASTRA, GPT, MIC, NAME, PROVIDER, ROOT, TRIAL

OPAL_ENV = {
    "DEEPSLATE_API_KEY": "offline",
    "DEEPSLATE_VENDOR_ID": "fixture-vendor",
    "DEEPSLATE_ORGANIZATION_ID": "fixture-org",
    "DEEPSLATE_HOSTED_VOICE_ID": "fixture-voice",
}


def publish(path, data):
    temp = path.with_suffix(".new")
    temp.write_text(data)
    temp.chmod(0o400)
    temp.replace(path)


async def until(check, timeout=14):
    async with asyncio.timeout(timeout):
        while not (value := await check()):
            await asyncio.sleep(0.04)
        return value


async def launch(binding=None):
    return await asyncio.create_subprocess_exec(
        "python",
        "-m",
        "worker",
        "start",
        start_new_session=True,
        env={**os.environ, **(binding or {})},
    )


async def registration_loss():
    """Delay acknowledgement to observe the real SDK's pre-registration status."""
    tries = []
    observed = asyncio.Event()

    async def registration(request):
        tries.append(1)
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        msg = protocol.WorkerMessage.FromString(await ws.receive_bytes())
        assert msg.register.agent_name == NAME and msg.register.type == protocol.JT_ROOM
        perms = msg.register.allowed_permissions
        assert not any(
            (
                perms.can_publish,
                perms.can_subscribe,
                perms.can_publish_data,
                perms.can_update_metadata,
            )
        )
        async with aiohttp.ClientSession(trust_env=False) as http:
            async with http.get("http://127.0.0.1:8081/") as response:
                assert response.status == 503
            ack = protocol.ServerMessage(
                register={
                    "worker_id": "AW_fixture",
                    "server_info": {"agent_protocol": 2},
                }
            )
            await ws.send_bytes(ack.SerializeToString())

            async def ready():
                async with http.get("http://127.0.0.1:8081/") as response:
                    return response.status == 200

            await until(ready, 2)
            observed.set()
            request.transport.abort()
        return ws

    endpoint = web.Application()
    endpoint.router.add_get("/agent", registration)
    runner = web.AppRunner(endpoint, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 7880).start()
        ids = {"generation": "reg", "attempt_id": secrets.token_hex(6)}
        expiry = int(time.time() * 1000) + 30000
        publish(
            ROOT / "lease.json",
            json.dumps(
                dict(
                    ids,
                    room="r",
                    room_sid="RM1",
                    caller="c",
                    caller_sid="PA1",
                    worker_identity="voice",
                    version=1,
                    mode="mock",
                    livekit_url=URL,
                    mock_url="http://127.0.0.1:8787/v1",
                    expires_ms=expiry,
                )
            ),
        )
        publish(ROOT / "worker.token", "offline.mock.only")
        publish(
            ROOT / "current.json",
            json.dumps(
                dict(
                    ids,
                    phase="armed",
                    worker_id="",
                    dispatch_id="",
                    job_id="",
                    worker_sid="",
                    until_ms=expiry,
                )
            ),
        )
        proc = await launch()
        await asyncio.wait_for(proc.wait(), 17)
        assert observed.is_set() and tries == [1]
        print(
            "registration PASS 503 before ACK, 200 after, disconnected, worker exited, no redial"
        )
    finally:
        await runner.cleanup()


async def exercise(mode, *, extended=False):
    preview = mode == "opal-preview"
    trial = mode == "opal-trial" or preview
    assert trial == TRIAL
    opal = mode == "opal" or trial
    binding = OPAL_ENV if opal else {}
    if trial:
        assert net.gethostbyname("app.deepslate.eu") == "127.0.0.1"
        binding = OPAL_ENV | {"DEEPSLATE_API_KEY": "fixture-only"}
    assert NAME == ("spreeair-speedair-opal" if opal else "spreeair-speedair-openai")
    captured = []
    completed = asyncio.Event()
    studio = Studio()
    await studio.start()
    lk = api.LiveKitAPI(URL, studio.key, studio.secret, failover=False)
    caller = rtc.Room()
    seen = []
    opened = asyncio.Event()
    closed = asyncio.Event()
    failed = asyncio.Event()
    heard = asyncio.Event()
    sockets = set()
    armed = True
    times = []

    async def socket(request):
        nonlocal armed
        times.append(time.monotonic())
        seen.append(armed)
        if not armed:
            raise web.HTTPForbidden()
        armed = False
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        sockets.add(request.transport)
        try:
            if opal:
                assert request.secure == trial
                assert (
                    request.headers.get("Authorization")
                    == "Bearer " + binding["DEEPSLATE_API_KEY"]
                )
                opened.set()
                return await opal_socket(
                    ws, captured, heard, completed, "de" if preview else "en"
                )
            start = await ws.receive_json()
            assert request.headers.get("Authorization") == "Bearer offline"
            cfg = start["session"]
            assert cfg["model"] == GPT and cfg["audio"]["output"]["voice"] == "marin"
            d = cfg["delegation"]
            assert d["type"] == "responses" and d["responses"]["model"] == ASTRA
            assert d["responses"]["reasoning"]["effort"] == "high"
            assert d["responses"]["parallel_tool_calls"] is False
            await ws.send_json(
                {"type": "session.started", "session": {"id": "session1"}}
            )
            opened.set()
            async for msg in ws:
                event = msg.json()
                if event["type"] == "session.close":
                    await ws.send_json(
                        {
                            "type": "session.closed",
                            "reason": "close_requested",
                            "usage": {"seconds": 0},
                        }
                    )
                    break
                if event["type"] != "session.input_audio.append" or heard.is_set():
                    continue
                audio = base64.b64decode(event["audio"])
                if not audio or tone(audio, 400) < 800:
                    continue
                heard.set()
                if mode == "abrupt":
                    request.transport.abort()
                    break
                if mode == "close":
                    await ws.close()
                    break
                if mode == "validation":
                    await ws.send_json(
                        {
                            "type": "error",
                            "error": {
                                "code": "responses_validation_failed",
                                "type": "invalid_request_error",
                                "message": "fixture",
                            },
                        }
                    )
                    continue
                await ws.send_json(
                    {
                        "type": "session.delegation.created",
                        "delegation": {"id": "d1", "target": "responses"},
                    }
                )
                for state in ("created", "completed"):
                    response = {
                        "model": ASTRA,
                        "id": "r1",
                        "reasoning": {
                            "effort": "low" if mode == "mismatch" else "high"
                        },
                        "status": state,
                    }
                    await ws.send_json(
                        {
                            "type": "response.event",
                            "delegation_id": "d1",
                            "event": {
                                "type": "response." + state,
                                "response": response,
                            },
                            "fixture_effective": {
                                "session_id": "session1",
                                "model": GPT,
                                "voice": "marin",
                                "delegation": "responses",
                            },
                        }
                    )
                if mode == "mismatch":
                    continue
                for _ in range(25):
                    await ws.send_json(
                        {
                            "type": "session.output_audio.delta",
                            "delta": base64.b64encode(pcm(800)).decode(),
                        }
                    )
                    await asyncio.sleep(0.02)
        except Exception:
            failed.set()
            raise
        finally:
            times.append(time.monotonic())
            sockets.clear()
            closed.set()
        return ws

    server = web.Application()
    path = (
        "/api/v1/vendors/fixture-vendor/organizations/fixture-org/realtime/opal-v3.0-preview"
        if opal
        else "/v1/live/sessions"
    )
    server.router.add_get(path, socket)
    runner = web.AppRunner(server, access_log=None)
    await runner.setup()
    if trial:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain("/peer.crt", "/peer.key")
        await web.TCPSite(runner, "127.0.0.1", 443, ssl_context=tls).start()
    else:
        await web.TCPSite(runner, "127.0.0.1", 8787).start()
    proc = stream = source = sender = None
    http = aiohttp.ClientSession(trust_env=False)
    name = "test-" + secrets.token_hex(5)
    control = name + "-control"

    async def info():
        try:
            async with http.get("http://127.0.0.1:8081/") as resp:
                if resp.status != 200:
                    return None
            async with http.get("http://127.0.0.1:8081/worker") as resp:
                return await resp.json()
        except aiohttp.ClientError:
            return None

    try:
        for room in (control, name):
            await lk.room.create_room(api.CreateRoomRequest(name=room))
        queue = asyncio.Queue()
        caller.on("track_subscribed", lambda t, *_: queue.put_nowait(t))
        await caller.connect(URL, studio.token(name, "caller"))
        ids = {"generation": secrets.token_hex(6), "attempt_id": secrets.token_hex(6)}
        lease_ms = 122000 if extended else 22000 if mode == "deadline" else 35000
        expiry = int(time.time() * 1000) + lease_ms
        lease = dict(
            ids,
            room=name,
            room_sid=await caller.sid,
            caller="caller",
            caller_sid="PA_expired" if mode == "sid" else caller.local_participant.sid,
            worker_identity="voice",
            version=1,
            mode=mode if trial else "mock",
            lang="de" if preview else "en",
            livekit_url=URL,
            mock_url="" if trial else "http://127.0.0.1:8787/v1",
            expires_ms=expiry,
        )
        publish(ROOT / "lease.json", json.dumps(lease))
        token = (
            api.AccessToken(studio.key, studio.secret)
            .with_ttl(datetime.timedelta(seconds=45))
            .with_grants(api.VideoGrants(agent=True))
            .to_jwt()
        )
        publish(ROOT / "worker.token", token)
        if opal:
            assert not PROVIDER.exists()
        else:
            publish(PROVIDER, "offline")
        current = dict(
            ids, worker_id="", dispatch_id="", job_id="", worker_sid="", until_ms=expiry
        )

        def advance(phase, **kw):
            current.update(phase=phase, **kw)
            publish(ROOT / "current.json", json.dumps(current))

        advance("armed")
        assert not await info()
        proc = await launch(binding)
        ready = await until(info)
        assert (
            ready["agent_name"] == NAME
            and ready["sdk_version"] == "1.9.6"
            and not ready.get("active_jobs")
        )
        print(mode, "ready", ready)
        advance("pending")
        dispatch = await lk.agent_dispatch.create_dispatch(
            api.CreateAgentDispatchRequest(
                agent_name=NAME,
                room=name,
                metadata=json.dumps(ids),
                restart_policy=JRP_NEVER,
            )
        )

        async def assigned():
            actual = await lk.agent_dispatch.get_dispatch(dispatch.id, name)
            if actual and actual.state.jobs:
                assert len(actual.state.jobs) == 1
                job = actual.state.jobs[0]
                if job.state.worker_id:
                    return job

        job = await until(assigned)
        assert (
            job.agent_name == NAME
            and job.dispatch_id == dispatch.id
            and job.room.sid == lease["room_sid"]
        )
        advance(
            "assigned",
            job_id=job.id,
            worker_id=job.state.worker_id,
            dispatch_id=dispatch.id,
        )
        print("bound job", job.id, job.state.worker_id, dispatch.id)

        async def participant():
            result = await lk.room.list_participants(
                api.ListParticipantsRequest(room=name)
            )
            return next((p for p in result.participants if p.identity == "voice"), None)

        if mode == "sid":
            await asyncio.wait_for(proc.wait(), 13)
            assert not seen and not await info()
            await lk.agent_dispatch.delete_dispatch(dispatch.id, name)
            await lk.room.delete_room(api.DeleteRoomRequest(room=name))
            await lk.room.delete_room(api.DeleteRoomRequest(room=control))
            print("sid PASS stale participant denied, zero sockets")
            return
        agent = await until(participant)
        assert not seen and not any(
            (
                agent.permission.can_publish,
                agent.permission.can_subscribe,
                agent.permission.can_publish_data,
                agent.permission.can_update_metadata,
            )
        )
        await lk.room.update_participant(
            api.UpdateParticipantRequest(
                room=name,
                identity="voice",
                permission=api.ParticipantPermission(
                    can_publish=True,
                    can_subscribe=True,
                    can_publish_sources=[MIC],
                    agent=True,
                ),
            )
        )
        for who, sid in (("caller", lease["caller_sid"]), ("voice", agent.sid)):
            p = await lk.room.get_participant(
                api.RoomParticipantIdentity(room=name, identity=who)
            )
            grant = p.permission
            assert (
                p.sid == sid
                and grant.can_publish
                and grant.can_subscribe
                and list(grant.can_publish_sources) == [MIC]
                and not grant.can_publish_data
                and not grant.can_update_metadata
            )
        assert not seen
        media_ms = 100000 if extended else 13000 if preview else 9000
        cutoff = (
            min(expiry, int(time.time() * 1000) + media_ms)
            if trial
            else expiry
        )
        media_end = time.monotonic() + cutoff / 1000 - time.time()
        advance("media", worker_sid=agent.sid, until_ms=cutoff)
        await asyncio.wait_for(opened.wait(), 5)
        assert (await info())["active_jobs"] == 1
        source = rtc.AudioSource(24000, 1)
        track = rtc.LocalAudioTrack.create_audio_track("microphone", source)
        await caller.local_participant.publish_track(
            track, rtc.TrackPublishOptions(source=MIC)
        )

        async def send():
            for _ in range(200):
                await source.capture_frame(rtc.AudioFrame(pcm(400), 24000, 1, 480))

        sender = asyncio.create_task(send())
        await asyncio.wait_for(heard.wait(), 5)
        start = time.monotonic()
        if trial or mode in ("withdraw", "deadline", "term", "fence", "opal"):
            async with asyncio.timeout(4):
                stream = rtc.AudioStream(
                    await queue.get(), sample_rate=24000, num_channels=1
                )
                async for event in stream:
                    if tone(bytes(event.frame.data), 800) > 800:
                        break
                else:
                    raise AssertionError("reply absent")
            if opal:
                from deepslate.core.proto import realtime_pb2 as pb

                await asyncio.wait_for(completed.wait(), 2)
                hosted = captured[0].tts_configuration.hosted
                assert hosted.voice_ref.voice_id == "fixture-voice"
                assert hosted.mode == pb.HostedTtsMode.HIGH_QUALITY
                assert "public_lookup" in str(captured)
                assert ("booking_options" in str(captured)) == preview
                if preview:
                    print(
                        "Spoken Alex Winter verified, SP101, SPR502, connection and rail advice"
                    )
                print(
                    "opal-v3.0-preview hosted HIGH_QUALITY, 400 Hz input, public baggage lookup, 800 Hz reply"
                )
            else:
                print("400 Hz input, 800 Hz reply, synthetic delegation")
            await asyncio.sleep(0.6)
            assert not closed.is_set()
            start = time.monotonic()
            if mode == "withdraw":
                advance("withdrawn")
            if mode in ("fence", "opal"):
                # Show that the controller can still cut both paths with the worker suspended.
                os.killpg(proc.pid, signal.SIGSTOP)
                try:
                    advance("withdrawn")
                    assert not armed and len(sockets) == 1
                    next(iter(sockets)).abort()
                    await asyncio.wait_for(closed.wait(), 2)
                    await lk.room.delete_room(api.DeleteRoomRequest(room=name))
                finally:
                    os.killpg(proc.pid, signal.SIGCONT)
            if mode == "term":
                proc.terminate()
        wait = 24 if mode == "deadline" or trial else 4
        await asyncio.wait_for(closed.wait(), 110 if extended else wait)
        elapsed = time.monotonic() - start
        if mode == "deadline":
            assert abs(time.time() - expiry / 1000) < 1
        await asyncio.wait_for(proc.wait(), 8)
        assert proc.returncode == 0
        if trial:
            duration = times[1] - times[0]
            if preview:
                assert media_ms / 1000 - 3 < duration < media_ms / 1000 + 1
            else:
                assert 0 < duration < 10
            assert abs(times[1] - media_end) < 1
            print(
                "TLS mock socket seconds",
                round(duration, 3),
                "cutoff offset seconds",
                round(times[1] - media_end, 3),
                "exit offset seconds",
                round(time.monotonic() - media_end, 3),
            )
            assert time.time() * 1000 < expiry
        elif opal:
            print("withdrawal to process exit", round(time.monotonic() - start, 3), "s")
            assert time.time() * 1000 < expiry
        assert (
            seen == [True] and not failed.is_set() and not sockets and not await info()
        )
        if trial or mode in ("withdraw", "deadline", "opal"):
            replay = await launch(binding)
            assert await asyncio.wait_for(replay.wait(), 8) != 0
            assert not await info()
            print("replay denied")
        assert seen == [True]
        if mode not in ("fence", "opal"):
            await lk.agent_dispatch.delete_dispatch(dispatch.id, name)
            await lk.room.delete_room(api.DeleteRoomRequest(room=name))
        result = await lk.room.list_rooms(api.ListRoomsRequest(names=[name, control]))
        assert [r.name for r in result.rooms] == [control]
        await lk.room.delete_room(api.DeleteRoomRequest(room=control))
        print(
            mode,
            "PASS 1 attempted / 1 accepted, socket closed",
            round(elapsed, 3),
            "s, worker exited, control survived",
        )
    finally:
        if sender:
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)
        if stream:
            await stream.aclose()
        if source:
            await source.aclose()
        await caller.disconnect()
        if proc and proc.returncode is None:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), 9)
        await http.close()
        await lk.aclose()
        await runner.cleanup()
        await studio.stop()


async def main():
    assert os.getuid() == os.getgid() == 10001
    ROOT.mkdir(exist_ok=True)
    if TRIAL:
        assert sys.argv[1:] in (["opal-trial"], ["opal-preview"])
    elif NAME == "spreeair-speedair-opal":
        assert sys.argv[1:] == ["opal"]
        from unittest.mock import patch

        from worker import check_environment

        for bad in [
            *[
                {k: v for k, v in OPAL_ENV.items() if k != missing}
                for missing in OPAL_ENV
            ],
            {**OPAL_ENV, "DEEPSLATE_HOSTED_VOICE_ID": "other"},
            {**OPAL_ENV, "DEEPSLATE_BASE_URL": "http://example.invalid"},
        ]:
            with patch.dict(os.environ, bad, clear=True):
                try:
                    check_environment()
                except PermissionError:
                    continue
                raise AssertionError("unapproved Opal binding accepted")
        print("six invalid Opal bindings denied")
    else:
        PROVIDER.parent.mkdir(parents=True, exist_ok=True)
    for mode in sys.argv[1:] or [
        "registration",
        "withdraw",
        "sid",
        "fence",
        "deadline",
        "validation",
        "mismatch",
        "close",
        "abrupt",
        "term",
    ]:
        if mode == "registration":
            await registration_loss()
        else:
            extended = mode == "opal-preview" and os.getenv("FULL_PREVIEW") == "1"
            # Allow the 100-second media fixture to reach its own cutoff and drain.
            await asyncio.wait_for(
                exercise(mode, extended=extended), 145 if extended else 45
            )


if __name__ == "__main__":
    asyncio.run(main())
