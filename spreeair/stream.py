"""LiveKit Agents endpoints for browser voice and text conversations."""
import asyncio
import json
import logging
import re
from collections import Counter
from contextlib import suppress
from fractions import Fraction
from time import monotonic, time

import av
from livekit import rtc
from livekit.agents.voice import io
from starlette.websockets import WebSocketDisconnect, WebSocketState

IDLE_SECONDS = 10
INPUT_RATE = 16_000
OUTPUT_RATE = 24_000
NATURAL_TEMPO = 1.10
PACKET_OUT = OUTPUT_RATE // 50 * 2  # 20 ms of PCM16
PACKET = 640  # 20 ms, signed 16-bit mono
log = logging.getLogger(__name__)


class Activity:
    """One server-side idle clock per connection, independent of browser timers."""

    def __init__(self):
        self.now = asyncio.get_running_loop().time
        self.tools = Counter()
        self.speaking = False
        self.touch()

    def touch(self):
        self.deadline = self.now() + IDLE_SECONDS

    def voice_state(self, event):
        if event.new_state == "speaking" or self.speaking:
            self.speaking = event.new_state == "speaking"
            self.touch()

    def microphone(self, pcm):
        # Continuous silent frames, muted tabs and background noise are not turns.
        if self.speaking and any(abs(sample) > 180 for sample in memoryview(pcm).cast("h")):
            self.touch()

    def tool(self, event):
        name, status = event["name"], event["status"]
        if status == "started":
            self.tools[name] += 1
        elif status == "processing":
            self.tools[name] = max(1, self.tools[name])
        elif self.tools[name] > 1:
            self.tools[name] -= 1
        else:
            self.tools.pop(name, None)
        self.touch()

    async def wait(self):
        while True:
            remaining = self.deadline - self.now()
            if remaining <= 0 and not self.tools:
                return
            await asyncio.sleep(remaining if remaining > 0 else IDLE_SECONDS)


