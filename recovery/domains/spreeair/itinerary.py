"""Read-only rehearsal. The browser never supplies a passenger ID or capability."""

import json
from datetime import datetime, timedelta
from uuid import uuid4

import httpx

from .cases import PEOPLE
from .competition import CompetitionReads, Unavailable
from .receiver import BERLIN, PREFIX, Receiver
from .service import appointment, phrase

DESTINATIONS = {"Hamburg": "HAM", "Berlin": "BER"}


def rehearsal():
    def now():
        return datetime.now(BERLIN)

    def respond(req):
        if req.method != "GET" or req.url.host != "competition.invalid":
            raise Unavailable()
        path = req.url.path.removeprefix("/api/v1/")
        params = req.url.params
        if path == "passagiere":
            full = params["vorname"] + " " + params["nachname"]
            data = {"treffer": [{"id": p.subject} for p in PEOPLE if p.name == full]}
        elif path.startswith("passagiere/"):
            p = next((p for p in PEOPLE if path == "passagiere/" + p.subject), None)
            if not p or not p.assisted:
                raise Unavailable()
            first, last = p.name.split()
            data = {
                "id": p.subject,
                "vorname": first,
                "nachname": last,
                "wohnort": p.city,
                "geburtsjahr": int(p.year),
                "ursprungsflug": p.original,
                "ziel": DESTINATIONS[p.destination],
                "status": "GESTRANDET",
            }
        elif path == "regeln":
            data = {"version": "v3", "regeln": ["Fictional priority inventory"]}
        elif path == "lage":
            data = {"meldungen": []}
        elif path == "fluege":
            dest = params["ziel"]
            data = {"fluege": [{"id": dest + str(n), "ziel": dest} for n in range(3)]}
        elif path.startswith("fluege/"):
            fid = path.split("/")[1]
            dest, index = fid[:3], int(fid[3:])
            status, seats = [("CNL", 8), ("OK", 2), ("DLY", 3)][index]
            data = {
                "id": fid,
                "ziel": dest,
                "datum": (now().date() + timedelta(days=1)).isoformat(),
                "abflug": "11:00",
                "stat": status,
                "verspaetungMin": 25,
                "flugNr": "SPR" + str((500 if dest == "HAM" else 600) + index),
                "freiePlaetze": seats,
                "prioPlaetze": 2,
            }
        else:
            raise Unavailable()
        return httpx.Response(200, json=data)

    return Receiver(CompetitionReads(httpx.MockTransport(respond)), now)


async def alternatives(receiver, call, record, flight, cutoff, current):
    if (
        (call.subject, call.case) != (record.subject, record.case)
        or not record.assisted
        or flight != record.original
    ):
        raise Unavailable()

    async def request(op, **fields):
        raw = json.dumps(
            dict(request_id=str(uuid4()), generation=call.generation, **fields)
        ).encode()
        return await receiver.receive(
            PREFIX + op,
            raw,
            session=call.thread,
            generation=call.generation,
            cutoff=cutoff,
            current=current,
        )

    first, last = record.name.split()
    bound = await request(
        "verify",
        session=call.thread,
        first=first,
        last=last,
        year=record.year,
        city=record.city,
        original_flight=flight,
    )
    try:
        result = await request("alternatives", **bound)
        options = result["options"]
        if any(f["destination"] != DESTINATIONS[record.destination] for f in options):
            raise Unavailable()
        return options
    finally:
        receiver.release(call.thread, call.generation)


def describe(record, options, lang):
    if not options:
        return phrase(
            lang,
            "No seats available. Would you like a callback?",
            "Keine Plätze frei. Möchtest du einen Rückruf?",
        )
    f = options[0]
    when = appointment(f["departure"], lang)
    return phrase(
        lang,
        f"Next simulated flight to {record.destination} is {f['number']}, departing {when}. Nothing booked.",
        f"Nächster simulierter Flug nach {record.destination} ist {f['number']}, Abflug am {when}. Nichts gebucht.",
    )


