"""Private agent integration over real Unix sockets against an offline airline."""

import asyncio
import json
from datetime import datetime, timedelta

import httpx
import pytest
from aiohttp import web

from app import rebooking as agent
from app.runtime import Runtime
from domains.spreeair.receiver import BERLIN
from tests.test_runtime import enter, lines, turn


@pytest.mark.parametrize(
    "case",
    [
        "ok",
        "browser",
        "simulation",
        "ambiguous",
        "stale",
        "sold",
        "delay",
        "policy",
        "lost",
        "denied",
        "pending",
        "conflict",
        "restart",
        "double",
        "language",
        "expiry",
    ],
)
def test_changes(case, tmp_path, monkeypatch):
    monkeypatch.setenv("SPREEAIR_COMPETITION", "rebook")
    monkeypatch.setattr("adapters.desk.CLAIMS", tmp_path)
    (tmp_path / "role3").touch()
    monkeypatch.setattr(agent, "DB", tmp_path / "operations")
    monkeypatch.setattr(agent, "SOCKET", str(tmp_path / "desk"))
    agent.initialize()
    transport = httpx.AsyncHTTPTransport
    posts = []
    p = {
        "id": "P-1",
        "vorname": "Petra",
        "nachname": "Müller",
        "geburtsjahr": 1971,
        "wohnort": "Leipzig",
        "ziel": "MUC",
        "status": "GESTRANDET",
        "ursprungsflug": "spr- 21",
    }
    f = {
        "id": "F-23",
        "flugNr": "SPR 23",
        "ziel": "MUC",
        "stat": "OK",
        "freiePlaetze": 3,
        "prioPlaetze": 2,
        "datum": (datetime.now(BERLIN).date() + timedelta(days=1)).isoformat(),
        "abflug": "11:00",
    }
    rules = {"version": "v3", "regeln": ["test"]}

    if case == "simulation":
        monkeypatch.setenv("SPREEAIR_SCENARIO_DATE", "2026-12-16")
        f["datum"] = "2026-12-17"

    def airline(req):
        path = req.url.path.removeprefix("/api/v1/")
        assert (
            req.headers["connection"] == "close" and "X-SpreeAir-Key" not in req.headers
        )
        if req.method == "GET":
            return httpx.Response(
                200,
                json={
                    "passagiere": {"treffer": [p]},
                    "passagiere/P-1": p,
                    "regeln": rules,
                    "lage": {"meldungen": []},
                    "fluege": {"fluege": [f]},
                    "fluege/F-23": f,
                }[path],
            )
        assert path == "umbuchung" and req.method == "POST"
        assert json.loads(req.content) == {"passagierId": "P-1", "flugId": "F-23"}
        op = agent.record("P-1")
        assert op[3] == "unknown"
        posts.append(op[0])
        if case == "denied":
            return httpx.Response(409)
        p.update(status="UMGEBUCHT", aktuellerFlug="SPR 23", vorgangId="V-1")
        if case == "lost":
            raise httpx.ReadTimeout("after commit")
        if case == "conflict":
            p["vorgangId"] = "V-2"
        return httpx.Response(
            200,
            json={
                "status": "PENDING" if case == "pending" else "OK",
                "vorgangId": "V-1",
                "passagierId": p["id"],
                "neuerFlug": "SPR 23",
            },
        )

    def route(*, uds, retries):
        assert retries == 0
        if uds == agent.SOCKET:
            return transport(uds=uds)
        assert uds in ("/competition/reads.sock", "/connector/partner.sock")

        def handle(req):
            assert req.method == "GET" or uds == "/connector/partner.sock"
            return airline(req)

        return httpx.MockTransport(handle)

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", route)

    async def start():
        runner = web.AppRunner(agent.create())
        await runner.setup()
        await web.UnixSite(runner, agent.SOCKET).start()
        return runner

    async def run():
        runner = await start()
        chat = enter(Runtime(tmp_path, None))
        try:
            if case == "browser":
                await check_chat(tmp_path, monkeypatch, posts)
                return
            await turn(chat, "Rebook SPR 23")
            assert not chat.decision
            await turn(chat, "Petra Müller 1971 Leipzig")
            assert "SPR 23" in lines(chat)[-1]
            await turn(chat, "Rebook SPR 23")
            assert (
                "11:00" in lines(chat)[-1]
                and "free of charge" in lines(chat)[-1]
                and not posts
            )
            token = chat.decision[0]
            if case == "delay":
                f.update(stat="DLY", verspaetungMin=15)
            if case == "sold":
                f.update(freiePlaetze=2)
            if case == "policy":
                rules["regeln"].append("new")
            if case == "restart":
                await runner.cleanup()
                runner = await start()
            if case == "language":
                chat.lang = "de"
            if case == "expiry":
                await chat.close()
                await chat.connect()
            if case == "stale":
                chat.message("yes", chat.sequence - 1)
                await asyncio.gather(*chat.jobs)
            else:
                await turn(
                    chat, "yes, but tomorrow" if case == "ambiguous" else "Yes, please"
                )
            if case in {
                "ambiguous",
                "delay",
                "policy",
                "sold",
                "stale",
                "restart",
                "language",
                "expiry",
            }:
                assert not posts and not agent.record("P-1")
                return
            assert posts == [token]
            if case in ("conflict", "lost"):
                assert "unknown" in lines(chat)[-1]
            elif case == "denied":
                assert "rejected" in lines(chat)[-1]
            else:
                assert "Confirmed" in lines(chat)[-1]
            assert (
                await agent.ask(chat.call.thread, "en", operation=token, text="yes")
            )["state"] == "invalid"
            await runner.cleanup()
            runner = await start()
            if case == "double":
                p.update(status="GESTRANDET", aktuellerFlug=None)
            await turn(chat, "Status")
            if case in ("conflict", "lost", "double"):
                assert "unknown" in lines(chat)[-1]
            elif case != "denied":
                assert "Confirmed" in lines(chat)[-1]
            await turn(chat, "Rebook SPR 23")
            await turn(chat, "Yes")
            assert posts == [token]
        finally:
            await chat.finish()
            await runner.cleanup()

    asyncio.run(run())


