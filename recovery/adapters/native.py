"""One native speech model owns a read-only room. No text-to-speech fallback."""

import asyncio
import time
from typing import Literal

import aiohttp
from livekit.agents import Agent, AgentSession, APIConnectOptions, function_tool
from livekit.agents.voice.room_io import AudioInputOptions, RoomOptions

PHONIC = "phonic_v1_1"
OPAL = "opal-v3.0-preview"
GPT = "gpt-live-1.2"
ASTRA = "gpt-6.3-astra"
GEMINI = "gemini-live-duplex-1"


class OneConnection:
    """One HTTP upgrade per attempt. An independent egress cap is still required."""

    def __init__(self, deadline, *, current=None, target=None):
        self.current = current
        self.target = target
        self.deadline = deadline
        self.attempts = 0
        self.accepted = 0
        trace = aiohttp.TraceConfig()
        trace.on_request_redirect.append(self.deny)
        self.client = aiohttp.ClientSession(
            trace_configs=[trace], middlewares=[self.before_send], trust_env=False
        )

    async def before_send(self, request, handler):
        # aiohttp can retry an upgrade after the request-start event ran once.
        # Middleware executes inside its retry loop, before each actual send.
        await self.claim(request)
        return await handler(request)

    async def deny(self, *args):
        raise PermissionError("transport change denied")

    async def claim(self, params):
        self.attempts += 1
        if (
            self.attempts != 1
            or time.monotonic() >= self.deadline
            or params.method != "GET"
            or (self.current is not None and not self.current())
            or (self.target is not None and str(params.url) != self.target)
        ):
            raise PermissionError("attempt closed")
        self.accepted += 1


