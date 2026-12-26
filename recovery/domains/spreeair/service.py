"""A deterministic dialogue double for the private rehearsal only."""

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .cases import PEOPLE, eligible, synthetic, verify

BERLIN = ZoneInfo("Europe/Berlin")


def phrase(lang, en, de):
    return en if lang == "en" else de


def identity(text):
    return verify(text)


def allowed(record):
    import time

    return record in PEOPLE and eligible(synthetic(record), record.subject, time.time())


def original_number(text):
    match = re.fullmatch(
        r"(?:alternatives?|alternativen|ersatzflüge)\s+(sp\d{3,5})[.!?]?",
        text.casefold().strip(),
    )
    return match[1].upper() if match else None


def intent(text):
    s = text.casefold().strip().rstrip(".!")
    if s in {
        "yes",
        "yes please",
        "yes, please",
        "i agree",
        "ja",
        "ja bitte",
        "ja, bitte",
        "okay, mach das",
    }:
        return ["agree"]
    if re.search(r"\b(child|kind|guardian|family|familie|compare|vergleiche)\b", s):
        return ["restricted"]
    if re.search(r"\b(alternatives?|alternativen|ersatzflüge)\b", s):
        return ["alternatives"]
    if any(
        p.name.casefold() in s
        or p.original.casefold() in s
        or re.search(r"\b" + p.subject + r"\b", s)
        for p in PEOPLE
    ):
        return ["identify"]
    if re.search(r"callback|call back|human|rückruf|mensch", s):
        if re.search(r"status|through|bestätigt", s):
            return ["callback_status"]
        return ["callback"]
    if re.search(r"status|through|bestätigt", s):
        return ["status"]
    if re.search(r"voucher|gutschein|umbuchen|rebook|book it|buchen", s):
        return [
            "rail"
            if re.search("rail|train|bahn|zug|voucher|gutschein", s)
            else "flight"
        ]
    goals = []
    cities = list(re.finditer(r"\b(berlin|hamburg)\b", s))
    if cities:
        # "Hamburg instead of Berlin" and "Hamburg, nicht Berlin" retain Hamburg.
        target = cities[-1]
        if len(cities) >= 2 and re.fullmatch(
            r"[,\s]+(?:instead of|rather than|not|statt|anstatt|nicht)\s+",
            s[cities[-2].end() : target.start()],
        ):
            target = cities[-2]
        goals.append(target[0].title())
    if re.search(r"\bbags?\b|baggage|luggage|gepäck|koffer", s):
        goals.append("bags")
    if not goals and re.search("flight|flug|cancel|ausfall", s):
        goals.append("origin")
    return goals or ["help"]


def next_callback():
    tomorrow = datetime.now(BERLIN).date() + timedelta(days=1)
    return (
        datetime.combine(tomorrow, datetime.min.time(), BERLIN)
        .replace(hour=10)
        .isoformat()
    )


def appointment(slot, lang):
    dt = datetime.fromisoformat(slot).astimezone(BERLIN)
    return (
        dt.strftime("%Y-%m-%d %H:%M" if lang == "en" else "%d.%m.%Y %H:%M")
        + " Europe/Berlin"
    )


