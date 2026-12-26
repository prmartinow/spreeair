"""One scheduling authority per call. Slow work is never awaited by input handlers."""

import asyncio
import secrets
import time

from adapters import journal
from adapters.graph import Graph, Summaries
from adapters.metrics import Intervals, Outbox
from adapters.reason import Request, durable
from app.adviser import Adviser, planning_enabled
from core.goals import Coordinator
from core.playout import Playout
from core.session import Denied, Idle, Sessions
from domains.spreeair import itinerary
from domains.spreeair import service as airline
from domains.spreeair.assistance import baggage_only, service_request
from domains.spreeair.cases import (
    ROLES,
    Challenge,
    competition_enabled,
    rebooking_enabled,
    selection,
)
from domains.spreeair.competition import Unavailable


class Runtime:
    def __init__(self, root, studio, *, native_factory=None):
        self.native_factory = native_factory
        self.root = root
        self.studio = studio
        self.receiver = itinerary.rehearsal()
        self.pages = Sessions(root / "pages")
        self.graph = Graph(root / "goals")
        self.cases = Summaries(root / "cases")
        self.active = {}
        self.outbox = Outbox(root / "metrics")

    def directory(self):
        if competition_enabled():
            return [
                {
                    "name": r.name,
                    "year": r.year,
                    "city": r.city,
                    "flight": r.original,
                    "destination": r.destination,
                    "status": "exercise",
                    "history": [],
                }
                for r in ROLES
            ]
        rows = []
        for r in airline.PEOPLE:
            case = self.cases.read(r.case)
            receipt = journal.readback(self.root, r.case, persist=False)
            callback = journal.readback(self.root, r.case + "-callback", persist=False)
            rows.append(
                {
                    "name": r.name,
                    "year": r.year,
                    "city": r.city,
                    "flight": r.original,
                    "destination": r.destination,
                    "status": receipt["state"] if receipt else "stranded",
                    "history": case["history"],
                    "callback": callback and callback["state"],
                    "callback_at": callback["terms"].get("slot")
                    if callback and callback["state"] == "confirmed"
                    else None,
                }
            )
        return rows

    def open(self, call, mode, lang):
        c = self.pages.start(call.page, call.generation)
        self.pages.remember(c, mode, 300)
        self.active[c.page] = Interaction(self, c, mode, lang)
        return self.active[c.page]

    def recover(self, call, lang):
        if call.page in self.active:
            raise Denied()
        new, mode, remaining, paused = self.pages.recover(call)
        x = Interaction(self, new, mode, lang)
        x.expires = x.started + remaining
        x.reverify = bool(new.subject)
        x.idle.paused = paused
        self.active[new.page] = x
        if not x.reverify and not paused and not x.native:
            x.restart_lookups()
        return x


