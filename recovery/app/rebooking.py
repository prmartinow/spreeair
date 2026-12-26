"""Private, one-replica competition agent. No TCP listener or team key."""

import asyncio
import hashlib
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

from adapters.graph import Summaries
from domains.spreeair.assistance import eligible_time, valid_goals
from domains.spreeair.cases import ROLES
from domains.spreeair.service import phrase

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


def scope(role):
    return f"{role.subject}/{role.original}/{os.getenv('SPREEAIR_SCENARIO_DATE', '')}"


def index_request(db, role, operation):
    # Index the original intent in the same transaction. The journal remains
    # authoritative through restarts, late receipts and rollback.
    db.execute(
        "INSERT INTO directory VALUES(?,?,?)",
        (operation, scope(role), int(time.time())),
    )


def history(role):
    # Local synthetic events only. Don't resolve identities, refresh inventory,
    # expose flight numbers, or export any part of the private case summary.
    with closing(sqlite3.connect(DB, timeout=0)) as db:
        rows = db.execute(
            """SELECT d.at, 'booking_' || o.state FROM directory d
               JOIN operations o ON o.id=d.id WHERE d.scope=? AND
               o.state IN ('confirmed','pending','unknown','rejected')
               UNION ALL
               SELECT d.at, 'callback_' || c.state FROM directory d
               JOIN callbacks c ON c.id=d.id WHERE d.scope=? AND
               c.state IN ('requested','pending','unknown','rejected')
               ORDER BY 1""",
            (scope(role), scope(role)),
        )
        return [{"at": at, "change": change} for at, change in rows]


def reserve(operation, person, flight, role):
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
        index_request(db, role, operation)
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
        and person.get("aktion", "umbuchung") == "umbuchung"
        and person.get("flugId", fid) == fid
        and person.get("passagierId", person["id"]) == person["id"]
        and person.get("neuerFlug", number) == number
        and (
            state == "confirmed" or (reference and person.get("vorgangId") == reference)
        )
        and (not reference or person.get("vorgangId", reference) == reference)
    ):
        return outcome(op, "confirmed") | {"number": number}
    return {"state": "pending" if state == "pending" else "unknown"}


def callback_record(passenger):
    with closing(sqlite3.connect(DB)) as db:
        return db.execute(
            "SELECT state FROM callbacks WHERE passenger=?", (passenger,)
        ).fetchone()


def save_callback(op, state, reference=None):
    with closing(sqlite3.connect(DB)) as db, db:
        db.execute(
            "UPDATE callbacks SET state=?, reference=coalesce(reference,?) WHERE id=?",
            (state, reference, op),
        )
    return {"state": "callback_" + state}


def case_key(role, person):
    scope = f"{role.subject}/{role.original}/{person['id']}/{os.getenv('SPREEAIR_SCENARIO_DATE', '')}"
    return hashlib.sha256(scope.encode()).hexdigest()


def summary(store, role, p, changes):
    if not valid_goals(changes):
        raise ValueError()
    case = case_key(role, p)
    old = store.read(case)
    goals = {k: v for k, v in (old["goals"] | changes).items() if v}
    if goals != old["goals"]:
        store.update(case, old["revision"], goals=goals)
    return goals


