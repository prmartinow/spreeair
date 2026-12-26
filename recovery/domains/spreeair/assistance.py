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
    if re.search(r"\b(bags?|baggage|luggage|gepäck|koffer)\b", text):
        changes["bags"] = True
    if re.search(r"\b(complaint|complain|beschwerde|beschweren)\b", text):
        changes["complaint"] = True
    if re.search(r"\b(connection|anschluss|anschlussflug)\b", text):
        changes["connection"] = True
    return changes


def valid_goals(goals):
    return isinstance(goals, dict) and all(
        (k == "window" and v in ("am", "pm"))
        or (k == "day" and v in ("today", "tomorrow", "either"))
        or (k in ("complaint", "connection", "bags") and v is True)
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
    if not flights:
        if result["fluege"]:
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
    return flights[:2], " ".join(notes)
