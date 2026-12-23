"""Fictional onboarding data is confined to the offline rehearsal."""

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


def verify(text):
    # All clues must come from this utterance. Do not select among multiple names.
    def has(word):
        return re.search(
            r"(?<!\w)" + re.escape(word.casefold()) + r"(?!\w)", text.casefold()
        )

    named = [r for r in PEOPLE if has(r.name)]
    if not named or len({r.name for r in named}) != 1:
        return None
    matches = [r for r in named if has(r.year) and has(r.city)]
    return matches[0] if len(matches) == 1 and matches[0].assisted else None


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
