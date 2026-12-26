"""Fictional onboarding data is confined to the offline rehearsal."""

import os
import re
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class Record:
    subject: str
    case: str
    name: str
    year: str
    city: str
    original: str
    destination: str
    assisted: bool = True


PEOPLE = (
    Record("p1", "trip1", "Alex Winter", "1991", "Bremen", "SP101", "Hamburg"),
    Record("p2", "trip2", "Alex Winter", "1991", "Kiel", "SP102", "Berlin"),
    Record("p3", "trip3", "Sam Lee", "1995", "Potsdam", "SP303", "Hamburg"),
    Record("p4", "trip4", "Mika Snow", "2015", "Berlin", "SP401", "Hamburg", False),
)


# Fictional caller prompts from CALLING_AGENTS.md, never evidence of a current booking.
ROLES = (
    Record("role1", "fra", "Thomas Schmidt", "1965", "Berlin", "SPR32", "FRA"),
    Record("role2", "cph", "Leon Müller", "1945", "Berlin", "SPR74", "CPH"),
    Record("role3", "muc", "Petra Müller", "1971", "Leipzig", "SPR21", "MUC"),
    Record("role4", "zrh", "Matthias Schmidt", "1990", "Schwerin", "SPR61", "ZRH"),
    Record("role5", "pmi", "Sofia Hoffmann", "2001", "Hannover", "SPR81", "PMI"),
)


def rebooking_enabled():
    return os.getenv("SPREEAIR_COMPETITION") == "rebook"


def competition_enabled():
    return {"off": False, "read": True, "rebook": True}[
        os.getenv("SPREEAIR_COMPETITION", "off")
    ]


def verify(text):
    return Challenge().answer(text)


class Challenge:
    """Only collect volunteered fixture facts during one uninterrupted exchange."""

    def __init__(self, people=PEOPLE):
        self.people = people
        self.clear()

    def clear(self):
        self.name = None
        self.year = None
        self.until = 0

    def awaiting(self):
        return bool(self.name and time.monotonic() < self.until)

    def answer(self, text):
        s = " ".join(text.casefold().split()).strip(" .,!?")

        def has(word):
            return re.search(r"(?<!\w)" + re.escape(word.casefold()) + r"(?!\w)", s)

        names = {r.name for r in self.people if has(r.name)}
        years = set(re.findall(r"(?<!\w)[12][0-9]{3}(?!\w)", s))
        cities = {r.city for r in self.people if has(r.city)}
        flights = set(re.findall(r"\bspr?[0-9]{1,5}\b", s))
        if names or not self.awaiting():
            self.clear()
        if (
            len(names) > 1
            or len(years) > 1
            or len(cities) > 1
            or len(flights) > 1
            or re.search(r"\b(not|or|nicht|oder|without|neither|instead)\b", s)
        ):
            self.clear()
            return None
        if names:
            self.name = names.pop()
            self.until = time.monotonic() + 30
        if not self.name:
            return None
        if years:
            year = years.pop()
            if self.year and self.year != year:
                self.clear()
                return None
            self.year = year
        if not self.year or not cities:
            return None
        # The same public prompt is used for every name and every failed match.
        matches = [
            r
            for r in self.people
            if r.name == self.name
            and r.year == self.year
            and r.city in cities
            and (not flights or r.original.casefold() in flights)
        ]
        self.clear()
        return matches[0] if len(matches) == 1 and matches[0].assisted else None

    def continuation(self, text):
        if not self.awaiting():
            return False
        return bool(
            re.fullmatch(
                r"(?:(?:[12][0-9]{3})[ ,]+)?(?:[12][0-9]{3}|[a-zA-ZäöüÄÖÜß-]+)[.!]?",
                text.strip(),
            )
        )


def eligible(row, expected, now):
    return (
        row.get("id") == expected
        and row.get("status") == "GESTRANDET"
        and row.get("policy") == "v3"
        and row.get("assisted") is True
        and isinstance(row.get("at"), (int, float))
        and 0 <= now - row["at"] < 30
        and type(row.get("seats")) is int
        and row["seats"] > 0
    )


def synthetic(record):
    return {
        "id": record.subject,
        "assisted": record.assisted,
        "status": "GESTRANDET",
        "at": time.time(),
        "policy": "v3",
        "seats": 1,
    }


def selection(text):
    match = re.fullmatch(
        r"(?:please |bitte )?(?:rebook(?: me)?(?: on)?|umbuchen(?: auf)?|buche mich auf) s\s*p\s*r[ -]?(\d{1,5})(?: um)?[.!]?",
        text.strip(),
        re.IGNORECASE,
    )
    return "SPR" + match[1] if match else None
