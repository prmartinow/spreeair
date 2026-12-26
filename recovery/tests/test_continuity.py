"""Private history projections and interrupted handoffs without provider traffic."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiohttp import web

from app import rebooking as agent
from domains.spreeair.cases import ROLES


def test_directory(tmp_path, monkeypatch):
    role = ROLES[2]
    monkeypatch.setattr(agent, "DB", tmp_path / "ledger")
    monkeypatch.setattr(agent, "SOCKET", str(tmp_path / "directory.sock"))
    monkeypatch.setenv("SPREEAIR_SCENARIO_DATE", "2026-12-16")

    def deny(*args):
        raise AssertionError("directory must never open the airline connector")

    monkeypatch.setattr(agent.Booking, "_local", deny)
    agent.initialize()

    async def run():
        runner = web.AppRunner(agent.create())
        await runner.setup()
        await web.UnixSite(runner, agent.SOCKET).start()
        try:
            person = {
                "id": "private",
                "ursprungsflug": role.original,
                "status": "UMGEBUCHT",
                "aktuellerFlug": "SPR 23",
                "vorgangId": "matched",
            }
            agent.reserve(
                "booking-id", person, {"id": "F-23", "flugNr": "SPR 23"}, role
            )
            agent.outcome("booking-id", "pending", "matched")
            row = agent.record("private")
            assert (
                agent.reconcile({**person, "aktion": "rueckruf"}, row)["state"]
                == "pending"
            )
            assert (
                agent.reconcile({**person, "vorgangId": "wrong"}, row)["state"]
                == "pending"
            )
            assert agent.history(role)[0]["change"] == "booking_pending"
            assert agent.reconcile(person, row)["state"] == "confirmed"
            with agent.closing(agent.sqlite3.connect(agent.DB)) as db, db:
                db.execute(
                    "INSERT INTO callbacks VALUES ('cb','private','unknown',NULL)"
                )
                agent.index_request(db, role, "cb")
            agent.save_callback("cb", "requested", "secret")
            response = await agent.ask(
                "directory", "en", role=role.subject, number="history"
            )
            events = response["history"]
            assert all(
                set(r) == {"at", "change"} and isinstance(r["at"], int) for r in events
            )
            assert sorted(r["change"] for r in events) == [
                "booking_confirmed",
                "callback_requested",
            ]
            assert agent.history(ROLES[1]) == []
            assert (
                await agent.ask(
                    "directory",
                    "de",
                    role=role.subject,
                    number="history",
                    changes={"bags": True},
                )
            )["state"] == "invalid"
            monkeypatch.setenv("SPREEAIR_SCENARIO_DATE", "different")
            assert not agent.history(role)
        finally:
            await runner.cleanup()

    asyncio.run(run())


def test_callback_context(tmp_path, monkeypatch):
    monkeypatch.setattr(agent, "DB", tmp_path / "ledger")
    agent.initialize()
    app = agent.create()
    role = ROLES[2]
    person = {
        "id": "P1",
        "ziel": role.destination,
        "ursprungsflug": role.original,
        "status": "GESTRANDET",
    }
    api = SimpleNamespace(
        suche=AsyncMock(return_value={"status": "geburtsjahr_noetig"}),
        verifiziere=AsyncMock(return_value={"status": "ok"}),
        _person=person,
        vorbereiten=AsyncMock(
            return_value={
                "status": "bestaetigung_noetig",
                "frage_en": "Request callback?",
            }
        ),
    )
    key = agent.case_key(role, person)
    store = agent.Summaries(tmp_path / "summary")
    store.update(
        key,
        0,
        question="SPR23",
        goals={"connection": True, "bags": True},
        escalation="callback",
    )
    store.db.close()
    store = agent.Summaries(tmp_path / "summary")

    async def run():
        api.verifiziere.return_value = {"status": "denied"}
        assert await agent.prepare(api, role, "context", "en", "x", store, {}) is None
        api.verifiziere.return_value = {"status": "ok"}
        context = await agent.prepare(api, role, "context", "en", "x", store, {})
        assert "unfinished" in context["resume"] and context["question"] == "SPR23"
        result = await agent.prepare(
            api, role, "callback", "en", "x", store, {"window": "pm"}
        )
        assert result["state"] == "offer"
        summary = api.vorbereiten.call_args.kwargs["zusammenfassung"]
        assert all(
            w in summary for w in ("SPR23", "Gepäck", "Anschluss", "nachmittags")
        )
        assert role.name not in summary and not agent.history(role)
        store.db.close()
        await app.cleanup()

    asyncio.run(run())