async def callback_offer(api, person, goals, language, operation, status, previous):
    existing = callback_record(person["id"])
    if existing or status:
        return {"state": "callback_" + (existing[0] if existing else "absent")}
    reason = "Beschwerde" if goals.get("complaint") else "Reiseberatung"
    facts = [
        f"Streik, Flug {person['ursprungsflug']} nach {person['ziel']}. Ersatzreise bitte prüfen."
    ]
    if (
        goals.get("connection")
        or person.get("anschlussInfo")
        or person.get("sonderstatus") == "ANSCHLUSS"
    ):
        facts.append("Anschluss gefährdet.")
    if goals.get("bags"):
        facts.append("Gepäckfrage offen.")
    if goals.get("day") in ("today", "tomorrow"):
        facts.append(
            "Flugwunsch heute." if goals["day"] == "today" else "Flugwunsch morgen."
        )
    if before := goals.get("before"):
        facts.append(f"Abflug vor {before} Uhr (Berlin).")
    window = goals.get("window")
    if window:
        facts.append(
            "Rückrufwunsch vormittags (Berlin)."
            if window == "am"
            else "Rückrufwunsch nachmittags (Berlin)."
        )
    row = record(person["id"])
    if row:
        state = reconcile(person, row)["state"]
        facts.append(
            {
                "confirmed": "Umbuchung bestätigt. Aktuellen Reiseplan berücksichtigen.",
                "pending": "Umbuchung in Bearbeitung. Beleg prüfen, nicht erneut senden.",
                "unknown": "Umbuchung unklar. Beleg prüfen, nicht erneut senden.",
                "rejected": "Umbuchung abgelehnt. Alternativen prüfen.",
            }[state]
        )
    elif previous and re.fullmatch(r"SPR[0-9]{1,5}", previous):
        facts.append(
            f"{previous} angefragt, keine Buchung ausgelöst. Verfügbarkeit neu prüfen."
        )
    result = await api.vorbereiten(
        "rueckruf", grund=reason, zusammenfassung=" ".join(facts)
    )
    if result["status"] != "bestaetigung_noetig":
        return {"state": "callback_invalid"}
    question = result["frage_en" if language == "en" else "frage"]
    if window:
        when = {"am": ("morning", "vormittags"), "pm": ("afternoon", "nachmittags")}[
            window
        ]
        question = (
            f"Shall I request a fictional callback with a preference for the {when[0]}, Berlin time?"
            if language == "en"
            else f"Soll ich einen fiktiven Rückruf mit dem Wunsch {when[1]} nach Berliner Zeit anfordern?"
        )
    return {"state": "offer", "operation": operation, "question": question}


class Booking(Partner):
    async def _submit(self, proposal):
        if set(proposal.body) != {
            "umbuchung": {"passagierId", "flugId"},
            "rueckruf": {"passagierId", "grund", "zusammenfassung"},
        }.get(proposal.action):
            raise PermissionError()
        return await super()._submit(proposal)


