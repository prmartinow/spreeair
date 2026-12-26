"""One private Opal call. No partner write socket or agent credentials."""

import asyncio
import re
import time

import httpx
from spreeair.consent import asks_about, clear_consent

from adapters.desk import VoiceDesk
from adapters.public import SUPERSEDED
from domains.spreeair.assistance import preferences, service_request
from domains.spreeair.cases import selection

SOCKET = "/voice-desk/desk.sock"
CANCEL = "Offer cancelled. Nothing submitted. Ask for the flight again for a new offer."
UNKNOWN = "Outcome unknown. Do not retry. Check Status in chat."


class SpokenDesk(VoiceDesk):
    def __init__(self, current, *, language, sids):
        super().__init__(current, language=language)
        self.sids = sids
        self.context = self.recall
        self.signals = set()
        self.quiet = False
        self.talking = False
        self.request = self.offer = self.render = self.inflight = None
        self.ready_at = None
        self.started = None
        self.answer_turn = False

    async def recall(self, role, changes):
        return await self.exchange(
            {"role": role, "number": "context", "changes": changes}
        )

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
        for task in self.signals:
            task.cancel()
        self.invalidate()
        super().release()

    def receive(self, kind, value):
        if not self.current():
            self.invalidate()
            return
        if kind == "audio_state":
            self.talking = value == "speaking"
        elif kind == "quiet" and not (
            self.pending or self.inflight or self.talking or self.offer
        ):
            self.quiet = True
            self.signal("quiet")
        elif kind == "speech_start":
            if not self.ready_at and (self.talking or self.quiet or self.offer):
                self.signal("interrupt" if not self.quiet else "resume")
            self.quiet = False
            self.revision += 1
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
            super().receive(kind, value)
            if offer and self.claim and self.record:
                self.request = {"cancel": offer["id"]}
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
            timeout=15,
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
        if self.inflight or self.offer:
            return SUPERSEDED
        if self.request is None:
            return await super().options()
        data, self.request = self.request, None
        if not self.claim or not self.record:
            return CANCEL
        rev = self.revision
        task = self.inflight = asyncio.create_task(self.exchange(data))
        try:
            result = await task
            if rev != self.revision or not self.current() or task is not self.inflight:
                return SUPERSEDED
            if "question" in result and "number" in data:
                result["action"] = (
                    "rueckruf" if data["number"] == "callback" else "umbuchung"
                )
                self.offer = result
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
