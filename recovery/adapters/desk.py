"""A read-only fictional desk scoped to a single Opal preview job."""

import fcntl
import re
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from adapters.public import SUPERSEDED, PublicLookup
from domains.spreeair import assistance, itinerary, service
from domains.spreeair.cases import PEOPLE, ROLES, Challenge, competition_enabled
from domains.spreeair.competition import Unavailable

CLAIMS = Path("/competition")

# Opal can transcribe a birth year as words or digits. Restrict word
# normalization to the fictional directory's decades, including wrong years.
EN_UNITS = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
]
DE_UNITS = [
    "null",
    "ein",
    "zwei",
    "drei",
    "vier",
    "fünf",
    "sechs",
    "sieben",
    "acht",
    "neun",
]


def normalize_year(text):
    def english(match):
        return "199" + str(EN_UNITS.index(match[1].casefold()))

    def german(match):
        return "199" + str(DE_UNITS.index(match[1].casefold()))

    text = re.sub(
        r"\bnineteen[ -]+ninety[ -]+(" + "|".join(EN_UNITS) + r")\b",
        english,
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"\bneunzehn\s*(?:hundert\s*)?(" + "|".join(DE_UNITS) + r")\s*und\s*neunzig\b",
        german,
        text,
        flags=re.IGNORECASE,
    )
    return re.sub(r"\b1[ -]?9[ -]?9[ -]?(\d)\b", r"199\1", text)


