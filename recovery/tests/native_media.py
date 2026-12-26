"""Actual RTC -> pinned native connector -> loopback socket -> RTC. No model."""

import asyncio
import base64
import math
import time
from array import array

from aiohttp import web
from livekit import rtc

from adapters.native import ASTRA, GEMINI, GPT, OPAL, PHONIC, NativeSession
from adapters.voice import URL, Studio
from domains.spreeair.service import answer


def pcm(hz, rate=24000):
    return array(
        "h",
        (int(10000 * math.sin(2 * math.pi * hz * i / rate)) for i in range(rate // 50)),
    ).tobytes()


def tone(buf, hz):
    samples = memoryview(buf).cast("h")
    return abs(
        sum(
            x
            * complex(
                math.cos(i * hz * math.tau / 24000), math.sin(i * hz * math.tau / 24000)
            )
            for i, x in enumerate(samples)
        )
    ) / len(samples)


async def opal_socket(ws, captured, heard, completed, lang="en"):
    from deepslate.core.proto import realtime_pb2 as pb

    async def send(**fields):
        await ws.send_bytes(pb.ClientBoundMessage(**fields).SerializeToString())

    rate = 24000
    async for message in ws:
        item = pb.ServiceBoundMessage.FromString(message.data)
        field = item.WhichOneof("payload")
        if field == "initialize_session_request":
            config = item.initialize_session_request
            rate = config.input_audio_line.sample_rate
            captured.append(config)
            await send(session_ready={})
        elif field == "reconfigure_session_request":
            rate = item.reconfigure_session_request.input_audio_line.sample_rate or rate
        elif field == "update_tool_definitions_request":
            captured.append(item.update_tool_definitions_request)
        elif field == "user_input" and not heard.is_set():
            data = item.user_input.audio_data.data
            if not data or tone(data, 400 * 24000 / rate) < 800:
                continue
            heard.set()
            await send(
                user_transcription_result={
                    "text": "Alex Winter, 1991, Bremen. Alternativen und Gepäck"
                    if lang == "de"
                    else "Baggage",
                    "language": lang,
                    "turn_id": 1,
                }
            )
            await send(response_begin={"turn_id": 1})
            await send(
                tool_call_request={
                    "id": "lookup1",
                    "name": "public_lookup",
                    "parameters": {"topic": "bags"},
                    "turn_id": 1,
                }
            )
            await send(response_end={"turn_id": 1})
        elif field == "tool_call_response":
            reply = item.tool_call_response
            if reply.id == "lookup1":
                assert ("23 Kilo" if lang == "de" else "23 kg") in reply.result
                if lang == "de":
                    await send(response_begin={"turn_id": 2})
                    await send(
                        tool_call_request={
                            "id": "lookup2",
                            "name": "booking_options",
                            "parameters": {},
                            "turn_id": 2,
                        }
                    )
                    await send(response_end={"turn_id": 2})
                    continue
            else:
                assert lang == "de" and reply.id == "lookup2"
                assert all(
                    x in reply.result for x in ("SP101", "SPR502", "15:50", "16:30")
                )
            turn = 3 if lang == "de" else 2
            await send(response_begin={"turn_id": turn})
            await send(model_text_fragment={"turn_id": turn, "text": "One bag"})
            for _ in range(25):
                await send(
                    model_audio_chunk={
                        "turn_id": turn,
                        "audio": {"data": pcm(800, rate)},
                    }
                )
                await asyncio.sleep(0.02)
            await send(inference_complete={"turn_id": turn})
            await send(response_end={"turn_id": turn})
            completed.set()
    return ws


async def exercise(studio, kind):
    gpt = kind == GPT
    attempts = []
    captured = []
    heard = asyncio.Event()

    completed = asyncio.Event()

    async def phonic_socket(ws):
        captured.append(await ws.receive_json())
        await ws.send_json({"type": "conversation_created", "conversation_id": "demo"})
        async for message in ws:
            item = message.json()
            if item.get("type") != "audio_chunk" or heard.is_set():
                continue
            data = base64.b64decode(item["audio"])
            if not data or tone(data, 400) < 800:
                continue
            heard.set()
            await ws.send_json({"type": "assistant_started_speaking"})
            for i in range(25):
                await ws.send_json(
                    {
                        "type": "audio_chunk",
                        "text": "One bag" if not i else "",
                        "audio": base64.b64encode(pcm(800)).decode(),
                    }
                )
                await asyncio.sleep(0.02)
            await ws.send_json({"type": "assistant_finished_speaking"})
            completed.set()
        return ws

    async def socket(req):
        attempts.append(req.path)
        ws = web.WebSocketResponse()
        await ws.prepare(req)
        if kind == OPAL:
            return await opal_socket(ws, captured, heard, completed)
        if kind == PHONIC:
            return await phonic_socket(ws)
        start = await ws.receive_json()
        captured.append(start)
        await ws.send_json(
            {"type": "session.started", "session": {"id": "fixture"}}
            if gpt
            else {"event_type": "interaction.created", "interaction_id": "fixture"}
        )
        async for msg in ws:
            ev = msg.json()
            if ev.get("type") == "session.close":
                await ws.send_json(
                    {"type": "session.closed", "reason": "close_requested"}
                )
                break
            if ev.get("type", ev.get("event_type")) not in (
                "session.input_audio.append",
                "input.audio.append",
            ):
                continue
            data = base64.b64decode(ev.get("audio", ev.get("data")))
            if heard.is_set() or not data:
                continue
            if tone(data, 400 if gpt else 600) < 800:
                continue
            heard.set()
            for _ in range(45):
                out = base64.b64encode(pcm(800)).decode()
                await ws.send_json(
                    {"type": "session.output_audio.delta", "delta": out}
                    if gpt
                    else {
                        "event_type": "output.audio.append",
                        "data": out,
                        "mime_type": "audio/pcm;rate=24000",
                    }
                )
                await asyncio.sleep(0.02)
            completed.set()
        return ws

    server = web.Application()
    path = "/v1/live/sessions" if gpt else "/interactions/live"
    if kind == OPAL:
        path = "/api/v1/vendors/test/organizations/test/realtime/opal-v3.0-preview"
    if kind == PHONIC:
        path = "/v1/sts/ws"
    server.router.add_get(path, socket)
    runner = web.AppRunner(server, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = runner.addresses[0][1]
    from contextlib import ExitStack
    from unittest.mock import patch

    redirect = ExitStack()
    if kind == PHONIC:
        from phonic.environment import PhonicEnvironment

        redirect.enter_context(
            patch.object(
                PhonicEnvironment.DEFAULT, "production", f"ws://127.0.0.1:{port}"
            )
        )
    worker, caller = rtc.Room(), rtc.Room()
    tracks = asyncio.Queue()
    microphone_closed = asyncio.Event()
    reply_closed = asyncio.Event()
    worker.on("track_unsubscribed", lambda *_: microphone_closed.set())
    caller.on("track_unsubscribed", lambda *_: reply_closed.set())
    caller.on("track_subscribed", lambda t, *_: tracks.put_nowait(t))

    async def lookup(topic):
        return answer(topic, "en")

    x = NativeSession(time.monotonic() + 15, lambda: True, lambda *_: None)

    async def speak():
        for _ in range(300):
            await source.capture_frame(rtc.AudioFrame(pcm(400), 24000, 1, 480))

    stream = sender = source = published = None
    try:
        await worker.connect(URL, studio.token(kind, "assistant"))
        await caller.connect(URL, studio.token(kind, "caller"))
        await x.start(
            worker,
            "caller",
            kind,
            "offline",
            lookup,
            "en",
            fixture=port,
            opal=("test", "test", "demo"),
        )
        source = rtc.AudioSource(24000, 1)
        track = rtc.LocalAudioTrack.create_audio_track("microphone", source)
        published = await caller.local_participant.publish_track(
            track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE)
        )
        sender = asyncio.create_task(speak())
        async with asyncio.timeout(9):
            stream = rtc.AudioStream(
                await tracks.get(), sample_rate=24000, num_channels=1
            )
            async for event in stream:
                if tone(bytes(event.frame.data), 800) > 800:
                    break
            else:
                raise AssertionError("no response")
        await asyncio.wait_for(completed.wait(), 2)
        assert heard.is_set() and attempts == [path]
        if kind != PHONIC:
            assert x.boundary.attempts == x.boundary.accepted == 1
        assert "public_lookup" in str(captured)
        if kind == OPAL:
            assert captured[0].tts_configuration.hosted.voice_ref.voice_id == "demo"
        elif kind == PHONIC:
            assert PHONIC in str(captured)
        elif gpt:
            cfg = captured[0]["session"]
            assert cfg["model"] == GPT and cfg["audio"]["output"]["voice"] == "marin"
            delegation = cfg["delegation"]["responses"]
            assert (
                delegation["model"] == ASTRA
                and delegation["reasoning"]["effort"] == "high"
            )
        else:
            assert GEMINI in str(captured[0])
        print(kind, "400 Hz input, 800 Hz reply, one socket, public tools only")
    finally:
        try:
            if sender:
                sender.cancel()
                await asyncio.gather(sender, return_exceptions=True)
            if stream:
                await stream.aclose()
            # Close SDK-owned streams before removing their underlying RTC tracks.
            await x.close()
            if published:
                await caller.local_participant.unpublish_track(published.sid)
            if source:
                await source.aclose()
            if completed.is_set():
                for sid in list(worker.local_participant.track_publications):
                    await worker.local_participant.unpublish_track(sid)
                await asyncio.wait_for(
                    asyncio.gather(microphone_closed.wait(), reply_closed.wait()), 2
                )
        finally:
            await caller.disconnect()
            await worker.disconnect()
            await runner.cleanup()
            redirect.close()


async def run():
    studio = Studio()
    await studio.start()
    try:
        for model in (OPAL, GEMINI, PHONIC, GPT):
            await exercise(studio, model)
    finally:
        await studio.stop()


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(run(), 45))
