"""One native job can answer current public route and baggage questions only."""

import asyncio
import time

from core.goals import Coordinator, reduce
from domains.spreeair import service

TOPICS = {"Hamburg", "Berlin", "bags"}
SUPERSEDED = "Superseded. Do not speak this result."


class JobState:
    """The standalone worker keeps no transcripts and ends with the job."""

    def __init__(self):
        self.state = {}

    def read(self, thread):
        return self.state

    def apply(self, thread, event):
        self.state.update(reduce(dict(self.state, event=event)))
        return self.state


class PublicLookup:
    def __init__(
        self,
        current,
        *,
        goals=None,
        reason=None,
        emit=None,
        activity=None,
        language=None,
    ):
        self.current = current
        self.goals = goals or Coordinator(JobState(), "job")
        self.reason = reason
        self.emit = emit
        self.activity = activity
        self.language = language
        self.pending = set()

    def receive(self, kind, value):
        if kind != "caller" or not self.current():
            return
        for target in service.intent(value):
            if target in TOPICS:
                self.goals.ask("bags" if target == "bags" else "route", target)

    async def lookup(self, topic):
        if not self.current() or topic not in TOPICS:
            raise PermissionError()
        key = "bags" if topic == "bags" else "route"
        prior = self.goals.read().get("goals", {}).get(key)
        if not prior or prior["target"] != topic:
            return SUPERSEDED
        if prior["status"] != "open":
            return "Already answered. Do not repeat."
        rev = prior["revision"]
        token = key, rev
        if token in self.pending:
            return "Already in progress. Do not repeat."
        self.pending.add(token)
        start = time.monotonic()
        try:
            if self.activity:
                self.activity(token, True)
            if self.emit:
                self.emit("lookup", topic)
            result = None
            if self.reason:
                async with asyncio.timeout(6):
                    result = await self.reason(key, topic, rev)
            if not self.current() or not self.goals.admit(
                key, rev, "open", time.monotonic(), start + 6
            ):
                return SUPERSEDED
            if self.emit and result is not None:
                self.emit(
                    "result",
                    {
                        "target": topic,
                        "choice": result.choice,
                        "conflicts": result.conflicts,
                        "evidence": result.evidence,
                        "ms": round(1000 * (time.monotonic() - start)),
                    },
                )
            if not self.current() or not self.goals.admit(
                key, rev, "ready", time.monotonic(), start + 6
            ):
                return SUPERSEDED
            return service.answer(topic, self.language() if self.language else "en")
        finally:
            self.pending.discard(token)
            if self.activity:
                self.activity(token, False)
