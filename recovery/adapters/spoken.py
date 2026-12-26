"""One private Opal call. No partner write socket or agent credentials."""

import asyncio
import re
import time

import httpx
from spreeair.consent import asks_about, clear_consent

from adapters.desk import VoiceDesk
from adapters.public import SUPERSEDED
from domains.spreeair.assistance import baggage_only, preferences, service_request
from domains.spreeair.cases import selection
from domains.spreeair.service import phrase

SOCKET = "/voice-desk/desk.sock"
CANCEL = "Offer cancelled. Nothing submitted. Ask for the flight again for a new offer."
UNKNOWN = "Outcome unknown. Do not retry. Check Status in chat."


class SpokenDesk(VoiceDesk):
    def __init__(self, current, *, language, sids):
        super().__init__(current, language=language)
        self.sids = sids
        self.context = self.recall
        self.plan = self.request_plan
        self.planner = None
        self.guidance = ""
        self.offer_until = 0
        self.turn_pending = False
        self.signals = set()
        self.quiet = False
        self.talking = False
        self.request = self.offer = self.render = self.inflight = None
        self.ready_at = None
        self.started = None
        self.answer_turn = False
        self.session = self.investigation = self.nudge = self.delivery = None
        self.buffer = asyncio.Queue(maxsize=24)
        self.replied = asyncio.Event()
        self.consumed = False
        self.suggestion = None

    def event(self, kind, value):
        if self.session is None or not value or self.buffer.full():
            return
        if kind in ("caller", "assistant"):
            if re.search(
                r"\b(?:password|passwort|passcode|zugangscode|api key|bearer)\b",
                value,
                re.IGNORECASE,
            ):
                value = "[…]"
            value = re.sub(r"\S+@\S+|(?:\d[ ()+-]*){8,}", "[…]", value)
        self.buffer.put_nowait({"event": kind, "value": value[:1200]})
        if not self.delivery or self.delivery.done():
            self.delivery = asyncio.create_task(self.deliver())

    async def deliver(self):
        while self.current() and not self.buffer.empty():
            item = self.buffer.get_nowait()
            try:
                async with asyncio.timeout(1):
                    await self.exchange(item)
            except (TimeoutError, httpx.HTTPError, ValueError, OSError):
                pass  # The private inspector is best effort. Never replay a turn.

    def reset_idle(self):
        if reset := getattr(self.session, "reset_away_timer", None):
            reset()

    def request_plan(self, summary, inventory):
        if (
            "planning_version" not in summary
            or not self.claim
            or not self.session
            or self.turn_pending
        ):
            return
        if self.planner:
            self.planner.cancel()
        self.planner = asyncio.create_task(
            self.guide(summary["planning_version"], inventory, self.revision)
        )

    async def guide(self, version, inventory, rev):
        try:
            result = await self.exchange({"plan": inventory, "version": version})
            if (
                self.current()
                and self.claim
                and rev == self.revision
                and not self.turn_pending
                and not (self.request or self.offer or self.inflight)
                and result.get("guidance")
            ):
                # The web process returns locally rendered, validated action labels only.
                self.guidance = result["guidance"]
                self.reset_idle()
                async with asyncio.timeout(8):
                    await self.replied.wait()
                    if self.nudge:
                        await asyncio.shield(self.nudge)
                    await self.session.wait_for_idle()
                    if (
                        self.guidance
                        and self.current()
                        and self.claim
                        and rev == self.revision
                        and not (
                            self.turn_pending
                            or self.quiet
                            or self.talking
                            or self.offer
                            or self.inflight
                            or self.request
                        )
                        and self.session.user_state
                        == self.session.agent_state
                        == "listening"
                        and self.session.current_speech is None
                    ):
                        text, self.guidance = self.guidance, ""
                        self.suggestion = self.session.say(
                            text, allow_interruptions=True
                        )
                        self.event("suggestion", text)
        except (TimeoutError, RuntimeError, httpx.HTTPError, ValueError, OSError):
            pass

    def supersede(self, *, retain_read=False):
        for task in (
            None if retain_read else self.investigation,
            self.nudge,
            self.planner,
        ):
            if task and not task.done():
                task.cancel()
        if not retain_read:
            self.investigation = None
        self.planner = self.nudge = None
        self.guidance = ""
        self.replied.clear()
        if self.suggestion and not self.suggestion.done():
            self.suggestion.interrupt()
        self.suggestion = None

    async def investigate(self, revision):
        start = time.monotonic()
        result = await super().options()
        if self.current() and revision == self.revision and result != SUPERSEDED:
            self.event(
                "latency",
                f"booking_options · {round((time.monotonic() - start) * 1000)} ms",
            )
            self.reset_idle()
            if not self.turn_pending:
                self.event("result", result)
            if (
                self.claim
                and self.record
                and not self.consumed
                and not self.turn_pending
            ):
                self.nudge = asyncio.create_task(self.follow_up(revision, result))
        return result

    async def follow_up(self, revision, result):
        # Give Opal's own tool reply precedence. Never manufacture a user turn.
        try:
            async with asyncio.timeout(8):
                await self.replied.wait()
                await self.session.wait_for_idle()
                if (
                    self.current()
                    and revision == self.revision
                    and not self.turn_pending
                    and not self.consumed
                    and not (
                        self.request
                        or self.offer
                        or self.inflight
                        or self.quiet
                        or self.talking
                    )
                    and self.session.user_state
                    == self.session.agent_state
                    == "listening"
                    and self.session.current_speech is None
                ):
                    self.consumed = True
                    self.event("suggestion", result)
                    self.suggestion = self.session.say(result, allow_interruptions=True)
        except (TimeoutError, RuntimeError):
            return

    async def lookup(self, topic):
        start = time.monotonic()
        result = await super().lookup(topic)
        if self.current() and result != SUPERSEDED:
            self.event(
                "lookup",
                f"public_lookup · {round((time.monotonic() - start) * 1000)} ms · {result}",
            )
        return result

    async def recall(self, role, changes):
        revision = self.revision
        reply = await self.exchange(
            {"role": role, "number": "context", "changes": changes}
        )
        if (
            self.current()
            and self.claim
            and self.record
            and self.revision == revision
            and reply.get("state") == "context"
        ):
            goals = reply["goals"]
            self.event(
                "goals",
                " · ".join(
                    [self.record.destination]
                    + [
                        key if value is True else f"{key} {value}"
                        for key, value in goals.items()
                    ]
                ),
            )
            prior = reply.get("question")
            hint = (
                phrase(
                    self.language(),
                    f"Previous enquiry {prior} · check again",
                    f"Frühere Anfrage {prior} · erneut prüfen",
                )
                if prior
                else ""
            )
            history = " ".join(filter(None, [reply.get("resume"), hint]))
            self.event(
                "case",
                self.record.original
                + " · "
                + (
                    history
                    or phrase(
                        self.language(), "No prior requests", "Keine früheren Anfragen"
                    )
                ),
            )
        return reply

    def invalidate(self):
        for task in (self.render, self.inflight):
            if task and not task.done():
                task.cancel()
        self.render = self.inflight = self.request = self.offer = self.ready_at = None

    def signal(self, name):
        async def send():
            try:
                async with asyncio.timeout(1):
                    await self.exchange({"signal": name})
            except (TimeoutError, httpx.HTTPError, ValueError, OSError):
                pass  # Browser feedback is advisory and never grants approval.

        task = asyncio.create_task(send())
        self.signals.add(task)
        task.add_done_callback(self.signals.discard)

    def release(self):
        self.supersede()
        if self.delivery:
            self.delivery.cancel()
        while not self.buffer.empty():
            self.buffer.get_nowait()
        for task in self.signals:
            task.cancel()
        self.invalidate()
        super().release()

    def receive(self, kind, value):
        if not self.current():
            self.invalidate()
            return
        if kind in ("caller", "assistant") and value:
            self.event(kind, value)
            if kind == "assistant":
                self.replied.set()
        if kind == "audio_state":
            self.talking = value == "speaking"
            if value in ("speaking", "listening", "caller_end"):
                self.event("audio", value)
        elif kind == "quiet":
            self.reset_idle()
            if self.offer and self.offer_until and time.monotonic() >= self.offer_until:
                self.invalidate()
            busy = any(
                task and not task.done()
                for task in (
                    self.render,
                    self.inflight,
                    self.investigation,
                    self.planner,
                    self.nudge,
                )
            )
            if not (
                busy
                or self.pending
                or self.talking
                or self.offer
                or getattr(self.session, "agent_state", "listening") != "listening"
                or getattr(self.session, "current_speech", None)
            ):
                self.request = None
                self.quiet = True
                self.signal("quiet")
        elif kind == "speech_start":
            self.event("audio", "speech")
            # Stop speech now. Retain the read until the next transcript
            # establishes whether it is an unrelated baggage question.
            self.turn_pending = True
            self.supersede(retain_read=True)
            if not self.ready_at and (self.talking or self.quiet or self.offer):
                self.signal("interrupt" if not self.quiet else "resume")
            self.quiet = False
            # Never accept a transcript that began during preflight or playback.
            if not self.ready_at or self.answer_turn:
                self.invalidate()
            self.answer_turn = bool(self.ready_at)
            self.started = None
        elif kind == "started_at":
            self.started = value if self.answer_turn else None
        elif kind == "assistant" and self.offer:
            if self.render or not asks_about(
                self.offer["action"], value, self.offer["question"]
            ):
                self.invalidate()
                return
            self.render = asyncio.create_task(self.played(self.offer))
        elif kind == "caller":
            offer, ready, started = self.offer, self.ready_at, self.started
            self.started = None
            self.answer_turn = False
            self.invalidate()
            self.turn_pending = False
            if (
                self.investigation
                and not offer
                and self.record
                and (not self.consumed or not self.investigation.done())
                and baggage_only(value)
            ):
                self.consumed = False
                self.changes["bags"] = True
                self.goals.ask("bags", "bags")
                if (
                    self.investigation.done()
                    and not self.investigation.cancelled()
                    and not self.investigation.exception()
                ):
                    result = self.investigation.result()
                    if self.claim and result != SUPERSEDED:
                        self.nudge = asyncio.create_task(
                            self.follow_up(self.revision, result)
                        )
                return
            if self.investigation and not self.investigation.done():
                self.event("stale", "booking_options")
            self.supersede()
            action = service_request(value)
            if self.claim and self.record and action:
                self.changes.update(preferences(value))
                self.revision += 1
                self.request = {
                    "role": self.record.subject,
                    "number": "" if action == "status" else action,
                    "changes": dict(self.changes),
                }
                return
            number = selection(value)
            if self.claim and self.record and number:
                self.revision += 1
                self.request = {
                    "role": self.record.subject,
                    "number": number,
                    "changes": dict(self.changes),
                }
                return
            previous = self.record
            super().receive(kind, value)
            if (
                self.session
                and self.competition
                and self.record
                and not offer
                and (previous is None or preferences(value))
            ):
                self.supersede()
                self.consumed = False
                self.event("investigation", "booking_options")
                self.investigation = asyncio.create_task(
                    self.investigate(self.revision)
                )
            if offer and self.claim and self.record:
                decline = value.strip(" .!").casefold() in (
                    "no",
                    "nein",
                    "cancel",
                    "abbrechen",
                )
                self.request = {"decline" if decline else "cancel": offer["id"]}
                if (
                    ready
                    and started
                    and ready < started <= time.time()
                    and clear_consent(value, offer["action"])
                    and re.fullmatch(
                        r"(yes,? please|i confirm|ja,? bitte|ich bestätige)[.!]?",
                        value.strip(),
                        re.IGNORECASE,
                    )
                ):
                    self.request = {"answer": offer["id"], "text": value.strip()}

    async def exchange(self, data):
        async with httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds=SOCKET, retries=0),
            trust_env=False,
            timeout=17 if "plan" in data else 15,
        ) as client:
            response = await client.post(
                "http://localhost/turn",
                json={"sids": self.sids, "lang": self.language(), **data},
            )
            response.raise_for_status()
            return response.json()

    async def played(self, offer):
        try:
            result = await self.exchange({"spoken": offer["id"]})
            if result.get("rendered") and self.current() and self.offer is offer:
                self.ready_at = time.time()
        except (httpx.HTTPError, ValueError, OSError):
            pass

    async def options(self):
        if not self.current():
            raise PermissionError()
        if self.turn_pending or self.inflight or self.offer:
            return SUPERSEDED
        if self.request is None:
            if self.investigation:
                self.consumed = True
                task = self.investigation
                result = await asyncio.shield(task)
                if not self.consumed:
                    return SUPERSEDED
                if (
                    not self.current()
                    or self.turn_pending
                    or self.investigation is not task
                ):
                    return SUPERSEDED
                guidance, self.guidance = self.guidance, ""
                return result + (" " + guidance if guidance else "")
            start = time.monotonic()
            result = await super().options()
            if self.current() and result != SUPERSEDED:
                self.event(
                    "lookup",
                    f"booking_options · {round((time.monotonic() - start) * 1000)} ms · {result}",
                )
            return result
        data, self.request = self.request, None
        if not self.claim or not self.record:
            return CANCEL
        rev = self.revision
        start = time.monotonic()
        self.event("investigation", "confirmation" if "answer" in data else "desk")
        task = self.inflight = asyncio.create_task(self.exchange(data))
        try:
            result = await task
            if rev != self.revision or not self.current() or task is not self.inflight:
                return SUPERSEDED
            self.event(
                "latency", f"desk · {round((time.monotonic() - start) * 1000)} ms"
            )
            if "question" in result and "number" in data:
                result["action"] = (
                    "rueckruf" if data["number"] == "callback" else "umbuchung"
                )
                self.offer = result
                self.offer_until = time.monotonic() + 35
                return (
                    "Say exactly this complete question, with no additions: "
                    + result["question"]
                )
            return result["message"]
        except (httpx.HTTPError, ValueError, KeyError, OSError):
            return UNKNOWN if "answer" in data else CANCEL
        finally:
            if self.inflight is task:
                self.inflight = None
