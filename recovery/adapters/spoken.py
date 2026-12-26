"""One private Opal call. No partner write socket or agent credentials."""

import asyncio
import re
import time

import httpx
from spreeair.consent import asks_about, clear_consent

from adapters.desk import VoiceDesk
from adapters.public import SUPERSEDED
from domains.spreeair.cases import selection

SOCKET = "/voice-desk/desk.sock"
CANCEL = "Offer cancelled. Nothing submitted. Ask for the flight again for a new offer."
UNKNOWN = "Outcome unknown. Do not retry. Check Status in chat."


class SpokenDesk(VoiceDesk):
    def __init__(self, current, *, language, sids):
        super().__init__(current, language=language)
        self.sids = sids
        self.request = self.offer = self.render = self.inflight = None
        self.ready_at = None
        self.started = None
        self.answer_turn = False

    def invalidate(self):
        for task in (self.render, self.inflight):
            if task and not task.done():
                task.cancel()
        self.render = self.inflight = self.request = self.offer = self.ready_at = None

    def release(self):
        self.invalidate()
        super().release()

    def receive(self, kind, value):
        if not self.current():
            self.invalidate()
            return
        if kind == "speech_start":
            # Never accept a transcript that began during preflight or playback.
            if not self.ready_at or self.answer_turn:
                self.invalidate()
            self.answer_turn = bool(self.ready_at)
            self.started = None
        elif kind == "started_at":
            self.started = value if self.answer_turn else None
        elif kind == "assistant" and self.offer:
            if self.render or not asks_about(
                "umbuchung", value, self.offer["question"]
            ):
                self.invalidate()
                return
            self.render = asyncio.create_task(self.played(self.offer))
        elif kind == "caller":
            offer, ready, started = self.offer, self.ready_at, self.started
            self.started = None
            self.answer_turn = False
            self.invalidate()
            number = selection(value)
            if self.claim and self.record and number:
                self.revision += 1
                self.request = {"role": self.record.subject, "number": number}
                return
            super().receive(kind, value)
            if offer and self.claim and self.record:
                self.request = {"cancel": offer["id"]}
                if (
                    ready
                    and started
                    and ready < started <= time.time()
                    and clear_consent(value, "umbuchung")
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