async def prepare(api, role, number, language, operation, store, changes):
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
    goals = summary(store, role, p, changes)
    prior = store.read(case_key(role, p))
    if number == "context":
        row = record(p["id"])
        callback = callback_record(p["id"])
        booking = reconcile(p, row) if row else None
        notes = []
        if booking:
            notes.append(describe(booking, language))
        if callback:
            notes.append(describe({"state": "callback_" + callback[0]}, language))
        elif prior.get("escalation") == "callback":
            notes.append(
                phrase(
                    language,
                    "Previous callback enquiry unfinished. Request a fresh review to continue.",
                    "Frühere Rückrufanfrage offen. Bitte bei Bedarf erneut besprechen.",
                )
            )
        return {
            "resume": " ".join(notes),
            "state": "context",
            "stranded": p["status"] == "GESTRANDET" and not p.get("aktuellerFlug"),
            "onward": bool(
                p.get("anschlussInfo") or p.get("sonderstatus") == "ANSCHLUSS"
            ),
            "goals": goals,
            "question": prior.get("question", "") if not row else "",
            "previous_departure": prior.get("constraint", "")
            if not row and prior.get("question")
            else "",
            "held": bool(row and row[3] != "rejected"),
        }
    if number in ("callback", "callback_status"):
        return await callback_offer(
            api,
            p,
            goals,
            language,
            operation,
            number == "callback_status",
            prior.get("question"),
        )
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
    day = goals.get("day", "either")
    if not eligible_time(api._departure(f), goals):
        return {"state": "conflict"}
    if day != "either" and (api._departure(f).date() - api._day(None)).days != int(
        day == "tomorrow"
    ):
        return {"state": "conflict"}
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
    if not DB.is_file():
        raise RuntimeError("Missing rebooking ledger")
    record("")
    with closing(sqlite3.connect(DB)) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS callbacks(
        id TEXT PRIMARY KEY, passenger TEXT UNIQUE NOT NULL, state TEXT NOT NULL, reference TEXT)""")
        db.execute("""CREATE TABLE IF NOT EXISTS directory(
            id TEXT PRIMARY KEY, scope TEXT NOT NULL, at INTEGER NOT NULL)""")
    store = Summaries(DB.with_name("case-summaries.sqlite"))

    async def handle(req):
        data = await req.json()
        if not isinstance(data, dict):
            return {"state": "invalid"}
        if req.path == "/offer" and data.get("number") == "history":
            role = next((r for r in ROLES if r.subject == data["role"]), None)
            if (
                not role
                or data["lang"] not in ("de", "en")
                or set(data) - {"session", "role", "lang", "number"}
            ):
                return {"state": "invalid"}
            return {"state": "history", "history": history(role)}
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
                if session != data["session"] or lang != data["lang"]:
                    return {"state": "invalid"}
                token, proposal = api._pending
                if clear_consent(data["text"], proposal.action) or data["text"].strip(
                    " .!"
                ).casefold() in ("no", "nein", "cancel", "abbrechen"):
                    key = api.summary_key
                    prior = store.read(key)
                    if proposal.action == "rueckruf":
                        store.update(key, prior["revision"], escalation="")
                    elif prior.get("question") == proposal.flight["flugNr"].replace(
                        " ", ""
                    ):
                        store.update(key, prior["revision"], question="", constraint="")
                if not clear_consent(data["text"], proposal.action):
                    return {"state": "invalid"}
                op = data["operation"]

                callback = proposal.action == "rueckruf"
                save = save_callback if callback else outcome

                def reserve_once():
                    if not callback:
                        return reserve(op, api._person, proposal.flight, api.role)
                    with closing(sqlite3.connect(DB, timeout=0)) as db, db:
                        db.execute(
                            "INSERT INTO callbacks VALUES(?,?,'unknown',NULL)",
                            (op, api._person["id"]),
                        )
                        index_request(db, api.role, op)
                    return True

                def submit():
                    transport = req.transport
                    return (
                        transport is not None
                        and not transport.is_closing()
                        and api._active()
                        and reserve_once()
                    )

                api.on_pending = lambda reference: save(op, "pending", reference)
                result = await api.bestaetigen(token, True, still_confirmed=submit)
                if callback:
                    if result["status"] == "erfolg":
                        return save_callback(
                            op, "requested", result["beleg"]["rueckrufId"]
                        )
                    if result.get("http_status"):
                        return save_callback(op, "rejected")
                    if result.get("in_bearbeitung"):
                        return save_callback(op, "pending")
                    return {
                        "state": "callback_unknown"
                        if result["status"] == "unklar"
                        else "callback_invalid"
                    }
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
        if not role or not re.fullmatch(
            r"(?:SPR\d{1,5}|callback|callback_status|context)?", data["number"]
        ):
            return {"state": "invalid"}
        api = Booking._local("/connector/partner.sock", True)
        op = uuid4().hex
        try:
            result = await prepare(
                api,
                role,
                data["number"],
                data["lang"],
                op,
                store,
                data.get("changes", {}),
            )
            if result and result["state"] == "offer":
                api.deadline = time.monotonic() + 35
                api.role = role
                key = api.summary_key = case_key(role, api._person)
                field = (
                    {
                        "question": data["number"],
                        "constraint": api._departure(api._pending[1].flight).strftime(
                            "%d.%m.%Y %H:%M"
                        ),
                    }
                    if data["number"].startswith("SPR")
                    else {"escalation": "callback"}
                )
                store.update(key, store.read(key)["revision"], **field)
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
        store.db.close()
        for api, _, _ in offers.values():
            await api.aclose()

    app.on_cleanup.append(cleanup)
    return app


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
        "conflict": tr(
            "This flight conflicts with your day or departure time. Say ‘either day’ or ‘any time’ to change the search.",
            "Tag oder Abflugzeit passt nicht. Mit „beide Tage“ oder „Uhrzeit egal“ die Suche ändern.",
        ),
        "callback_absent": tr(
            "No callback request on file.", "Keine Rückrufanfrage vorhanden."
        ),
        "callback_requested": tr(
            "Fictional callback requested. No time assigned. No real call will be made.",
            "Fiktiver Rückruf angefragt. Kein Termin zugewiesen. Es erfolgt kein echter Anruf.",
        ),
        "callback_pending": tr(
            "Callback pending. No time assigned. Do not resubmit.",
            "Rückruf in Bearbeitung. Kein Termin zugewiesen. Nicht erneut anfordern.",
        ),
        "callback_unknown": tr(
            "Callback unconfirmed. Ask staff to check it. Do not resubmit.",
            "Rückruf ungeklärt. Vom Service prüfen lassen. Nicht erneut anfordern.",
        ),
        "callback_invalid": tr("No callback submitted.", "Kein Rückruf angefordert."),
        "callback_rejected": tr(
            "Callback declined. Contact the service desk.",
            "Rückruf abgelehnt. Bitte den Service kontaktieren.",
        ),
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
    web.run_app(
        create(), path=SOCKET, access_log=None, print=None, handler_cancellation=True
    )
