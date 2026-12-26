"""Structured, bilingual competition goals. Never persist free-form caller input."""

import re
from datetime import datetime

from spreeair.consent import requests_callback

from .service import phrase


def preferences(text):
    text = text.casefold()
    changes = {}
    if service_request(text) == "callback":
        if re.search(r"\b(morning|vormittag|vormittags)\b", text):
            changes["window"] = "am"
        elif re.search(r"\b(afternoon|nachmittag|nachmittags)\b", text):
            changes["window"] = "pm"
        return changes
    if re.search(r"\b(tomorrow|morgen)\b", text) and "guten morgen" not in text:
        changes["day"] = "tomorrow"
    if re.search(r"\b(today|heute)\b", text):
        changes["day"] = "today"
    if re.search(r"\b(either day|any day|egal welcher tag|beide tage)\b", text):
        changes["day"] = "either"
    if re.search(r"\b(not today|nicht heute|statt heute)\b", text):
        changes["day"] = "tomorrow"
    if re.search(r"\b(not tomorrow|nicht morgen|statt morgen)\b", text):
        changes["day"] = "today"
    for key, words in {
        "bags": "bags?|baggage|luggage|gepäck|koffer",
        "complaint": "complaint|complain|beschwerde|beschweren",
        "connection": "connection|anschluss|anschlussflug",
    }.items():
        for match in re.finditer(
            rf"\b(?:(no|without|kein(?:e|en)?|ohne)\s+)?(?:{words})\b", text
        ):
            changes[key] = not match[1]
    # Explicit departure cutoffs only. Never infer arrival from departure.
    if re.search(r"\b(any time|anytime|uhrzeit egal|egal wann)\b", text):
        changes["before"] = ""
    elif m := re.search(
        r"\b(?:depart(?:ure)? before|abflug vor|abfliegen vor)\s+([01]?\d|2[0-3]):([0-5]\d)\b(?!\s*[ap]\.?m)",
        text,
    ):
        changes["before"] = f"{int(m[1]):02}:{m[2]}"
    return changes


def valid_goals(goals):
    return isinstance(goals, dict) and all(
        (k == "window" and v in ("am", "pm"))
        or (k == "day" and v in ("today", "tomorrow", "either"))
        or (k in ("complaint", "connection", "bags") and type(v) is bool)
        or (
            k == "before"
            and isinstance(v, str)
            and (not v or re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", v))
        )
        for k, v in goals.items()
    )


def service_request(text):
    """Match a fresh request, never interpret a question or negation as approval."""
    s = " ".join(text.lower().strip(" .!?,").split())
    if s in (
        "callback status",
        "status callback",
        "rückrufstatus",
        "status rückruf",
        "rückruf status",
    ):
        return "callback_status"
    if s in ("status", "booking status", "buchungsstatus"):
        return "status"
    if requests_callback(s) or s in (
        "callback in the morning",
        "callback in the afternoon",
        "rückruf am vormittag",
        "rückruf am nachmittag",
        "callback",
        "specialist",
        "human",
        "mitarbeiter",
        "mit einem menschen sprechen",
    ):
        return "callback"
    return None


def eligible_time(departure, goals):
    return not goals.get("before") or departure.strftime("%H:%M") < goals["before"]


def advise(trip, result, goals, lang):
    from spreeair.partner import DOMESTIC

    def tr(en, de):
        return phrase(lang, en, de)

    notes = []
    if (
        trip.get("anschlussInfo")
        or trip.get("sonderstatus") == "ANSCHLUSS"
        or goals.get("connection")
    ):
        notes.append(
            tr(
                "The onward connection is not guaranteed. Ask for a specialist callback before changing flights.",
                "Der Anschluss ist nicht gesichert. Bitte vor einer Umbuchung einen Rückruf anfordern.",
            )
        )
    flights = result["fluege"]
    day = goals.get("day", "either")
    if day != "either":
        today = datetime.fromisoformat(result["heute"]).date()
        flights = [
            f
            for f in flights
            if (
                datetime.strptime(f["voraussichtlich"], "%d.%m.%Y %H:%M").date() - today
            ).days
            == int(day == "tomorrow")
        ]
        notes.append(
            tr(
                "Today only." if day == "today" else "Tomorrow only.",
                "Nur heute." if day == "today" else "Nur morgen.",
            )
        )
    same_day = bool(flights)
    if before := goals.get("before"):
        flights = [
            f
            for f in flights
            if eligible_time(
                datetime.strptime(f["voraussichtlich"], "%d.%m.%Y %H:%M"), goals
            )
        ]
        notes.append(
            tr(
                f"Departure before {before} Berlin time.",
                f"Abflug vor {before} Uhr Berliner Zeit.",
            )
        )
    if not flights:
        if same_day and goals.get("before"):
            notes.append(
                tr(
                    "No match. Say ‘any time’ to remove the departure limit.",
                    "Kein Treffer. Mit „Uhrzeit egal“ die Zeitgrenze aufheben.",
                )
            )
        elif result["fluege"]:
            notes.append(
                tr(
                    "No match. Say ‘either day’ to widen the search.",
                    "Kein Treffer. Mit „beide Tage“ die Suche erweitern.",
                )
            )
        if trip["ziel"] in DOMESTIC:
            notes.append(
                tr(
                    "Ask the service desk about rail instead. No voucher issued.",
                    "Bitte den Service nach einer Bahnalternative fragen. Kein Gutschein ausgestellt.",
                )
            )
        else:
            notes.append(
                tr(
                    "Rail vouchers cover domestic routes only. A callback is possible.",
                    "Bahngutscheine gelten nur im Inland. Ein Rückruf ist möglich.",
                )
            )
    else:
        notes.append(
            tr(
                "The earliest eligible option comes first. Rebooking is free.",
                "Die früheste passende Option steht zuerst. Die Umbuchung ist kostenlos.",
            )
        )
    if goals.get("complaint"):
        notes.append(
            tr(
                "A specialist can review the complaint by callback.",
                "Der Service kann die Beschwerde per Rückruf prüfen.",
            )
        )
    return flights[:2], " ".join(notes)