def answer(code, lang, detail=False, *, slot=None):
    if code in ("callback", "scheduled"):
        when = appointment(slot, lang) if slot else "Europe/Berlin"
        if code == "callback":
            return phrase(
                lang,
                f"Request a simulated callback for {when}? No real call will be placed.",
                f"Simulierten Rückruf am {when} anfragen? Es erfolgt kein echter Anruf.",
            )
        return phrase(
            lang,
            f"Simulated callback confirmed for {when}.",
            f"Simulierter Rückruf bestätigt für {when}.",
        )
    items = {
        "help": (
            "I can help with flights, baggage or a callback. What do you need?",
            "Ich helfe bei Flügen, Gepäck oder Rückruf. Was brauchst du?",
        ),
        "origin": (
            "What is your departure airport?",
            "Von welchem Flughafen fliegst du ab?",
        ),
        "verify": (
            "Please give your full name, birth year and home city.",
            "Bitte nenne vollständigen Namen, Geburtsjahr und Wohnort.",
        ),
        "details": (
            "What are your birth year and home city?",
            "Wie lauten dein Geburtsjahr und dein Wohnort?",
        ),
        "city": ("What is your home city?", "Wo wohnst du?"),
        "restricted": (
            "I can give general help or refer you to a specialist. I cannot share those details.",
            "Ich kann allgemein helfen oder an den Service verweisen. Diese Daten darf ich nicht teilen.",
        ),
        "verified": (
            "Booking verified. How can I help?",
            "Buchung bestätigt. Wie kann ich helfen?",
        ),
        "original": (
            "For a read-only check, type “alternatives” followed by your original flight number.",
            "Für eine unverbindliche Prüfung schreibe „Alternativen“ und deine ursprüngliche Flugnummer.",
        ),
        "unavailable": (
            "I couldn’t verify the available flights. Would you like a callback?",
            "Ich konnte die verfügbaren Flüge nicht prüfen. Möchtest du einen Rückruf?",
        ),
        "readonly": (
            "These results are for comparison only. I can arrange a simulated callback.",
            "Diese Ergebnisse sind nur zum Vergleich. Ich kann einen simulierten Rückruf anbieten.",
        ),
        "bags": (
            "One checked bag up to 23 kg is included. A second is extra.",
            "Ein Koffer bis 23 Kilo ist inklusive. Ein zweiter kostet extra.",
        ),
        "Berlin": (
            "Berlin is available at 15:10.",
            "Berlin ist um 15:10 Uhr verfügbar.",
        ),
        "Hamburg": (
            "SPR 204 reaches Hamburg at 16:40, too late for the 16:30 connection. The direct train arrives at 15:50 at no extra cost.",
            "SPR 204 erreicht Hamburg um 16:40 Uhr, zu spät für den Anschluss um 16:30 Uhr. Der direkte Zug ist ohne Aufpreis um 15:50 Uhr dort.",
        ),
        "flight": (
            "SPR 204 to Hamburg, arrival 16:40, €15 extra, missing the 16:30 connection. Confirm this change?",
            "SPR 204 nach Hamburg, Ankunft 16:40 Uhr, 15 Euro Aufpreis, Anschluss um 16:30 Uhr verpasst. Änderung bestätigen?",
        ),
        "rail": (
            "Train voucher to Hamburg, arrival 15:50, no extra charge, no seat reservation. Confirm?",
            "Bahngutschein nach Hamburg, Ankunft 15:50 Uhr, ohne Aufpreis und ohne Sitzplatzreservierung. Bestätigen?",
        ),
        "confirmed": ("Change confirmed.", "Änderung bestätigt."),
        "pending": (
            "Requested, awaiting confirmation. Please check status later.",
            "Angefragt, Bestätigung steht aus. Bitte später den Status prüfen.",
        ),
        "rejected": (
            "Request declined. Please contact the service desk.",
            "Anfrage abgelehnt. Bitte wende dich an den Service.",
        ),
        "unknown": (
            "Unconfirmed. Please ask the service desk to check before trying again.",
            "Unbestätigt. Bitte vor einem neuen Versuch den Service fragen.",
        ),
        "none": ("No request recorded here.", "Hier liegt keine Anfrage vor."),
        "repeat": (
            "Please review the complete current offer first.",
            "Bitte prüfe zuerst das vollständige aktuelle Angebot.",
        ),
    }
    text = phrase(lang, *items[code])
    if code == "Hamburg" and detail:
        text = (
            phrase(
                lang,
                "Let’s compare your options. ",
                "Vergleichen wir deine Möglichkeiten. ",
            )
            + text
            + phrase(
                lang,
                " The train leaves you 40 minutes.",
                " Mit dem Zug bleiben dir 40 Minuten.",
            )
        )
    return text


def terms(kind, record):
    if not allowed(record) or (kind != "callback" and record.destination != "Hamburg"):
        return None
    slot = next_callback() if kind == "callback" else None
    return {
        **({"slot": slot} if slot else {}),
        "kind": kind,
        "booking": record.case,
        "policy": "v3",
        "details": answer(kind, "en", slot=slot),
    }


def result(row, lang):
    if not row:
        return answer("none", lang)
    code = row["state"]
    if code == "confirmed" and row["terms"]["kind"] == "callback":
        code = "scheduled"
    return answer(code, lang, slot=row["terms"].get("slot")) + (
        " " + row["ref"] if row["ref"] and row["state"] == "confirmed" else ""
    )
