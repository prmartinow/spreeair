"""Loopback speech service that issues one real SDK tool request on microphone activity."""

import asyncio
import os
import socket
from pathlib import Path

from aiohttp import web
from deepslate.core.proto import realtime_pb2 as pb
from livekit import rtc

from adapters import journal
from adapters.opal import OpalSettings
from adapters.room import OpalRoom
from adapters.voice import audio
from app.server import build


async def opal(req):
    ws = web.WebSocketResponse()
    await ws.prepare(req)

    async def send(**fields):
        await ws.send_bytes(pb.ClientBoundMessage(**fields).SerializeToString())

    rate = 24000
    called = False
    async for msg in ws:
        inbound = pb.ServiceBoundMessage.FromString(msg.data)
        field = inbound.WhichOneof("payload")
        if field == "initialize_session_request":
            rate = inbound.initialize_session_request.input_audio_line.sample_rate
            await send(session_ready={})
        elif field == "reconfigure_session_request":
            rate = (
                inbound.reconfigure_session_request.input_audio_line.sample_rate or rate
            )
        elif field == "user_input" and not called:
            data = inbound.user_input.audio_data.data
            if not data or max(map(abs, memoryview(data).cast("h"))) < 200:
                continue
            called = True
            await send(
                user_transcription_result={
                    "text": "Baggage",
                    "turn_id": 1,
                    "language": "en",
                }
            )
            await send(response_begin={"turn_id": 1})
            await send(
                tool_call_request={
                    "id": "bags1",
                    "name": "public_lookup",
                    "parameters": {"topic": "bags"},
                    "turn_id": 1,
                }
            )
            await send(response_end={"turn_id": 1})
        elif field == "tool_call_response":
            assert "23 kg" in inbound.tool_call_response.result
            text = inbound.tool_call_response.result
            await send(response_begin={"turn_id": 2})
            resample = rtc.AudioResampler(input_rate=22050, output_rate=rate)
            n = 0

            async def play(frame):
                nonlocal n
                chunk = bytes(frame.data)
                n += len(chunk)
                await send(model_audio_chunk={"turn_id": 2, "audio": {"data": chunk}})
                await asyncio.sleep(frame.duration)

            async for frame in audio(text, "en"):
                for f in resample.push(frame):
                    await play(f)
            for f in resample.flush():
                await play(f)
            await send(
                model_speech_progress={
                    "turn_id": 2,
                    "text": text,
                    "audio_bytes_played": n,
                    "exact": False,
                }
            )
            await send(inference_complete={"turn_id": 2})
            await send(response_end={"turn_id": 2})
    return ws


async def app():
    root = Path(os.environ["TEST_RUNTIME"])
    fixture = web.Application()
    fixture.router.add_get(
        "/api/v1/vendors/test/organizations/test/realtime/opal-v3.0-preview", opal
    )
    runner = web.AppRunner(fixture, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    port = runner.addresses[0][1]
    settings = OpalSettings.from_binding(
        {
            "DEEPSLATE_API_KEY": "offline",
            "DEEPSLATE_VENDOR_ID": "test",
            "DEEPSLATE_ORGANIZATION_ID": "test",
            "DEEPSLATE_HOSTED_VOICE_ID": "demo",
        }
    )
    result = build(
        root,
        os.environ.pop("REHEARSAL_PASSWORD"),
        native_factory=lambda x: OpalRoom(x, settings, fixture=port),
    )
    journal.setup(root)

    async def cleanup(_):
        await runner.cleanup()
        journal.DBOS.destroy()

    result.on_cleanup.append(cleanup)
    return result


if __name__ == "__main__":
    if {n for _, n in socket.if_nameindex()} != {"lo", "test0"}:
        raise SystemExit("fixture namespace required")
    web.run_app(app(), host="127.0.0.1", port=8797, access_log=None, print=None)
