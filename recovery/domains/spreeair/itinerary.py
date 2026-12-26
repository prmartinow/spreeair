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
