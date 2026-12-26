import asyncio

import pytest

from adapters import journal
from app.runtime import Runtime
from core.session import Denied


def enter(runtime):
    pages = runtime.pages
    page = pages.key(pages.admit())
    return runtime.open(pages.get(page), "chat", "en")


async def turn(x, text):
    x.message(text, x.sequence)
    if x.jobs:
        await asyncio.gather(*x.jobs)


def lines(x):
    return [e["value"] for e in x.events if e["kind"] == "assistant"]


def test_followup(tmp_path):
    journal.setup(tmp_path)

    async def case():
        runtime = Runtime(tmp_path, None)
        a, b = enter(runtime), enter(runtime)
        await turn(a, "Alex Winter 1991 Bremen")
        await turn(b, "Alex Winter 1991 Bremen")
        assert not b.record and a.record
        await turn(a, "my flight")
        assert a.goals.read()["question"] == "origin"
        await turn(a, "voucher")
        a.message("yes", 0)
        await asyncio.gather(*a.jobs)
        assert not journal.pending(tmp_path, a.call.case)
        await turn(a, "voucher")
        a.interrupt()
        await turn(a, "yes")
        assert not journal.pending(tmp_path, a.call.case)
        await turn(a, "voucher")
        await turn(a, "Yes but only if free")
        assert not journal.pending(tmp_path, a.call.case)
        await turn(a, "voucher")
        await turn(a, "yes")
        assert "confirmed" in lines(a)[-1]
        await turn(a, "Alex Winter 1991 Kiel")
        assert a.record.city == "Bremen" and "cannot share" in lines(a)[-1]
        a.search("Berlin")
        runtime.pages.end(a.call, logout=True)
        await a.finish()
        with pytest.raises(Denied):
            a.message("yes")
        runtime = Runtime(tmp_path, None)
        c = enter(runtime)
        assert not c.events and not c.goals.read()
        await turn(c, "status")
        assert "home city" in lines(c)[-1]
        await turn(c, "Alex Winter 1991 Bremen")
        assert c.goals.read()["question"] == "origin"
        assert not any("only if free" in str(e) for e in c.events)
        await turn(c, "status")
        assert "confirmed" in lines(c)[-1]
        await turn(c, "voucher")
        assert not c.offer
        with journal.connect(tmp_path / "authority") as db:
            assert db.execute("select count(*) from attempts").fetchone() == (1,)
        assert runtime.directory()[1]["history"] == []
        assert "only if free" not in str(runtime.directory())
        await c.finish()

    try:
        asyncio.run(case())
    finally:
        journal.DBOS.destroy()


def test_restart_requires_verification(tmp_path):
    async def run():
        first = Runtime(tmp_path, None)
        x = enter(first)
        await turn(x, "Alex Winter 1991 Bremen")
        await turn(x, "my flight")
        await turn(x, "rebook")
        assert x.offer
        saved = x.call
        await x.finish()
        second = Runtime(tmp_path, None)
        x = second.recover(saved, "en")
        assert x.reverify and not x.offer and not x.events
        assert x.booking() is None
        with pytest.raises(Denied):
            second.pages.check(saved)
        await turn(x, "yes")
        assert "home city" in lines(x)[-1]
        await turn(x, "Alex Winter 1991 Kiel")
        assert not x.record and x.reverify
        await turn(x, "Alex Winter 1991 Bremen")
        assert "departure airport" in lines(x)[-1]
        x.remind()
        assert len(lines(x)) == 3
        await turn(x, "BER")
        assert not x.goals.read()["question"]
        await x.finish()

    # Initialize the synthetic action tables without any external service.
    with journal.connect(tmp_path / "actions") as db:
        db.execute(
            "create table actions(id text,scope text,terms text,state text,receipt text)"
        )
    asyncio.run(run())


def test_multi_turn_same_name_and_conflicting_facts(tmp_path):
    async def run():
        app = Runtime(tmp_path, None)
        a, b = enter(app), enter(app)
        for x in (a, b):
            await turn(x, "Alex Winter")
            assert "birth year" in lines(x)[-1]
            await turn(x, "1991")
            assert "home city" in lines(x)[-1] and not x.record
        await turn(a, "Bremen")
        await turn(b, "Kiel")
        assert a.record.city == "Bremen" and b.record.city == "Kiel"
        c = enter(app)
        await turn(c, "Alex Winter 1991")
        await turn(c, "bags")
        await turn(c, "Kiel")
        assert not c.challenge.awaiting() and not c.record
        await turn(c, "Sam Lee 1995 Potsdam SP101")
        assert not c.record
        await turn(c, "Sam Lee 1995 Potsdam")
        assert c.record.name == "Sam Lee"

    journal.setup(tmp_path)
    try:
        asyncio.run(run())
    finally:
        journal.DBOS.destroy()


