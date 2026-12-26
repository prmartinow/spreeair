"""Private, one-replica competition agent. No TCP listener or team key."""

import asyncio
import os
import re
import sqlite3
import time
from contextlib import aclosing, closing
from pathlib import Path
from uuid import uuid4

import httpx
from aiohttp import web
from spreeair.consent import clear_consent
from spreeair.partner import Partner

from domains.spreeair.cases import ROLES

DB = Path("/journal/rebooking.sqlite")
SOCKET = "/booking/agent.sock"


def initialize():
    with closing(sqlite3.connect(DB)) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS operations(
            id TEXT PRIMARY KEY, passenger TEXT, original TEXT, flight TEXT, number TEXT,
            state TEXT NOT NULL, reference TEXT, UNIQUE(passenger))""")


def record(passenger):
    with closing(sqlite3.connect(DB)) as db:
        return db.execute(
            "SELECT id,flight,number,state,reference FROM operations WHERE passenger=?",
            (passenger,),
        ).fetchone()


def reserve(operation, person, flight):
    # A committed row blocks any second send, even after process death or lost HTTP reply.
    with closing(sqlite3.connect(DB, timeout=0)) as db, db:
        db.execute(
            "INSERT INTO operations VALUES(?,?,?,?,?,'unknown',NULL)",
            (
                operation,
                person["id"],
                person["ursprungsflug"],
                flight["id"],
                flight["flugNr"],
            ),
        )
    return True


def outcome(operation, state, reference=None):
    with closing(sqlite3.connect(DB)) as db, db:
        db.execute(
            "UPDATE operations SET state=?, reference=coalesce(reference,?) WHERE id=?",
            (state, reference, operation),
        )
    return {"state": state}


def reconcile(person, row):
    op, fid, number, state, reference = row
    if state == "rejected":
        return {"state": state}
    # A changed itinerary on its own does not identify a lost submission.
    if (
        person["status"] == "UMGEBUCHT"
        and person.get("aktuellerFlug") in (number, fid)
        and person.get("vorgangStatus") in (None, "OK")
        and (
            state == "confirmed" or (reference and person.get("vorgangId") == reference)
        )
        and (not reference or person.get("vorgangId", reference) == reference)
    ):
        return outcome(op, "confirmed") | {"number": number}
    return {"state": "pending" if state == "pending" else "unknown"}


class Booking(Partner):
    async def _submit(self, proposal):
        if proposal.action != "umbuchung" or set(proposal.body) != {
            "passagierId",
            "flugId",
        }:
            raise PermissionError()
        return await super()._submit(proposal)


async def prepare(api, role, number, language, operation):
    first, last = role.name.split()
    if (await api.suche(last, first))["status"] != "geburtsjahr_noetig":
        return None
    verified = await api.verifiziere(int(role.year), role.city)
    if verified["status"] != "ok":
        return None
    p = api._person
    if (
        p["ziel"] != role.destination
        or re.sub(r"[ -]", "", p["ursprungsflug"]).upper() != role.original
        or p.get("sonderstatus") == "UMNR"
    ):
        return None
    row = record(p["id"])
    if row:
        return reconcile(p, row)
    if not number:
        return {"state": "absent"}
    if p["status"] != "GESTRANDET" or p.get("aktuellerFlug"):
        return None
    options = await api.fluege()
    if options.get("regelversion") != "v3":
        return None
    matches = [f for f in options["fluege"] if f["flugNr"].replace(" ", "") == number]
    if len(matches) != 1:
        return None
    answer = await api.vorbereiten("umbuchung", matches[0]["id"])
    if answer["status"] != "bestaetigung_noetig":
        return None
    proposal = api._pending[1]
    f = proposal.flight
    if (
        not re.fullmatch(r"SPR ?[0-9]{1,5}", f["flugNr"])
        or f["flugNr"].replace(" ", "") != number
        or not re.fullmatch(r"[\w /()-]{1,60}", f["zielName"])
        or proposal.rules.get("version") != "v3"
        or p.get("anschlussInfo")
        or p.get("sonderstatus") == "ANSCHLUSS"
    ):
        return None
    return {
        "state": "offer",
        "question": answer["frage_en" if language == "en" else "frage"],
        "operation": operation,
    }


def create():
    offers = {}

    async def handle(req):
        data = await req.json()
        now = time.monotonic()
        for token, (client, _, _) in list(offers.items()):
            if client.deadline <= now and offers.pop(token, None):
                await client.aclose()
        if req.path == "/answer":
            item = offers.pop(data["operation"], None)
            if not item:
                return {"state": "invalid"}
            api, session, lang = item
            async with aclosing(api):
                if (
                    session != data["session"]
                    or lang != data["lang"]
                    or not clear_consent(data["text"], "umbuchung")
                ):
                    return {"state": "invalid"}
                token, proposal = api._pending
                op = data["operation"]

                def submit():
                    transport = req.transport
                    return (
                        transport is not None
                        and not transport.is_closing()
                        and api._active()
                        and reserve(op, api._person, proposal.flight)
                    )

                api.on_pending = lambda reference: outcome(op, "pending", reference)
                result = await api.bestaetigen(token, True, still_confirmed=submit)
                if result["status"] == "erfolg":
                    return outcome(
                        op, "confirmed", result["beleg"].get("vorgangId")
                    ) | {"number": proposal.flight["flugNr"]}
                if result.get("http_status"):
                    return outcome(op, "rejected")
                if result.get("in_bearbeitung"):
                    return outcome(op, "pending")
                return {
                    "state": "unknown" if result["status"] == "unklar" else "invalid"
                }
        if len(offers) >= 32 or data["lang"] not in ("de", "en"):
            return {"state": "invalid"}
        role = next((r for r in ROLES if r.subject == data["role"]), None)
        if not role or not re.fullmatch(r"(?:SPR\d{1,5})?", data["number"]):
            return {"state": "invalid"}
        api = Booking._local("/connector/partner.sock", True)
        op = uuid4().hex
        try:
            result = await prepare(api, role, data["number"], data["lang"], op)
            if result and result["state"] == "offer":
                api.deadline = time.monotonic() + 35
                offers[op] = (api, data["session"], data["lang"])
            return result or {"state": "invalid"}
        finally:
            if op not in offers:
                await api.aclose()

    async def request(req):
        try:
            async with asyncio.timeout(12):
                result = await handle(req)
        except (
            ValueError,
            TypeError,
            KeyError,
            PermissionError,
            TimeoutError,
            sqlite3.Error,
            httpx.HTTPError,
        ):
            result = {"state": "unknown" if req.path == "/answer" else "invalid"}
        return web.json_response(result)

    app = web.Application(client_max_size=2048)
    app.router.add_post("/offer", request)
    app.router.add_post("/answer", request)

    async def cleanup(app):
        for api, _, _ in offers.values():
            await api.aclose()

    app.on_cleanup.append(cleanup)
    return app


def selection(text):
    match = re.fullmatch(
        r"(?:please |bitte )?(?:rebook(?: me)?(?: on)?|umbuchen(?: auf)?|buche mich auf) s\s*p\s*r[ -]?(\d{1,5})(?: um)?[.!]?",
        text.strip(),
        re.IGNORECASE,
    )
    return "SPR" + match[1] if match else None


async def ask(session, lang, **data):
    route = "/answer" if "operation" in data else "/offer"
    try:
        async with httpx.AsyncClient(
            base_url="http://localhost",
            transport=httpx.AsyncHTTPTransport(uds=SOCKET, retries=0),
            timeout=14,
            trust_env=False,
        ) as client:
            response = await client.post(
                route, json=dict(session=session, lang=lang, **data)
            )
            response.raise_for_status()
            return response.json()
    except (ValueError, httpx.HTTPError):
        return {"state": "unknown" if route == "/answer" else "invalid"}


def describe(reply, lang):
    from domains.spreeair.service import phrase

    def tr(en, de):
        return phrase(lang, en, de)

    state = reply["state"]
    if state == "offer":
        return (
            tr("Fictional competition. ", "Fiktiver Wettbewerb. ")
            + reply["question"]
            + tr(
                " Reply “Yes, please” or “No”.",
                " Antworte mit „Ja, bitte“ oder „Nein“.",
            )
        )
    if state == "confirmed":
        return (
            tr("Confirmed rebooking", "Umbuchung bestätigt") + " · " + reply["number"]
        )
    return {
        "absent": tr(
            "No submission is recorded for this passenger here.",
            "Hier wurde für diesen Passagier keine Umbuchung eingereicht.",
        ),
        "pending": tr(
            "Processing. Please check the status later. Do not resubmit.",
            "In Bearbeitung. Bitte später den Status prüfen. Nicht erneut absenden.",
        ),
        "unknown": tr(
            "Outcome unknown. Ask staff to check it. Do not resubmit.",
            "Ergebnis unklar. Bitte vom Service prüfen lassen. Nicht erneut absenden.",
        ),
        "rejected": tr(
            "The airline rejected the change. Check alternatives.",
            "Die Airline hat abgelehnt. Bitte Alternativen prüfen.",
        ),
        "invalid": tr(
            "No change submitted. Check current availability and request a new offer.",
            "Keine Änderung gesendet. Bitte Verfügbarkeit prüfen und ein neues Angebot anfordern.",
        ),
    }[state]


if __name__ == "__main__":
    os.umask(0o077)
    # Provision this DB once, separately. A missing ledger must never reset a hold.
    if not DB.is_file():
        raise SystemExit("Missing rebooking ledger")
    record("")
    web.run_app(create(), path=SOCKET, access_log=None, print=None)
