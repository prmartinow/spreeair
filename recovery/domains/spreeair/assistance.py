"""Structured, bilingual competition goals. Never persist free-form caller input."""

import re
from datetime import datetime

from spreeair.consent import requests_callback

from .service import phrase


def baggage_only(text):
    return bool(
        re.fullmatch(
            r"(?:and |und )?(?:what about |how much |can i (?:bring|take) |was ist mit |wie ist es mit |darf ich )?"
            r"(?:my |the |mein(?:em)? |dem |two |zwei |[12] )?(?:bags?|baggage|luggage|gepäck|koffer)"
            r"(?: can i bring| darf ich mitnehmen| mitnehmen)?[?.! ]*",
            text.strip(),
            re.IGNORECASE,
        )
    )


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
    if re.search(
        r"\b(either day|any day|today or tomorrow|tomorrow or today|"
        r"egal welcher tag|beide tage|heute oder morgen|morgen oder heute)\b",
        text,
    ):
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


def _departure(flight):
    # Partner.fluege has already applied notices, passenger-specific seats and delay.
    return datetime.strptime(flight["voraussichtlich"], "%d.%m.%Y %H:%M")


def eligible_time_for_case(flight, goals, result):
    departure = _departure(flight)
    offset = (departure.date() - datetime.fromisoformat(result["heute"]).date()).days
    day = goals.get("day", "either")
    return (day == "either" or offset == int(day == "tomorrow")) and eligible_time(
        departure, goals
    )


def _compare(trip, result, goals):
    """Compare only this passenger's current approved airport and two-day inventory."""
    today = datetime.fromisoformat(result["heute"]).date()
    day = goals.get("day", "either")
    for flight in sorted(result["fluege"], key=_departure):
        departure = _departure(flight)
        offset = (departure.date() - today).days
        if (
            flight["ziel"] != trip["ziel"]
            or not re.fullmatch(r"SPR ?[0-9]{1,5}", flight["flugNr"])
            or flight["stat"] not in ("DLY", "OK")
            or flight["freiePlaetze"] <= 0
            or offset not in (0, 1)
        ):
            raise ValueError("Invalid comparison inventory")
        day_ok = day == "either" or offset == int(day == "tomorrow")
        yield flight, departure, day_ok, eligible_time(departure, goals)


def planning(trip, result, goals, flights):
    """Closed projection. Never return dates, flight numbers or the caller's words."""
    from spreeair.partner import DOMESTIC

    first = _departure(flights[0]) if flights else None
    other = [
        when
        for _, when, day_ok, time_ok in _compare(trip, result, goals)
        if not (day_ok and time_ok)
    ]
    return {
        "matches": ("none", "one", "many")[min(2, len(flights))],
        "later": any(first is None or when > first for when in other),
        "earlier": any(first is not None and when < first for when in other),
        "rail": trip["ziel"] in DOMESTIC,
    }


def advise(trip, result, goals, lang, guided=False):
    from spreeair.partner import DOMESTIC

    def tr(en, de):
        return phrase(lang, en, de)

    rows = list(_compare(trip, result, goals))
    flights = [f for f, _, day_ok, time_ok in rows if day_ok and time_ok][:2]
    notes = []
    onward = (
        trip.get("anschlussInfo")
        or trip.get("sonderstatus") == "ANSCHLUSS"
        or goals.get("connection")
    )
    if onward:
        notes.append(
            tr(
                "Departure times cannot confirm your connection. Request a specialist callback before changing flights.",
                "Abflugzeiten sichern keinen Anschluss. Bitte vor einer Umbuchung einen Rückruf anfordern.",
            )
        )
    day = goals.get("day", "either")
    if day != "either":
        notes.append(
            tr(
                "Today only." if day == "today" else "Tomorrow only.",
                "Nur heute." if day == "today" else "Nur morgen.",
            )
        )
    if before := goals.get("before"):
        notes.append(
            tr(
                f"Departure before {before} Berlin time.",
                f"Abflug vor {before} Uhr Berliner Zeit.",
            )
        )
    if rows and not flights:
        # Offer only the smallest viable relaxation. Never apply it silently.
        if any(time_ok for _, _, _, time_ok in rows):
            notes.append(
                tr(
                    "No match. Another day works. May I check either day?",
                    "Kein Treffer. Am anderen Tag geht es. Darf ich beide Tage prüfen?",
                )
            )
        elif any(day_ok for _, _, day_ok, _ in rows):
            notes.append(
                tr(
                    "No match. Would you accept a later departure? Say ‘any time’ to lift the limit.",
                    "Kein Treffer. Wäre ein späterer Abflug möglich? Mit „Uhrzeit egal“ entfällt die Grenze.",
                )
            )
        else:
            notes.append(
                tr(
                    "No match. Could you accept both a different day and a later departure?",
                    "Kein Treffer. Wären ein anderer Tag und ein späterer Abflug möglich?",
                )
            )
    today = datetime.fromisoformat(result["heute"]).date()
    rail_first = trip["ziel"] == "FRA" and not any(
        when.date() == today for _, when, _, _ in rows
    )
    if trip["ziel"] in DOMESTIC and (not flights or guided or rail_first or onward):
        if rail_first:
            notes.append(
                tr(
                    "No flight to Frankfurt today. Ask the desk about rail first.",
                    "Heute kein Flug nach Frankfurt. Bitte zuerst die Bahn am Schalter prüfen lassen.",
                )
            )
        else:
            notes.append(
                tr(
                    "The desk can check rail instead. A voucher replaces the flight.",
                    "Der Service kann die Bahn prüfen. Ein Gutschein ersetzt den Flug.",
                )
            )
    elif not flights:
        notes.append(
            tr(
                "Rail vouchers cover domestic routes only. A callback is possible.",
                "Bahngutscheine gelten nur im Inland. Ein Rückruf ist möglich.",
            )
        )
    if flights:
        notes.append(tr("Rebooking is free.", "Die Umbuchung ist kostenlos."))
        for f in flights:
            if f["stat"] == "DLY":
                delay = f["verspaetungMin"]
                notes.append(
                    tr(
                        f"{f['flugNr']} is delayed by {delay} min, already included.",
                        f"{f['flugNr']} hat {delay} Min. Verspätung, bereits eingerechnet.",
                    )
                )
        if guided:
            first = _departure(flights[0])
            if len(flights) == 2:
                gap = int((_departure(flights[1]) - first).total_seconds() // 60)
                hours, minutes = divmod(gap, 60)
                interval = f"{hours} h {minutes} min" if hours else f"{minutes} min"
                notes.append(
                    tr("Both depart together.", "Beide starten zeitgleich.")
                    if not gap
                    else tr(
                        f"{flights[0]['flugNr']} leaves {interval} earlier than {flights[1]['flugNr']}.",
                        f"{flights[0]['flugNr']} startet {interval} früher als {flights[1]['flugNr']}.",
                    )
                )
            else:
                notes.append(tr("One flight fits.", "Ein Flug passt."))
            if not onward:
                notes.append(
                    tr(
                        "Give the flight number to review a fresh offer.",
                        "Nennen Sie die Flugnummer für ein aktuelles Angebot.",
                    )
                )
    if goals.get("complaint"):
        notes.append(
            tr(
                "A specialist can review the complaint by callback.",
                "Der Service kann die Beschwerde per Rückruf prüfen.",
            )
        )
    return flights, " ".join(notes)