class Microphone(io.AudioInput):
    def __init__(self):
        super().__init__(label="browser")
        self.frames = asyncio.Queue(maxsize=40)

    async def __anext__(self):
        return rtc.AudioFrame(await self.frames.get(), INPUT_RATE, 1, PACKET // 2)

    async def read(self, socket, activity):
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
            activity.microphone(data)
            async with asyncio.timeout(1):
                await self.frames.put(data)


_SLOW_REQUEST = re.compile(
    r"(?:(?:(?:could|can|would) you )?(?:please )?"
    r"(?:(?:say|repeat|speak|read) (?:it |that |this |the (?:number|code|time) )?)?"
    r"(?:again )?(?:a (?:little|bit) )?(?:more slowly|slower)(?: please)?"
    r"|(?:(?:können|könnten) sie )?(?:das |die nummer |den code |noch ?mal |etwas |ein bisschen |bitte ){0,5}"
    r"langsamer(?: bitte| sprechen| wiederholen| sagen){0,2})"
)


class ReplyPacing:
    """Time-stretch one reply, leaving sample rate and pitch intact."""

    def __init__(self, tempo=1.0):
        self._default_tempo = tempo
        self.reset()

    def reset(self):
        self.remaining = self.quiet = 0
        self.heard_speech = False
        self._rate = self._default_tempo
        self._tempo = self._filter = None
        self._leading = bytearray()

    def request(self, text):
        self.reset()
        words = " ".join(re.findall(r"\w+", text.casefold()))
        if _SLOW_REQUEST.fullmatch(words):
            self._rate = 0.86
            self.remaining = 5

    def avoid_underrun(self):
        # If the provider streams at real time, speeding it up can create
        # gaps. Stop compressing for the rest of this reply without a splice.
        if self._rate > 1 and self._filter is not None:
            self._filter.process_command("tempo", "1.0")
            self._rate = 1.0

    def render(self, pcm):
        """Bypass the filter entirely for native-speed playback."""
        if self._tempo is None and self._rate == 1:
            yield from self.packets(pcm)
            return
        if self._tempo is None:
            # Very short sounds can be shorter than the filter window. Pass those
            # through unchanged at flush, otherwise start after 60 ms of input.
            self._leading.extend(pcm)
            if len(self._leading) < 3 * PACKET_OUT:
                return
            pcm = bytes(self._leading)
            self._leading.clear()
            graph = av.filter.Graph()
            graph.threads = 1
            source = graph.add_abuffer(sample_rate=OUTPUT_RATE, format="s16", layout="mono",
                                       time_base=Fraction(1, OUTPUT_RATE))
            self._filter = graph.add("atempo", str(self._rate))
            source.link_to(self._filter)
            self._filter.link_to(graph.add("abuffersink"))
            graph.configure()
            self._tempo = graph
        for part in self.packets(pcm):
            frame = av.AudioFrame(format="s16", layout="mono", samples=len(part) // 2)
            frame.sample_rate = OUTPUT_RATE
            frame.planes[0].update(part)
            self._tempo.push(frame)
            yield from self._drain()

    def _drain(self):
        while True:
            try:
                output = self._tempo.pull()
            except (av.error.BlockingIOError, av.error.EOFError):
                return
            yield bytes(output.planes[0])[:output.samples * 2]

    def finish(self):
        if self._tempo is not None:
            self._tempo.push(None)
            yield from self._drain()
        elif self._leading:
            yield bytes(self._leading)
        self.reset()

    def packets(self, pcm):
        size = PACKET_OUT
        for offset in range(0, len(pcm), size):
            part = pcm[offset:offset + size]
            if self.remaining:
                # After 80 ms below roughly -45 dB, pad the gap once on speech
                # resumption. Never delay the first word or lengthen trailing silence.
                if all(abs(s) < 180 for s in memoryview(part).cast("h")):
                    self.quiet += len(part)
                else:
                    if self.heard_speech and self.quiet >= 4 * size:
                        self.remaining -= 1
                        for _ in range(7):
                            yield bytes(size)
                    self.heard_speech = True
                    self.quiet = 0
            yield part


class Speaker(io.AudioOutput):
    """Pace playout. At most a short jitter buffer should reach the browser."""

    def __init__(self, emit, *, tempo=NATURAL_TEMPO):
        super().__init__(label="browser", sample_rate=OUTPUT_RATE,
                         capabilities=io.AudioOutputCapabilities(pause=False))
        self.emit_packet = emit
        self._start = self._until = 0.0
        self._duration = 0.0
        self._timer = None
        self._generation = 0
        self._tempo = tempo
        self.pacing = ReplyPacing(tempo)
        self._playing = None

    async def capture_frame(self, frame):
        if frame.sample_rate != OUTPUT_RATE or frame.num_channels != 1:
            raise ValueError("Unexpected speaker format")
        gen = self._generation
        if self._timer:
            await self.wait_for_playout()
        if gen != self._generation:
            return
        if self._playing is None:
            await super().capture_frame(frame)
            # Later transcripts affect the next segment, never the active filter.
            self._playing, self.pacing = self.pacing, ReplyPacing(self._tempo)
        if self._duration >= .12 and self._until - monotonic() + frame.duration < .045:
            self._playing.avoid_underrun()
        for part in self._playing.render(frame.data.tobytes()):
            ahead = self._until - monotonic() - 0.10
            if ahead > 0:
                await asyncio.sleep(ahead)
            if gen != self._generation:
                return
            self._send(part)

    def _send(self, part):
        if not self._duration:
            self._start = monotonic()
            self.on_playback_started(created_at=time())
        seconds = len(part) / (OUTPUT_RATE * 2)
        self._until = max(monotonic(), self._until) + seconds
        self._duration += seconds
        self.emit_packet(part)

    def flush(self):
        if self._playing is not None:
            for part in self._playing.finish():
                self._send(part)
            self._playing = None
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
        buffered = self._playing is not None and not self._duration
        self._playing = None
        super().flush()
        if buffered:
            self.on_playback_finished(playback_position=0, interrupted=True)
        else:
            self._finish(True)
        self.emit_packet({"type": "clear"})


async def read_chat(socket, agent, emit, activity=None):
    """Treat typed messages as user input only. Reject binary audio and tool directives."""
    budget, last = 4, monotonic()
    while True:
        event = await socket.receive()
        if event["type"] == "websocket.disconnect":
            return
        raw = event.get("text")
        now = monotonic()
        if not raw or len(raw) > 5000:
            raise ValueError("Invalid chat frame")
        msg = json.loads(raw)
        typing = isinstance(msg, dict) and len(msg) == 1 and msg.get("typing") is True
        budget = min(4, budget + now - last) - (.25 if typing else 1)
        last = now
        if budget < 0:
            raise ValueError("Too many chat frames")
        if typing and activity is not None:
            activity.touch()
            continue
        if not isinstance(msg, dict) or set(msg) != {"text", "replyTo"}:
            raise ValueError("Invalid chat input")
        text, reply = msg["text"], msg["replyTo"]
        if (not isinstance(text, str) or not text.strip() or len(text) > 1000
                or not isinstance(reply, str) or len(reply) > 256):
            raise ValueError("Invalid chat message")
        emit({"type": "transcript", "role": "user", "text": text.strip()})
        await agent.send_text(text.strip(), reply)


def _queue_packet(packets, msg):
    if isinstance(msg, dict) and msg.get("type") == "clear":
        # A slow socket may still have the interrupted reply in its send queue.
        # Keep transcripts and receipts in order and discard only obsolete PCM.
        for _ in range(packets.qsize()):
            queued = packets.get_nowait()
            if not isinstance(queued, bytes):
                packets.put_nowait(queued)
    packets.put_nowait(msg)


async def bridge(socket, factory, *, allow_writes=False, limit=270, text_only=False,
                 language="en", resume_question=None, save_question=None):
    """One bounded, private session per connection. Never log messages or raw errors."""
    mic = None if text_only else Microphone()
    packets = asyncio.Queue(maxsize=100)
    stopped = asyncio.Event()
    error = None
    session = agent = None
    tasks = set()
    activity = Activity()
    paused = False

    def emit(msg):
        if stopped.is_set():
            return
        if isinstance(msg, bytes) or msg.get("type") == "transcript":
            activity.touch()
        try:
            _queue_packet(packets, msg)
        except asyncio.QueueFull:
            fail("Die Verbindung ist zu langsam. Bitte ruf erneut an.")

    def fail(reason):
        nonlocal error
        error = reason
        stopped.set()

    async def tool(event):
        activity.tool(event)
        msg = {"type": "tool", "name": event["name"], "status": event["status"],
               "text": event["message"]}
        if "outcome" in event:
            msg["outcome"] = event["outcome"]
        emit(msg)
        if text_only and event.get("notice"):
            emit({"type": "transcript", "role": "assistant", "interim": True, "text": event["notice"]})

    speaker = None if text_only else Speaker(emit)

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
            emit({"type": "transcript", "role": "assistant", "text": item.text_content,
                  "id": item.id})

    def user(event):
        if event.is_final and event.transcript:
            if getattr(agent, "slow_repeats", False):
                speaker.pacing.request(event.transcript)
            emit({"type": "transcript", "role": "user", "text": event.transcript})

    def provider_error(event):
        if not getattr(event.error, "recoverable", False):
            fail("Der Sprachdienst ist gerade nicht verfügbar. Bitte versuche es erneut.")

    try:
        # English is the default. Only an explicit German selection changes the opening.
        chosen = {"language": "de"} if language == "de" else {}
        if resume_question is not None:
            chosen["resume_question"] = resume_question
        if text_only:
            session, agent = factory(allow_writes=allow_writes, on_tool=tool, text_only=True,
                                     **chosen)
        else:
            session, agent = factory(allow_writes=allow_writes, on_tool=tool, **chosen)
            session.input.audio = mic
            session.output.audio = speaker
            session.on("user_input_transcribed", user)
            session.on("user_state_changed", activity.voice_state)
        session.on("conversation_item_added", conversation)
        session.on("agent_state_changed", lambda e: emit({"type": "state", "state": e.new_state}))
        session.on("close", lambda _: stopped.set())
        session.on("error", provider_error)
        agent.set_deadline(monotonic() + limit)
        async with asyncio.timeout(limit):
            # The browser can close while the provider is connecting.
            ready = asyncio.Event()

            async def read():
                if mic is not None:
                    return await mic.read(socket, activity)
                await ready.wait()
                await read_chat(socket, agent, emit, activity)

            reader = asyncio.create_task(read())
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
                    welcome = getattr(agent, "welcome", "")
                    if text_only and isinstance(welcome, str) and welcome:
                        # Shown before the first message, so no turn is spent on it.
                        emit({"type": "transcript", "role": "assistant", "text": welcome})
                    ready.set()
                    writer = asyncio.create_task(write())
                    activity.touch()
                    idle = asyncio.create_task(activity.wait())
                    tasks.update([writer, idle])
                    done, _ = await asyncio.wait([reader, writer, closed, idle],
                                                 return_when=asyncio.FIRST_COMPLETED)
                    paused = idle in done and not stopped.is_set() and reader not in done
            for task in done:
                task.result()
    except TimeoutError:
        fail("Das Zeitlimit des Gesprächs ist erreicht.")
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
                    ending = {"type": "idle" if paused else "end"}
                    if error:
                        ending = {"type": "error", "message": error}
                    elif paused and save_question and agent.resume_question:
                        ending["questionId"] = save_question(agent.resume_question)
                    await socket.send_json(ending)
        if speaker is not None:
            speaker.clear_buffer()
        for resource in (session, agent):
            if resource is not None:
                try:
                    async with asyncio.timeout(5):
                        await resource.aclose()
                except Exception as exc:
                    log.warning("Hotline cleanup (%s)", type(exc).__name__)