async def check_chat(tmp_path, monkeypatch, posts):
    import secrets

    from aiohttp.test_utils import TestClient, TestServer

    from app.runtime import Interaction
    from app.server import build

    completed = asyncio.Queue()
    spawn = Interaction.spawn

    def track(self, job):
        task = spawn(self, job)
        completed.put_nowait(task)
        return task

    monkeypatch.setattr(Interaction, "spawn", track)
    password = secrets.token_urlsafe(16)
    headers = {"Host": "demo.p12w.xyz", "Origin": "https://demo.p12w.xyz"}
    async with TestClient(TestServer(build(tmp_path, password, demo=True))) as browser:

        async def post(op, **kw):
            result = await browser.post("/spreeair/api/" + op, json=kw, headers=headers)
            assert result.status == 200
            return await result.json()

        entry = await post("entry", password=password)
        assert entry["rebook"]
        headers["X-Page"] = entry["page"]
        session = await post(
            "start", generation=0, mode="chat", lang="de", consent=True
        )
        gen = session["generation"]

        async def message(text, seen):
            await post("message", generation=gen, text=text, seen=seen, lang="de")
            await completed.get_nowait()
            data = await post("events", generation=gen)
            return data["events"][-1], data["delivery"]

        first, _ = await message("Petra Müller 1971 Leipzig", 0)
        offer, receipt = await message("Umbuchen SPR 23", first["id"])
        assert "kostenlos" in offer["value"] and receipt
        refused, _ = await message("Ja, bitte", offer["id"])
        assert not posts
        second, fresh = await message("Umbuchen SPR 23", refused["id"])
        assert fresh and fresh != receipt
        result, _ = await message("Ja, bitte", [second["id"], fresh])
        assert len(posts) == 1 and "bestätigt" in result["value"]
        await post("logout", generation=gen)
