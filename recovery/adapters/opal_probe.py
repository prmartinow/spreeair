"""One fixed synthetic exchange for the trusted host. No application or CLI entry point."""

import asyncio
import os
import ssl
import time

import aiohttp
from deepslate.core.proto import realtime_pb2 as pb

from adapters.native import OneConnection

PATH = "/bifrost/deepslate/v1/realtime"
PROMPT = "For a synthetic microphone check, please say hello once."
LINE = {"sample_rate": 24000, "channel_count": 1, "sample_format": "SIGNED_16_BIT"}


async def exchange(socket):
    async def send(**fields):
        await socket.send_bytes(pb.ServiceBoundMessage(**fields).SerializeToString())

    await send(
        initialize_session_request={"input_audio_line": LINE, "output_audio_line": LINE}
    )
    phase = "waiting"
    samples = 0
    peak = 0
    turn = None
    async for msg in socket:
        if msg.type != aiohttp.WSMsgType.BINARY:
            raise ValueError("binary frames required")
        frame = pb.ClientBoundMessage.FromString(msg.data)
        name = frame.WhichOneof("payload")
        if phase == "waiting" and name == "session_ready":
            phase = "ready"
            await send(
                user_input={
                    "packet_id": 1,
                    "mode": "IMMEDIATE",
                    "text_data": {"data": PROMPT},
                }
            )
        elif phase == "ready" and name == "response_begin":
            phase = "speaking"
            turn = frame.response_begin.turn_id
        elif phase == "speaking" and name == "model_audio_chunk":
            chunk = frame.model_audio_chunk
            data = chunk.audio.data
            if chunk.turn_id != turn or len(data) % 2 or not data:
                raise ValueError("invalid PCM")
            samples += len(data) // 2
            if samples > 240000:
                raise ValueError("excess audio")
            peak = max(peak, max(map(abs, memoryview(data).cast("h"))))
        elif phase == "speaking" and name == "response_end":
            if frame.response_end.turn_id != turn or not peak:
                raise ValueError("unverified audio")
            return {"samples": samples, "rate": 24000, "nonzero": True}
        elif name not in (
            "model_text_fragment",
            "inference_complete",
            "model_speech_progress",
            "turn_snapshot",
            "pong",
        ):
            raise ValueError("unexpected provider event")
    raise ConnectionError("incomplete exchange")


def consume(root):
    # The trusted host supplies a private persistent directory per authorization.
    # This file is never reset on an uncertain outcome.
    with (root / "attempt").open("xb") as f:
        f.write(b"started")
        f.flush()
        os.fsync(f.fileno())
    fd = os.open(root, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


async def probe(root, deadline, tls, *, fixture=None):
    """The host owns the TLS context and lifetime. Neither is sent to a worker."""
    if not 0 < deadline - time.monotonic() <= 10:
        raise PermissionError()
    if fixture is None:
        if (
            not isinstance(tls, ssl.SSLContext)
            or tls.verify_mode != ssl.CERT_REQUIRED
            or not tls.check_hostname
        ):
            raise PermissionError()
        url = "wss://127.0.0.1:18492" + PATH
    else:
        if (
            tls is not None
            or type(fixture) != int
            or not 1 <= fixture <= 65535
            or fixture == 18492
        ):
            raise PermissionError()
        url = f"ws://127.0.0.1:{fixture}" + PATH
    consume(root)
    edge = OneConnection(deadline)
    try:
        async with asyncio.timeout(max(0, deadline - time.monotonic())):
            async with edge.client.ws_connect(
                url,
                ssl=tls if tls is not None else True,
                max_msg_size=262144,
                timeout=aiohttp.ClientWSTimeout(ws_close=0.25),
            ) as socket:
                result = await exchange(socket)
            if edge.attempts != 1 or time.monotonic() >= deadline:
                raise PermissionError()
            return result
    finally:
        await edge.client.close()
