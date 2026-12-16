"""Conservative turn matching for a repeatable, offline rehearsal."""

import re

from .consent import clear_consent


def words(text: str) -> str:
    return " ".join(re.sub(r"[^\w: ]", " ", text.lower().replace("’", "").replace("'", "")).split())


DIGITS = dict(zip("zero one two three four five six seven eight nine".split(), "0123456789"))
DIGITS.update({"oh": "0", "to": "2", "too": "2", "for": "4", "ate": "8", "won": "1"})


def reference(text: str) -> str:
    """Accept a full code, never just a matching subsequence of a longer code."""
    if match := re.search(r"\b\d{4,}\b", text):
        return match.group()
    tokens = [DIGITS.get(t, t) for t in text.split()]
    digits = re.findall(r"(?<![\d:])(?:\d *){4,}(?![\d:])", " ".join(tokens))
    return digits[-1].strip().replace(" ", "") if digits else ""


HOURS = {k: int(v) for k, v in DIGITS.items() if k not in ("for", "to", "too", "won", "ate")}
HOURS.update(ten=10, eleven=11, twelve=12, noon=12, midday=12)


def deadline(text: str) -> str | None:
    match = re.search(
        r"\b(?:by|before|prior to|no later than|until) (?:about |at )?(\d{1,2}|[a-z]+)"
        r"(?::(\d\d)| (thirty|fifteen|forty))?(?: (?:o clock|oclock))? *(am|pm|p m|a m)?\b", text
    )
    if not match:
        return None
    h, minutes, spoken, meridiem = match.groups()
    hour = int(h) if h.isdigit() else HOURS.get(h, -1)
    minute = int(minutes or {"thirty": 30, "fifteen": 15, "forty": 40}.get(spoken, 0))
    if not 0 <= hour <= 23 or minute > 59:
        return None
    if meridiem:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if meridiem.startswith("p") else 0)
    elif 1 <= hour <= 11:
        hour += 12  # The exercise starts in the afternoon. Read this back explicitly.
    return f"{hour:02}:{minute:02}"


def approved(utterance: str, kind: str) -> bool:
    """The call checks the current question and decision token before submission."""
    if any(mark in utterance for mark in ("?", "…", "...")):
        return False
    if clear_consent(utterance):
        return True
    noun = "flight" if kind == "flight" else "voucher"
    return bool(re.fullmatch(
        rf"(?:yes )?(?:please )?(?:confirm|confirmed) (?:the |this |that )?{noun}(?: please)?",
        words(utterance),
    ))