def test_callback_consent_and_history(tmp_path, monkeypatch):
    from domains.spreeair import service

    async def run():
        app = Runtime(tmp_path, None)
        x = enter(app)
        await turn(x, "Alex Winter 1991 Bremen")
        await turn(x, "callback status")
        assert "No request" in lines(x)[-1] and x.offer is None
        slot = "2027-03-27T10:00:00+01:00"
        monkeypatch.setattr(service, "next_callback", lambda: slot)
        await turn(x, "callback")
        assert "2027-03-27 10:00" in lines(x)[-1]
        slot = "2027-03-28T10:00:00+02:00"
        await turn(x, "yes")
        assert "review" in lines(x)[-1]
        assert not journal.pending(tmp_path, "trip1-callback")
        await turn(x, "callback")
        await turn(x, "yes")
        assert "2027-03-28 10:00 Europe/Berlin" in lines(x)[-1]
        assert app.directory()[0]["callback_at"] == slot
        assert app.directory()[1]["callback_at"] is None
        await turn(x, "voucher")
        await turn(x, "yes")
        slot = "2027-03-29T10:00:00+02:00"
        x.lang = "de"
        await turn(x, "Rückruf Status")
        assert "28.03.2027 10:00 Europe/Berlin" in lines(x)[-1]
        await x.finish()

    journal.setup(tmp_path)
    try:
        asyncio.run(run())
    finally:
        journal.DBOS.destroy()


def test_checked_alternatives(tmp_path):
    journal.setup(tmp_path)

    async def case():
        runtime = Runtime(tmp_path, None)
        a, b = enter(runtime), enter(runtime)
        await turn(a, "alternatives SP101")
        assert "home city" in lines(a)[-1]
        await turn(a, "Alex Winter 1991 Bremen")
        await turn(b, "Alex Winter 1991 Kiel")
        await turn(a, "alternatives SP102")
        assert "cannot share" in lines(a)[-1]
        await turn(a, "alternatives SP101 or SP102")
        assert "original flight" in lines(a)[-1]
        b.lang = "de"
        await asyncio.gather(
            turn(a, "alternatives SP101"), turn(b, "Alternativen SP102")
        )
        assert "Hamburg" in lines(a)[-1] and "SPR502" in lines(a)[-1]
        assert "Berlin ist SPR602" in lines(b)[-1] and "11:25" in lines(b)[-1]
        assert "SPR502" not in str(b.events) and "SPR602" not in str(a.events)
        assert not runtime.receiver.claims
        assert a.booking()["flight"] == "SPR502"
        assert b.booking()["flight"] == "SPR602"
        b.checked_option = ("SPR602", 0)
        assert b.booking()["flight"] is None
        b.idle.paused = True
        assert b.booking() is None
        await turn(a, "book it")
        assert "comparison only" in lines(a)[-1] and not a.offer
        assert not a.booking()["offer"]
        await turn(a, "yes")
        assert not journal.pending(tmp_path, a.call.case)
        await turn(a, "voucher")
        await turn(a, "yes")
        await turn(a, "alternatives SP101")
        assert "cannot share" in lines(a)[-1]
        await a.finish()
        await b.finish()

    try:
        asyncio.run(case())
    finally:
        journal.DBOS.destroy()


def test_superseded_inventory_and_outage(tmp_path):
    from domains.spreeair.competition import Unavailable

    journal.setup(tmp_path)

    async def case():
        runtime = Runtime(tmp_path, None)
        a = enter(runtime)
        await turn(a, "Alex Winter 1991 Kiel")
        async with a.speaker:
            a.message("alternatives SP102")
            await asyncio.sleep(0.05)
            assert a.goals.read()["goals"]["route"]["status"] == "ready"
            a.message("Hamburg and baggage")
        await asyncio.gather(*a.jobs)
        assert not any("SPR602" in s for s in lines(a))
        assert any("23 kg" in s for s in lines(a)) and any(
            "16:40" in s for s in lines(a)
        )

        async def offline(*args, **kwargs):
            raise Unavailable()

        runtime.receiver.reads.get = offline
        await turn(a, "alternatives SP102")
        assert "couldn’t verify" in lines(a)[-1]
        assert not a.offer
        await a.finish()

    try:
        asyncio.run(case())
    finally:
        journal.DBOS.destroy()