class Interaction:
    def __init__(self, app, call, mode, lang):
        self.app = app
        self.call = call
        self.mode = mode
        self.native = mode == "voice" and app.native_factory is not None
        self.lang = lang
        self.adviser = Adviser()
        self.goals = Coordinator(app.graph, call.thread)
        self.speaking_goal = None
        self.idle = Idle()
        self.usage = Intervals(app.outbox)
        self.events = []
        self.record = None
        self.challenge = Challenge()
        self.lookup_lock = asyncio.Lock()
        self.checked_option = None
        self.last_outcome = None
        self.reverify = False
        self.offer = None
        self.jobs = set()
        self.voice = None
        self.speaker = asyncio.Lock()
        self.playout = Playout()
        self.serial = 0
        self.started = time.monotonic()
        self.expires = self.started + 300
        self.rev = 0
        self.closed = False
        self.more = False
        self.history = []
        self.scope = None
        self.sequence = 0
        self.delivery = None
        self.decision = None
        self.change = None
        self.desk = None
        if mode == "chat" and competition_enabled():
            from adapters.desk import VoiceDesk

            self.desk = VoiceDesk(
                lambda: (
                    not self.closed
                    and not self.idle.paused
                    and time.monotonic() < self.expires
                ),
                language=lambda: self.lang,
            )

            if rebooking_enabled():
                from app import rebooking

                async def context(role, changes):
                    version = self.adviser.version
                    result = await rebooking.ask(
                        self.call.thread,
                        self.lang,
                        role=role,
                        number="context",
                        changes=changes,
                    )

                    if self.desk.current() and version == self.adviser.version:
                        if planning_enabled(self.adviser.model):
                            result["planning_version"] = version
                        else:
                            self.adviser.start(result, self.lang, version)
                    return result

                def plan(summary, inventory):
                    if "planning_version" in summary:
                        self.adviser.start(
                            summary,
                            self.lang,
                            summary["planning_version"],
                            inventory=inventory,
                        )

                self.desk.context = context
                self.desk.plan = plan

    def check(self):
        if self.closed or time.monotonic() >= self.expires:
            raise Denied()
        self.app.pages.check(self.call)

    def event(self, kind, value):
        self.check()
        self.sequence += 1
        self.events.append(
            {
                "id": self.sequence,
                "kind": kind,
                "value": value,
                "ms": round(1000 * (time.monotonic() - self.started)),
            }
        )
        self.events = self.events[-150:]

    def save(self, change=None, **extra):
        if not self.record:
            return
        self.check()
        s = self.goals.read()
        if change:
            self.history = (
                self.history + [{"at": int(time.time()), "change": change}]
            )[-20:]
        self.rev = self.app.cases.update(
            self.record.case,
            self.rev,
            history=self.history,
            goals=s.get("goals", {}),
            question=s.get("question", ""),
            **extra,
        )

    async def connect(self):
        self.check()
        self.app.pages.pause(self.call, False)
        self.idle.paused = False
        self.idle.activity("connect", True)
        try:
            if self.mode == "voice":
                if self.voice is None or self.voice.closed:
                    from adapters.voice import Voice

                    self.voice = (
                        self.app.native_factory(self)
                        if self.native
                        else Voice(self.app.studio, self.call.thread)
                    )
                    self.voice.activity = lambda: self.idle.activity("input", False)
                    await self.voice.start()
                    voice = self.voice

                    def joined(participant):
                        if (
                            self.voice is voice
                            and not voice.closed
                            and participant.identity == voice.identity
                        ):
                            self.usage.join(participant.sid)

                    def left(participant):
                        if participant.identity == voice.identity:
                            self.usage.leave(participant.sid)

                    voice.room.on("participant_connected", joined)
                    voice.room.on("participant_disconnected", left)
                self.check()
                return {**self.voice.ticket(), "native": self.native}
            return {}
        finally:
            self.idle.activity("connect", False)

    def restart_lookups(self):
        for goal in self.goals.read().get("goals", {}).values():
            if goal["status"] in ("open", "ready", "interrupt"):
                self.search(goal["target"])

    def remind(self):
        if self.native:
            return
        self.offer = None
        if not self.reverify and (key := self.goals.reminder(True)):
            self.spawn(
                self.say(
                    airline.answer(key, self.lang),
                    lambda: self.goals.read().get("question") == key,
                )
            )

    def spawn(self, job):
        task = asyncio.create_task(job)
        self.jobs.add(task)
        self.idle.activity(task, True)

        def done(t):
            self.jobs.discard(t)
            self.idle.activity(t, False)
            if (
                not t.cancelled()
                and t.exception()
                and not isinstance(t.exception(), Denied)
            ):
                try:
                    self.event("error", "unknown")
                except Denied:
                    pass

        task.add_done_callback(done)
        return task

    async def say(self, text, guard=None, goal=None):
        async with self.speaker:
            self.check()
            if self.idle.paused or (guard and not guard()):
                return
            self.serial += 1
            self.event("assistant", text)
            if not self.reverify:
                self.save()
            if self.voice and not self.voice.closed:
                speech = self.playout.begin()
                self.event("playback", "started")
                self.speaking_goal = goal
                try:
                    await self.voice.speak(text, self.lang)
                    if not await self.playout.finish(speech):
                        if goal and not self.closed:
                            self.goals.apply("interrupt", goal[0], revision=goal[1])
                            self.save()
                        self.event("playback", "unknown")
                finally:
                    self.playout.clear()
                    self.speaking_goal = None

    def observed_audio(self, speech):
        self.check()
        if self.playout.observe(speech):
            self.event("playback", "signal")

    def interrupt(self):
        self.playout.clear()
        self.offer = None
        self.serial += 1
        if self.voice and not self.voice.closed:
            if self.speaking_goal:
                key, rev = self.speaking_goal
                self.goals.apply("interrupt", key, revision=rev)
                self.save()
            self.voice.session.interrupt()
            self.event("interrupt", "unknown")

    def booking(self):
        """Only show the verified caller's current comparison, offer and last readback."""
        self.check()
        if self.reverify or not self.record or self.idle.paused:
            return None
        now = time.monotonic()
        option = self.checked_option
        offer = self.offer
        return {
            "original": self.record.original,
            "destination": self.record.destination,
            "flight": option[0] if option and now < option[1] else None,
            "offer": offer[0]["kind"]
            if offer and now < offer[1] and offer[2:] == (self.serial, self.lang)
            else None,
            "outcome": self.last_outcome,
        }

    def search(self, target, flight=None):
        key = "bags" if target == "bags" else "route"
        if key == "route":
            self.checked_option = None
        rev = self.goals.ask(key, target)
        self.event("lookup", target)
        if target == "alternatives":
            self.save()
            self.spawn(self.checked_flights(rev, flight))
            return
        self.save(target)
        self.spawn(self.work(key, target, rev))

    async def checked_flights(self, rev, flight):
        call, record = self.call, self.record
        until = min(self.expires, time.monotonic() + 6)

        def current():
            return (
                self.call == call
                and self.record is record
                and not self.reverify
                and not self.idle.paused
                and self.current_goal("route", rev)
                and time.monotonic() < until
            )

        def unmodified():
            return airline.allowed(record) and not journal.pending(
                self.app.root, record.case
            )

        if not current():
            return
        options = None
        if not record:
            code = "verify"
        elif not flight:
            code = "original"
        elif flight != record.original or not unmodified():
            code = "restricted"
        else:
            try:
                async with self.lookup_lock:
                    options = await itinerary.alternatives(
                        self.app.receiver, call, record, flight, until, current
                    )
            except Unavailable:
                code = "unavailable"
        if not current() or not self.goals.admit(
            "route", rev, "open", time.monotonic(), until
        ):
            return
        text = (
            itinerary.describe(record, options, self.lang)
            if options is not None
            else airline.answer(code, self.lang)
        )

        def publish():
            accepted = (
                self.record is record
                and self.call == call
                and not self.reverify
                and (options is None or unmodified())
                and self.goals.admit("route", rev, "ready", time.monotonic(), until)
            )

            if accepted and options:
                self.checked_option = (options[0]["number"], time.monotonic() + 30)
            return accepted

        await self.say(text, publish, ("route", rev))

    def current_goal(self, key, rev):
        self.check()
        g = self.goals.read().get("goals", {}).get(key)
        return g and g["revision"] == rev and g["status"] == "open"

    async def work(self, key, target, rev):
        start = time.monotonic()
        until = start + 20
        await asyncio.sleep({"Berlin": 4, "Hamburg": 1.5, "bags": 0.3}[target])
        if not self.current_goal(key, rev):
            self.event("stale", key)
            return
        advice = await durable(
            self.call.thread,
            Request(
                goal=key,
                target=target,
                revision=rev,
                preference="before connection, no alternate airport"
                if target == "Hamburg"
                else "direct",
            ),
        )
        self.check()

        def accept(status):
            return self.goals.admit(key, rev, status, time.monotonic(), until)

        if not accept("open"):
            self.event("stale", key)
            return
        self.event(
            "result",
            {
                "target": target,
                "evidence": advice.evidence,
                "choice": advice.choice,
                "conflicts": advice.conflicts,
                "ms": round(1000 * (time.monotonic() - start)),
            },
        )
        await self.say(
            airline.answer(advice.target, self.lang, self.more),
            lambda: accept("ready"),
            (key, rev),
        )

    def bind(self, text):
        if self.record:
            return "restricted"
        r = self.challenge.answer(text)
        if self.challenge.awaiting():
            return "city" if self.challenge.year else "details"
        if r is None or not airline.allowed(r):
            return "verify"
        if self.reverify:
            if (self.call.subject, self.call.case) != (r.subject, r.case):
                return "restricted"
            self.reverify = False
            self.record = r
            self.scope = r.case
            case = self.app.cases.read(r.case)
            self.rev = case["revision"]
            self.history = case["history"]
            self.restart_lookups()
            return self.goals.reminder(True) or "verified"
        try:
            self.call = self.app.pages.claim(self.call, r.subject, r.case)
        except Denied:
            return "restricted"
        self.record = r
        case = self.app.cases.read(r.case)
        self.rev = case["revision"]
        self.history = case["history"]
        self.scope = r.case
        if journal.pending(self.app.root, r.case + "-callback") and not journal.pending(
            self.app.root, r.case
        ):
            self.scope += "-callback"
        if case["question"]:
            self.goals.apply("question", case["question"])
        for key, goal in case["goals"].items():
            if goal["status"] != "sent" and key not in self.goals.read().get(
                "goals", {}
            ):
                self.search(goal["target"])
        self.event("verified", "verified")
        self.save()
        return "verified"

    def dialogue(self, text, seen):
        from app import rebooking

        lang = self.lang
        desk = self.desk
        self.delivery = None
        decision, self.decision = self.decision, None

        if self.change and not self.change.done():
            if desk.record and not decision and desk.pending and baggage_only(text):
                desk.changes["bags"] = True

                async def baggage():
                    await self.say(
                        await desk.lookup("bags"),
                        guard=lambda: desk.current() and self.lang == lang,
                    )

                self.spawn(baggage())
                return
            self.change.cancel()
        number = selection(text) if rebooking_enabled() else None

        action = service_request(text) if rebooking_enabled() else None
        if number and desk.record:
            # This is a requested replacement, never evidence of the original flight.
            desk.revision += 1
        else:
            desk.receive("caller", text)
        revision = desk.revision

        def valid():
            return desk.current() and revision == desk.revision and self.lang == lang

        async def answer():
            if not valid():
                return
            if not desk.claim or not desk.record or not (decision or number or action):
                await self.say(await desk.options(), guard=valid)
                return
            if number or action:
                args = {
                    "role": desk.record.subject,
                    "number": number or ("" if action == "status" else action),
                    "changes": dict(desk.changes),
                }
            elif decision[1:] == (lang, seen) and seen == self.sequence - 1:
                args = {"operation": decision[0], "text": text}
            else:
                await self.say(
                    rebooking.describe({"state": "invalid"}, lang), guard=valid
                )
                return
            reply = await rebooking.ask(self.call.thread, lang, **args)
            if not valid():
                return
            await self.say(rebooking.describe(reply, lang), guard=valid)
            if valid() and reply["state"] == "offer":
                self.decision = (reply["operation"], lang, self.sequence)

        self.change = self.spawn(answer())

    def message(self, text, seen=None):
        if self.native:
            raise Denied()
        self.check()
        if self.idle.paused:
            raise Denied()
        self.idle.activity("input", False)
        self.adviser.clear()
        self.event("caller", text)
        if self.desk:
            self.dialogue(text, seen)
            return
        pending, self.offer = self.offer if seen == self.sequence - 1 else None, None
        if self.voice and self.speaker.locked():
            self.interrupt()
        self.more = any(w in text.casefold() for w in ("detail", "explain", "erklär"))
        intents = airline.intent(text)
        if self.challenge.continuation(text) and intents in (["help"], ["Berlin"]):
            intents = ["identify"]
        if intents != ["identify"]:
            self.challenge.clear()
        if self.reverify and intents != ["identify"]:
            self.spawn(self.say(airline.answer("verify", self.lang)))
            return
        for intent in intents:
            if self.goals.read().get("question") and text.casefold().strip() in {
                "ber",
                "berlin brandenburg",
            }:
                self.goals.apply("question", "")
                intent = "help"
            if intent == "alternatives":
                self.search(intent, airline.original_number(text))
                continue
            if intent in {"Berlin", "Hamburg", "bags"}:
                self.search(intent)
                continue
            if intent == "origin":
                self.goals.apply("question", "origin")
            if intent == "identify":
                intent = self.bind(text)
            if intent in {
                "callback",
                "callback_status",
                "rail",
                "flight",
                "status",
                "agree",
            }:
                self.action(intent, pending)
            else:
                self.spawn(self.say(airline.answer(intent, self.lang)))

    def action(self, intent, pending):
        def tell(code):
            self.spawn(self.say(airline.answer(code, self.lang)))

        if not self.record:
            return tell("verify")
        if intent == "callback_status":
            return self.receipt(
                journal.readback(self.app.root, self.record.case + "-callback")
            )
        if intent == "status":
            return self.receipt(journal.readback(self.app.root, self.scope))
        if (
            intent == "flight"
            and self.goals.read().get("goals", {}).get("route", {}).get("target")
            == "alternatives"
        ):
            return tell("readonly")
        if intent != "agree":
            self.scope = self.record.case + (
                "-callback" if intent == "callback" else ""
            )
            prior = journal.readback(self.app.root, self.scope)
            if prior:
                return self.receipt(prior)
            terms = airline.terms(intent, self.record)
            if not terms:
                return tell("restricted")

            async def offer():
                prompt = airline.answer(intent, self.lang, slot=terms.get("slot"))
                if self.mode == "voice":
                    # No verified last-rendered sample. Never infer consent from audio.
                    return await self.say(prompt)
                await self.say(prompt)
                if self.sequence == seq + 1:
                    self.offer = (terms, time.monotonic() + 30, self.serial, self.lang)

            seq = self.sequence
            self.spawn(offer())
            return
        if (
            not pending
            or pending[1] <= time.monotonic()
            or pending[2:] != (self.serial, self.lang)
        ):
            return tell("repeat")
        terms = pending[0]
        if airline.terms(terms["kind"], self.record) != terms:
            return tell("repeat")
        self.check()
        if journal.pending(self.app.root, self.scope):
            return self.receipt(journal.readback(self.app.root, self.scope))
        op = secrets.token_hex(16)
        self.save("pending", operation=op)
        row = journal.execute(self.app.root, op, self.scope, terms)
        self.receipt(row)

    def receipt(self, row):
        if row:
            kind = row["terms"]["kind"]
            if kind != "callback":
                self.checked_option = None
            self.last_outcome = {"kind": kind, "state": row["state"]}
            self.event("receipt", row["state"])
            if not self.history or self.history[-1]["change"] != row["state"]:
                self.save(row["state"], operation=row["id"])
        self.spawn(self.say(airline.result(row, self.lang)))

    async def close(self):
        self.adviser.clear()
        self.usage.leave()
        if self.desk:
            self.decision = None
            self.desk.release()
        self.challenge.clear()
        self.app.pages.pause(self.call, True)
        self.offer = None
        if self.voice:
            await self.voice.close()
        self.event("pause", "pause")

    async def finish(self):
        self.adviser.clear()
        self.closed = True
        if self.desk:
            self.decision = None
            self.desk.release()
        self.usage.leave()
        self.playout.clear()
        for t in tuple(self.jobs):
            t.cancel()
        await asyncio.gather(*self.jobs, return_exceptions=True)
        if self.voice:
            await self.voice.close()