def model_for(model, key, http, *, fixture=None, opal=None, observe=None):
    if not key:
        raise ValueError("missing worker credential")
    options = {
        "api_key": key,
        "http_session": http,
        "conn_options": APIConnectOptions(max_retry=0),
    }
    if fixture is not None:
        if key != "offline" or type(fixture) != int or not 1 <= fixture <= 65535:
            raise ValueError("invalid loopback fixture")
        options["base_url"] = f"http://127.0.0.1:{fixture}/v1"
    if model == PHONIC and fixture is not None:
        # Plugin creates its own reconnecting transport. Only the isolated test
        # can substitute a loopback SDK endpoint. Keep external selection closed.
        from livekit.plugins.phonic.realtime.realtime_model import RealtimeModel

        return RealtimeModel(
            api_key=key,
            phonic_model=PHONIC,
            generate_welcome_message=False,
            generate_no_input_poke_text=False,
            conn_options=APIConnectOptions(max_retry=0),
        )
    if model == OPAL:
        import re

        from deepslate.livekit import HostedTtsConfig, HostedTtsMode, RealtimeModel

        if (
            not opal
            or len(opal) != 3
            or not all(re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", v) for v in opal)
        ):
            raise ValueError("explicit vendor, organization and hosted voice required")
        vendor, organization, voice = opal
        if fixture is None:
            options["base_url"] = "https://app.deepslate.eu"
        options.pop("conn_options")
        return RealtimeModel(
            **options,
            model=OPAL,
            vendor_id=vendor,
            organization_id=organization,
            tts_config=HostedTtsConfig(voice_id=voice, mode=HostedTtsMode.HIGH_QUALITY),
            max_retries=0,
        )
    if model == GPT:
        from livekit.plugins.openai.realtime.gpt_live_model import GPTLiveModel

        if fixture is None:
            options["base_url"] = "https://api.openai.com/v1"

        class ObservedModel(GPTLiveModel):
            def session(self):
                live = super().session()
                live.on("openai_server_event_received", observe)
                return live

        factory = ObservedModel if observe else GPTLiveModel
        return factory(
            **options,
            model=GPT,
            voice="marin",
            max_session_duration=None,
            delegation_recovery=False,
            resend_unheard_results=False,
            delegation="responses",
            responses_options={
                "model": ASTRA,
                "reasoning": {"effort": "high"},
                "parallel_tool_calls": False,
                "max_output_tokens": 512,
            },
        )
    if model == GEMINI:
        from livekit.plugins.google.realtime.live_duplex import GeminiLiveDuplexModel

        if fixture is not None:
            options["base_url"] = f"ws://127.0.0.1:{fixture}/interactions/live"
        return GeminiLiveDuplexModel(**options, model=GEMINI, voice="Kore")
    raise ValueError("unqualified model")


class ReadOnlyAgent(Agent):
    def __init__(self, current, lookup, lang, extra=""):
        self.current = current
        self.lookup = lookup
        super().__init__(
            instructions=(
                "You are the SpreeAir fictional strike hotline. Answer in "
                + ("German" if lang == "de" else "English")
                + ". Stay silent until addressed. Use public_lookup for routes and bags. "
                "Never invent fares or inventory, collect private information, change a booking, "
                "claim confirmation, or answer for a previous destination. Retain independent questions. "
                "Give the useful answer once, without progress messages. No greeting on reconnect."
                + extra
            )
        )

    @function_tool
    async def public_lookup(self, topic: Literal["Berlin", "Hamburg", "bags"]):
        """Check one public destination or baggage question. No passenger access."""
        if not self.current() or topic not in ("Berlin", "Hamburg", "bags"):
            raise PermissionError()
        result = await self.lookup(topic)
        if not self.current():
            raise PermissionError()
        return result


class PreviewAgent(ReadOnlyAgent):
    def __init__(self, current, lookup, lang, options, spoken=False):
        self.options = options
        super().__init__(
            current,
            lookup,
            lang,
            " This is a fictional role play. For booking or replacement advice, call booking_options "
            "on the first question and after each identification answer. Ask only for the missing fictional "
            "details from the Passengers tab. Never guess or suggest an identity. Never request real data. "
            "Use only tool results. Explain connection risks and recommend the best option briefly. "
            "Answer baggage separately. When comparing flights, use adjusted local times, honor hard limits, and ask before widening them. Never infer that a connection works from departure alone. "
            + (
                " Call booking_options for a specialist, a callback request, callback status, resuming a case, "
                "a booking status, day or departure preference. Use 'departure before HH:MM' or 'Abflug vor HH:MM' for Berlin time. Never promise arrival or baggage allowance. For a handoff ask the caller to say Callback or Rückruf. "
                "Never collect contact details, promise a time or claim a live transfer. Only fictional callbacks. "
                "If interrupted stop speaking, follow the correction, and obtain a fresh offer before a change. "
                "Use the caller's language, short answers unless asked for detail, no recap after a pause. "
                "For a fictional change ask the caller to say Rebook SPR and the replacement number "
                "or Umbuchen auf SPR and the number. Call booking_options for each request and "
                "again after every answer including yes or no. Read the returned question verbatim, "
                "alone and in full. Only report confirmation if the tool returns a confirmed receipt. "
                "Never infer consent or claim to have changed anything yourself."
                if spoken
                else " Do not offer to execute actions."
            ),
        )

    @function_tool
    async def booking_options(self):
        """Check fictional booking and alternatives using only details spoken by this caller."""
        if not self.current():
            raise PermissionError()
        result = await self.options()
        if not self.current():
            raise PermissionError()
        return result


class NativeSession:
    def __init__(self, deadline, current, emit):
        self.deadline = deadline
        self.current = current
        self.emit = emit
        self.session = None
        self.boundary = None
        self.closed = False
        self.watchdog = None

    def valid(self):
        return not self.closed and time.monotonic() < self.deadline and self.current()

    async def start(
        self,
        room,
        participant,
        model,
        key,
        lookup,
        lang,
        *,
        fixture=None,
        opal=None,
        observe=None,
        session_host=True,
        booking=None,
        spoken=False,
    ):
        if (
            self.boundary
            or not participant
            or not self.valid()
            or lang not in ("en", "de")
        ):
            raise PermissionError()
        target = None
        if model == OPAL and fixture is None:
            vendor, organization, _ = opal
            target = (
                f"wss://app.deepslate.eu/api/v1/vendors/{vendor}/"
                f"organizations/{organization}/realtime/{OPAL}"
            )
        self.boundary = OneConnection(self.deadline, current=self.valid, target=target)
        self.watchdog = asyncio.create_task(self._expire())
        try:
            self.model = model_for(
                model,
                key,
                self.boundary.client,
                fixture=fixture,
                opal=opal,
                observe=observe,
            )
            self.session = AgentSession(
                llm=self.model, user_away_timeout=10 if spoken else 15
            )
            self.spoken = spoken
            if spoken:
                self.session.on("user_state_changed", self._speech)
            self.session.on("conversation_item_added", self._item)
            self.session.on("agent_state_changed", self._state)
            await self.session.start(
                agent=PreviewAgent(self.valid, lookup, lang, booking, spoken)
                if booking
                else ReadOnlyAgent(self.valid, lookup, lang),
                room=room,
                record=False,
                session_host=session_host and observe is None,
                room_options=RoomOptions(
                    participant_identity=participant,
                    close_on_disconnect=False,
                    audio_input=AudioInputOptions(pre_connect_audio=False),
                    text_input=False,
                    text_output=False,
                ),
            )
            if not self.valid():
                raise PermissionError()
        except BaseException:
            await self.close()
            raise

    def _speech(self, ev):
        if self.valid() and ev.new_state == "speaking":
            self.emit("speech_start", None)
        elif self.valid() and ev.new_state == "away":
            self.emit("quiet", None)
        elif (
            self.valid() and ev.new_state == "listening" and ev.old_state == "speaking"
        ):
            self.emit("audio_state", "caller_end")

    def _item(self, ev):
        if (
            self.valid()
            and getattr(ev.item, "role", None) in ("assistant", "user")
            and (ev.item.text_content or self.spoken)
        ):
            if self.spoken:
                if ev.item.role == "user":
                    self.emit(
                        "started_at", (ev.item.metrics or {}).get("started_speaking_at")
                    )
                elif ev.item.interrupted or not ev.item.text_content:
                    self.emit("assistant", "")
                    return
            self.emit(
                "caller" if ev.item.role == "user" else "assistant",
                ""
                if self.spoken and len(ev.item.text_content or "") > 1000
                else (ev.item.text_content or "")[:1000],
            )

    def _state(self, ev):
        if self.valid():
            self.emit("audio_state", ev.new_state)

    async def _expire(self):
        await asyncio.sleep(max(0, self.deadline - time.monotonic()))
        await self.boundary.client.close()
        await self.close()

    async def close(self):
        if self.closed:
            return
        self.closed = True
        if self.watchdog and self.watchdog is not asyncio.current_task():
            self.watchdog.cancel()
        try:
            if self.session:
                async with asyncio.timeout(2):
                    await self.session.aclose()
        finally:
            if self.boundary:
                await self.boundary.client.close()
            if self.session:
                await self.model.aclose()