async def competition_options(
    record,
    spoken_flight,
    lang,
    current,
    acquire,
    context=None,
    changes=None,
    guided=False,
    plan=None,
):
    """Reuse the partner's verification, notices, seat and Berlin-time policies."""
    import asyncio
    import re
    from contextlib import aclosing

    from spreeair.partner import Partner

    def check(ok):
        if not ok or not current():
            raise Unavailable()

    first, last = record.name.split()
    try:
        async with asyncio.timeout(7), aclosing(Partner.read_only()) as api:
            if not current():
                raise Unavailable()
            check((await api.suche(last, first))["status"] == "geburtsjahr_noetig")
            verified = await api.verifiziere(
                int(record.year), record.city, spoken_flight or ""
            )
            check(verified["status"] == "ok")
            trip = verified["passagier"]
            check(
                trip["ziel"] == record.destination
                and re.sub(r"[ -]", "", trip["ursprungsflug"]).upper()
                == record.original
            )
            check(trip.get("sonderstatus") != "UMNR")
            acquire(record)
            status = trip["status"]
            goals = changes or {}
            resume = ""
            if status in ("UMGEBUCHT", "BAHN"):
                if context:
                    summary = await context(record.subject, goals)
                    check(summary.get("state") == "context")
                    resume = summary.get("resume", "")
                if status == "BAHN":
                    return phrase(
                        lang,
                        "Train voucher already issued. No change made.",
                        "Bahngutschein bereits ausgestellt. Nichts geändert.",
                    ) + (" " + resume if resume else "")
                return phrase(
                    lang,
                    "Already rebooked. No change made.",
                    "Bereits umgebucht. Nichts geändert.",
                ) + (" " + resume if resume else "")
            check(status == "GESTRANDET" and not trip.get("aktuellerFlug"))
            from .assistance import advise, eligible_time_for_case, planning

            # A second, independently verified read can run alongside inventory.
            if context:
                result, summary = await asyncio.gather(
                    api.fluege(), context(record.subject, goals)
                )
                check(summary.get("state") == "context")
                goals = summary["goals"]
                resume = summary.get("resume", "")
                if summary.get("held"):
                    return resume or phrase(
                        lang,
                        "A previous submission is on file. Ask for Status before another change.",
                        "Ein Vorgang liegt vor. Bitte vor einer Änderung den Status prüfen.",
                    )
            else:
                result = await api.fluege()
            check(result["status"] == "ok" and result.get("regelversion") == "v3")
            flights, notes = advise(trip, result, goals, lang, guided=guided)
            if resume:
                notes = resume + " " + notes
            if context and summary.get("question"):
                old = summary["question"]
                check(re.fullmatch(r"SPR[0-9]{1,5}", old))
                previous = summary.get("previous_departure")
                same = [
                    f for f in result["fluege"] if f["flugNr"].replace(" ", "") == old
                ]
                if len(same) != 1 or not eligible_time_for_case(same[0], goals, result):
                    notes += " " + phrase(
                        lang,
                        f"{old} is no longer a verified match. Please choose again.",
                        f"{old} passt derzeit nicht sicher. Bitte neu auswählen.",
                    )
                else:
                    if previous and same[0]["voraussichtlich"] != previous:
                        notes += " " + phrase(
                            lang,
                            f"The departure time for {old} has changed.",
                            f"Die Abflugzeit für {old} hat sich geändert.",
                        )
                    notes += " " + phrase(
                        lang,
                        f"To revisit {old}, request a fresh offer.",
                        f"Für {old} bitte ein neues Angebot anfordern.",
                    )
            if goals.get("bags"):
                notes += " " + phrase(
                    lang,
                    "Baggage allowance unverified. A specialist can check it by callback.",
                    "Freigepäck ungeklärt. Der Service kann es per Rückruf prüfen.",
                )
            for f in flights:
                check(
                    f["ziel"] == record.destination
                    and re.fullmatch(r"SPR ?\d{1,5}", f["flugNr"])
                )
            if plan and context and current():
                plan(summary, planning(trip, result, goals, flights))
            options = ", ".join(
                f"{f['flugNr']} · {f['voraussichtlich']}" for f in flights
            )
    except (TimeoutError, KeyError, TypeError, ValueError, httpx.HTTPError) as e:
        raise Unavailable() from e
    label = f"{record.original} → {record.destination}."
    if api._today:
        label += phrase(
            lang,
            " Fictional exercise on 16 December 2026.",
            " Fiktive Übung vom 16. Dezember 2026.",
        )
    label += " " + notes
    if not options:
        if result["fluege"]:
            return label
        return label + phrase(
            lang,
            " No eligible flight today or tomorrow. Nothing booked.",
            " Heute und morgen kein passender Ersatzflug. Nichts gebucht.",
        )
    return label + phrase(
        lang,
        f" Alternatives in Berlin time: {options}. Nothing booked.",
        f" Alternativen in Berliner Zeit: {options}. Nichts gebucht.",
    )
