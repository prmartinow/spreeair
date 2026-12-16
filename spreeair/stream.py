"""LiveKit Agents audio endpoints for the browser's duplex PCM WebSocket."""
import asyncio
import logging
from contextlib import suppress
from time import monotonic, time

from livekit import rtc
from livekit.agents.voice import io
from starlette.websockets import WebSocketDisconnect, WebSocketState

INPUT_RATE = 16_000
OUTPUT_RATE = 24_000
PACKET = 640  # 20 ms, signed 16-bit mono
log = logging.getLogger(__name__)


class Microphone(io.AudioInput):
    def __init__(self):
        super().__init__(label="browser")
        self.frames = asyncio.Queue(maxsize=40)

    async def __anext__(self):
        return rtc.AudioFrame(await self.frames.get(), INPUT_RATE, 1, PACKET // 2)

    async def read(self, socket):
        # Catch up from short bursts, never spool a stale conversation.
        available = 50
        last = monotonic()
        while True:
            message = await socket.receive()
            if message["type"] == "websocket.disconnect":
                return
            data = message.get("bytes")
            now = monotonic()
            available = min(50, available + (now - last) * 55) - 1
            last = now
            if data is None or len(data) != PACKET or available < 0:
                raise ValueError("Invalid microphone stream")
            async with asyncio.timeout(1):
                await self.frames.put(data)


class Speaker(io.AudioOutput):
    """Pace playout. At most a short jitter buffer should reach the browser."""

    def __init__(self, emit):
        super().__init__(label="browser", sample_rate=OUTPUT_RATE,
                         capabilities=io.AudioOutputCapabilities(pause=False))
        self.emit_packet = emit
        self._start = self._until = 0.0
        self._duration = 0.0
        self._timer = None
        self._generation = 0

    async def capture_frame(self, frame):
        if frame.sample_rate != OUTPUT_RATE or frame.num_channels != 1:
            raise ValueError("Unexpected speaker format")
        gen = self._generation
        if self._timer:
            await self.wait_for_playout()
        pcm = frame.data.tobytes()
        chunk = OUTPUT_RATE // 50 * 2
        for offset in range(0, len(pcm), chunk):
            ahead = self._until - monotonic() - 0.10
            if ahead > 0:
                await asyncio.sleep(ahead)
            if gen != self._generation:
                return
            if not self._duration:
                await super().capture_frame(frame)
                self._start = monotonic()
                self.on_playback_started(created_at=time())
            part = pcm[offset:offset + chunk]
            seconds = len(part) / (OUTPUT_RATE * 2)
            self._until = max(monotonic(), self._until) + seconds
            self._duration += seconds
            self.emit_packet(part)

    def flush(self):
        super().flush()
        if self._duration and self._timer is None:
            self._timer = asyncio.get_running_loop().call_later(
                max(0, self._until - monotonic()), self._finish, False
            )

    def _finish(self, interrupted):
        if self._timer:
            self._timer.cancel()
            self._timer = None
        duration = self._duration
        if not duration:
            return
        if interrupted:
            duration = max(0, duration - max(0, self._until - monotonic()))
        self._duration = self._until = 0.0
        self.on_playback_finished(playback_position=duration, interrupted=interrupted)

    def clear_buffer(self):
        self._generation += 1
        super().flush()
        self._finish(True)
        self.emit_packet({"type": "clear"})


async def bridge(socket, factory, *, allow_writes=False, limit=270):
    """One bounded, private session per connection. Never log messages or raw errors."""
    mic = Microphone()
    packets = asyncio.Queue(maxsize=100)
    stopped = asyncio.Event()
    error = None
    session = agent = None
    tasks = set()

    def emit(msg):
        if stopped.is_set():
            return
        try:
            packets.put_nowait(msg)
        except asyncio.QueueFull:
            fail("Die Verbindung ist zu langsam. Bitte ruf erneut an.")

    def fail(reason):
        nonlocal error
        error = reason
        stopped.set()

    async def tool(event):
        msg = {"type": "tool", "name": event["name"], "status": event["status"],
               "text": event["message"]}
        if "outcome" in event:
            msg["outcome"] = event["outcome"]
        emit(msg)

    speaker = Speaker(emit)

    async def write():
        while True:
            msg = await packets.get()
            async with asyncio.timeout(3):
                if isinstance(msg, bytes):
                    await socket.send_bytes(msg)
                else:
                    await socket.send_json(msg)

    def conversation(event):
        item = event.item
        if getattr(item, "role", "") == "assistant" and item.text_content:
            emit({"type": "transcript", "role": "assistant", "text": item.text_content})

    def user(event):
        if event.is_final and event.transcript:
            emit({"type": "transcript", "role": "user", "text": event.transcript})

    def provider_error(event):
        if not getattr(event.error, "recoverable", False):
            fail("Der Sprachdienst ist gerade nicht verfügbar. Bitte versuche es erneut.")

    try:
        session, agent = factory(allow_writes=allow_writes, on_tool=tool)
        session.input.audio = mic
        session.output.audio = speaker
        session.on("conversation_item_added", conversation)
        session.on("user_input_transcribed", user)
        session.on("agent_state_changed", lambda e: emit({"type": "state", "state": e.new_state}))
        session.on("close", lambda _: stopped.set())
        session.on("error", provider_error)
        async with asyncio.timeout(limit):
            # The browser can close while the provider is connecting.
            reader = asyncio.create_task(mic.read(socket))
            closed = asyncio.create_task(stopped.wait())
            startup = asyncio.create_task(session.start(agent=agent, record=False))
            tasks.update([reader, closed, startup])
            done, _ = await asyncio.wait(tasks, timeout=20, return_when=asyncio.FIRST_COMPLETED)
            if not done:
                fail("Der Aufbau hat zu lange gedauert. Bitte versuche es erneut.")
            elif startup in done:
                startup.result()
                if not stopped.is_set() and reader not in done:
                    await socket.send_json({"type": "ready", "sampleRate": OUTPUT_RATE,
                                            "allowWrites": allow_writes})
                    writer = asyncio.create_task(write())
                    tasks.add(writer)
                    done, _ = await asyncio.wait([reader, writer, closed],
                                                 return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
    except TimeoutError:
        fail("Das Zeitlimit dieses Anrufs ist erreicht.")
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        log.warning("Hotline stopped (%s)", type(exc).__name__)
        fail("Die Verbindung ist fehlgeschlagen. Bitte versuche es erneut.")
    finally:
        stopped.set()
        if agent is not None:
            agent.disconnect()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if (socket.client_state == WebSocketState.CONNECTED
                and socket.application_state == WebSocketState.CONNECTED):
            with suppress(Exception):
                async with asyncio.timeout(1):
                    await socket.send_json({"type": "error", "message": error} if error else {"type": "end"})
        speaker.clear_buffer()
        for resource in (session, agent):
            if resource is not None:
                try:
                    async with asyncio.timeout(5):
                        await resource.aclose()
                except Exception as exc:
                    log.warning("Hotline cleanup (%s)", type(exc).__name__)