class VoiceDesk(PublicLookup):
    def __init__(self, current, *, language):
        super().__init__(current, language=language)
        self.claim = None
        self.competition = competition_enabled()
        self.challenge = Challenge(ROLES if self.competition else PEOPLE)
        self.record = None
        self.closed = False
        self.context = self.plan = None
        self.changes = {}
        self.guided = False
        self.revision = 0
        self.flight = None
        self.city = None

    def acquire(self, role):
        # Both pod mounts share these empty, read-only files. No persistent user data.
        if self.claim is None:
            try:
                handle = (CLAIMS / role.subject).open("rb")
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    handle.close()
                    raise
            except OSError as exc:
                raise Unavailable() from exc
            self.claim = handle

    def release(self):
        if self.claim:
            self.claim.close()
            self.claim = None
        self.record = None
        self.challenge.clear()
        self.changes.clear()
        self.flight = self.city = None
        self.revision += 1

    def receive(self, kind, value):
        if kind != "caller" or not self.current():
            return
        text = re.sub(
            r"\bs\s*p\s*(r?)\s*[- ]?(\d{1,5})\b", r"SP\1\2", value, flags=re.IGNORECASE
        )
        text = normalize_year(text)
        if self.competition:
            self.changes.update(assistance.preferences(text))
            if re.search(
                r"\b(slowly|explain|details|langsam|erklären|genauer)\b",
                text,
                re.IGNORECASE,
            ):
                self.guided = True
            if re.search(r"\b(briefly|short|kurz)\b", text, re.IGNORECASE):
                self.guided = False
            text = re.sub(r"\bMueller\b", "Müller", text, flags=re.IGNORECASE)
        super().receive(kind, text)
        if "bags" not in service.intent(text) and re.search(
            r"\b(?:bags?|baggage|luggage|gepäck|koffer)\b", text, re.IGNORECASE
        ):
            self.goals.ask("bags", "bags")
        if self.closed:
            return
        self.revision += 1
        # Destination words are not proof of residence. Strip direction markers.
        facts = re.sub(
            r"\b(?:to|nach|für|for|in Richtung)\s+(?:Berlin|Leipzig|Hannover|Schwerin)\b",
            "",
            text,
            flags=re.IGNORECASE,
        )
        words = " ".join(facts.casefold().split())

        def mentions(v):
            return bool(re.search(r"\b" + re.escape(v.casefold()) + r"\b", words))

        names = {r.name for r in self.challenge.people if mentions(r.name)}
        cities = {r.city for r in self.challenge.people if mentions(r.city)}
        years = set(re.findall(r"\b[12]\d{3}\b", words))
        flights = {f.upper() for f in re.findall(r"\bspr?\d{1,5}\b", words)}
        if self.record:
            p = self.record
            if (
                names - {p.name}
                or cities - {p.city}
                or years - {p.year}
                or flights - {p.original}
                or re.search(
                    r"\b(other passenger|someone else|anderer passagier|nicht ich|not me|child|kind|guardian|compare(?! (?:my |the )?(?:flights|departures|options)\b)|vergleiche(?! (?:meine |die )?(?:flüge|abflüge|optionen)\b))\b",
                    words,
                )
                or (
                    (names or cities or years or flights)
                    and re.search(r"\b(not|nicht|neither|ohne)\b", words)
                )
            ):
                self.closed = True
                self.release()
            return
        if names or not self.challenge.awaiting():
            self.flight = self.city = None
        if self.flight:
            flights.add(self.flight)
        if self.city:
            cities.add(self.city)
        if len(flights) > 1 or len(cities) > 1 or "restricted" in service.intent(text):
            self.challenge.clear()
            return
        self.flight = next(iter(flights), None)
        self.city = next(iter(cities), None)
        self.record = self.challenge.answer(
            " ".join([facts, self.city or "", self.flight or ""])
        )

    async def lookup(self, topic):
        if not self.competition:
            return await super().lookup(topic)
        if not self.current():
            return SUPERSEDED
        if topic == "bags":
            return service.phrase(
                self.language(),
                "There is no verified baggage allowance in the strike rules. A specialist can check your bags by callback.",
                "In den Streikregeln ist keine Freigepäckmenge bestätigt. Der Service kann das per Rückruf klären.",
            )
        return service.phrase(
            self.language(),
            "No verified public route or baggage information.",
            "Keine geprüfte Strecken- oder Gepäckauskunft.",
        )

    async def options(self):
        if not self.current():
            raise PermissionError()
        lang = self.language()
        p = self.record
        if self.closed:
            return service.answer("restricted", lang)
        if not p:
            question = "verify"
            if self.challenge.awaiting():
                question = "city" if self.challenge.year else "details"
            return service.answer(question, lang)
        rev = self.revision

        def valid():
            return self.current() and self.record is p and rev == self.revision

        if rev in self.pending:
            return SUPERSEDED
        self.pending.add(rev)
        try:
            if self.competition:
                result = await itinerary.competition_options(
                    p,
                    self.flight,
                    lang,
                    valid,
                    self.acquire,
                    self.context,
                    dict(self.changes),
                    self.guided,
                    self.plan,
                )
                return result if valid() else SUPERSEDED
            call = SimpleNamespace(
                subject=p.subject, case=p.case, generation=rev, thread=uuid4().hex
            )
            options = await itinerary.alternatives(
                itinerary.rehearsal(), call, p, p.original, time.monotonic() + 3, valid
            )
            if not valid():
                return SUPERSEDED
            result = [
                service.phrase(
                    lang,
                    f"Fictional booking {p.original} to {p.destination}.",
                    f"Fiktive Buchung {p.original} nach {p.destination}.",
                )
            ]
            if p.destination == "Hamburg":
                result.extend(
                    [
                        service.answer("Hamburg", lang),
                        service.phrase(
                            lang,
                            "Recommend the train for the connection. No reserved seat. SPR 204 costs €15 extra.",
                            "Für den Anschluss empfehle ich die Bahn ohne Sitzplatzreservierung. SPR 204 kostet 15 Euro Aufpreis.",
                        ),
                    ]
                )
            result.extend(
                [
                    itinerary.describe(p, options, lang),
                    service.phrase(
                        lang,
                        "Hotel bookings are closed.",
                        "Hotelbuchungen sind gesperrt.",
                    ),
                ]
            )
            return " ".join(result)
        except Unavailable:
            if self.competition and valid():
                return service.phrase(
                    lang,
                    "I couldn't verify this booking and available flights. Nothing changed.",
                    "Ich konnte Buchung und Ersatzflüge nicht prüfen. Nichts geändert.",
                )
            return service.answer("unavailable", lang) if valid() else SUPERSEDED
        finally:
            self.pending.discard(rev)
