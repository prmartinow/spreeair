"""Private agent integration over real Unix sockets against an offline airline."""

import asyncio
import json
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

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
        "voice",
        "voice_de",
        "voice_callback",
        "voice_resume",
        "voice_dashboard",
        "voice_advice",
        "voice_correction",
        "case_time",
        "case_resume",
        "callback_lost",
        "callback_refused",
        "voice_mismatch",
        "voice_early",
        "voice_ambiguous",
        "voice_interrupt",
        "voice_no_receipt",
        "voice_sid",
        "voice_stale",
        "voice_change",
        "voice_lost",
        "voice_cancel",
        "voice_disconnect",
        "voice_nospeech",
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
        if path == "rueckruf":
            data = json.loads(req.content)
            assert set(data) == {"grund", "zusammenfassung", "passagierId"}
            assert req.method == "POST" and data["passagierId"] == "P-1"
            assert (
                "Petra" not in data["zusammenfassung"]
                and len(data["zusammenfassung"]) >= 20
            )
            assert agent.callback_record("P-1") == ("unknown",)
            posts.append(path)
            if case == "callback_lost":
                raise httpx.ReadTimeout("unknown")
            if case == "callback_refused":
                return httpx.Response(409)
            return httpx.Response(201, json={"rueckrufId": "C-1"})
        assert path == "umbuchung" and req.method == "POST"
        assert json.loads(req.content) == {"passagierId": "P-1", "flugId": "F-23"}
        op = agent.record("P-1")
        assert op[3] == "unknown"
        posts.append(op[0])
        if case == "denied":
            return httpx.Response(409)
        p.update(status="UMGEBUCHT", aktuellerFlug="SPR 23", vorgangId="V-1")
        if case in ("lost", "voice_lost"):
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
        if uds in (agent.SOCKET, str(tmp_path / "voice.sock")):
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
            if case.startswith("voice"):
                await spoken_change(case, tmp_path, monkeypatch, posts, f)
                return
            if case == "browser":
                await check_chat(tmp_path, monkeypatch, posts)
                return
            if case == "case_time":
                chat.lang = "en"
                await turn(chat, "Petra Müller 1971 Leipzig")
                await turn(chat, "I need baggage and departure before 11:00")
                assert "No match" in lines(chat)[-1] and "Baggage" in lines(chat)[-1]
                await turn(chat, "Rebook SPR 23")
                assert "conflicts" in lines(chat)[-1] and not chat.decision
                await turn(chat, "Kein Gepäck, Uhrzeit egal")
                await chat.finish()
                await runner.cleanup()
                runner = await start()
                chat = enter(Runtime(tmp_path, None))
                chat.lang = "en"
                await turn(chat, "Petra Müller 1971 Leipzig")
                assert "SPR 23" in lines(chat)[-1] and "Baggage" not in lines(chat)[-1]
                assert not posts
                return
            if case in {"case_resume", "callback_lost", "callback_refused"}:
                chat.lang = "en"
                await turn(chat, "Petra Müller 1971 Leipzig")
                await turn(chat, "Today only, I have a complaint about baggage")
                assert "No match" in lines(chat)[-1] and "Baggage" in lines(chat)[-1]
                await turn(chat, "Rebook SPR 23")
                assert "conflicts" in lines(chat)[-1] and not chat.decision
                await chat.finish()
                await runner.cleanup()
                runner = await start()
                chat = enter(Runtime(tmp_path, None))
                chat.lang = "en"
                await turn(chat, "Callback")
                assert not chat.decision and "Baggage" not in lines(chat)[-1]
                await turn(chat, "Petra Müller 1971 Leipzig")
                assert "No match" in lines(chat)[-1] and "Baggage" in lines(chat)[-1]
                await turn(chat, "Either day")
                assert "SPR 23" in lines(chat)[-1]
                await turn(chat, "Callback in the afternoon")
                assert "afternoon" in lines(chat)[-1]
                assert chat.decision and "callback" in lines(chat)[-1]
                await turn(chat, "No")
                assert not posts
                await turn(chat, "Callback")
                await turn(chat, "Yes, please")
                outcome = {
                    "case_resume": "No time assigned",
                    "callback_lost": "unconfirmed",
                    "callback_refused": "declined",
                }[case]
                assert outcome in lines(chat)[-1]
                await runner.cleanup()
                runner = await start()
                await turn(chat, "Either day")
                assert outcome in lines(chat)[-1]
                await turn(chat, "Callback status")
                assert outcome in lines(chat)[-1]
                await turn(chat, "Callback")
                assert not chat.decision and posts == ["rueckruf"]
                assert agent.record("P-1") is None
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


async def spoken_change(case, tmp_path, monkeypatch, posts, flight):
    from adapters import spoken
    from adapters.native import NativeSession
    from app import browser_voice

    path = str(tmp_path / "voice.sock")
    monkeypatch.setattr(browser_voice, "DESK", path)
    monkeypatch.setattr(spoken, "SOCKET", path)
    sids = ["PA_a", "PA_b"]
    lang = "de" if case == "voice_de" else "en"
    desk = spoken.SpokenDesk(lambda: True, language=lambda: lang, sids=sids)
    voice = browser_voice.BrowserVoice("preview")
    events = []

    class Browser:
        async def send_json(self, msg):
            events.append(msg)
            if "played" in msg:
                if case == "voice_no_receipt":
                    voice.offer.playout.clear()
                else:
                    assert voice.offer.playout.observe(msg["played"])

    voice.offer = browser_voice.VoiceOffer(Browser(), sids, lang, lambda: True)
    native = NativeSession(time.monotonic() + 60, lambda: True, desk.receive)
    native.spoken = True

    def say(text, role="user", interrupted=False, start=None):
        if role == "user":
            native._speech(SimpleNamespace(new_state="speaking"))
        native._item(
            SimpleNamespace(
                item=SimpleNamespace(
                    role=role,
                    text_content=text,
                    interrupted=interrupted,
                    metrics={"started_speaking_at": start or time.time()},
                )
            )
        )

    server = voice.desk_socket(None)
    await anext(server)
    try:
        advice = []
        if case in {"voice_dashboard", "voice_advice", "voice_correction"}:
            desk.session = SimpleNamespace(
                user_state="listening",
                agent_state="listening",
                current_speech=None,
                wait_for_idle=lambda: asyncio.sleep(0),
                say=lambda value, **kwargs: advice.append(value),
            )
        say("Petra Müller 1971 Leipzig")
        if case == "voice_correction":
            old = desk.investigation
            say("Today only")
            assert "No match" in await desk.options()
            assert old.cancelled() and not advice and not posts
            return
        if case == "voice_advice":
            await desk.investigation
            assert not advice
            say("I will check.", role="assistant")
            await desk.nudge
            assert len(advice) == 1 and "SPR 23" in advice[0] and not posts
            return
        assert "SPR 23" in await desk.options()
        if case == "voice_dashboard":
            say("Let me check", role="assistant")
            await desk.delivery
            assert {item.get("event") for item in events} >= {
                "caller",
                "assistant",
                "investigation",
                "goals",
                "case",
                "latency",
                "result",
            }
            assert not advice and not posts and not desk.nudge
            with pytest.raises(web.HTTPForbidden):
                await voice.offer.turn(
                    {
                        "sids": ["PA_wrong", "PA_b"],
                        "lang": lang,
                        "event": "caller",
                        "value": "hidden",
                    }
                )
            with pytest.raises(web.HTTPForbidden):
                await voice.offer.turn(
                    {"sids": sids, "lang": lang, "event": "played", "value": "hidden"}
                )
            assert "hidden" not in str(events)
            desk.event("caller", "my password is hidden")
            await desk.delivery
            assert "hidden" not in str(events)
            return
        if case == "voice_callback":
            native._speech(SimpleNamespace(new_state="away"))
            await asyncio.gather(*desk.signals)
            assert events[-1] == {"signal": "quiet"}
            say("Please call me back")
            await asyncio.gather(*desk.signals)
            assert events[-1] == {"signal": "resume"}
            question = await desk.options()
            assert "callback" in question and not posts
            say(events[-1]["offer"], role="assistant")
            await desk.render
            say("Yes, please.")
            assert "No time assigned" in await desk.options()
            say("Callback status")
            assert "No time assigned" in await desk.options()
            assert posts == ["rueckruf"]
            return
        if case == "voice_resume":
            say("Rebook SPR 23.")
            assert "SPR 23" in await desk.options()
            native._state(SimpleNamespace(new_state="speaking"))
            say("Stop.")
            await asyncio.gather(*desk.signals)
            assert events[-1] == {"signal": "interrupt"} and not desk.offer
            say("Yes, please.")
            assert "fresh offer" in await desk.options()
            assert not posts
            return
        if case == "voice_sid":
            desk.sids = ["PA_x", "PA_b"]
        say("Umbuchen auf SPR 23." if lang == "de" else "Rebook S P R 23.")
        result = await desk.options()
        assert not posts
        if case == "voice_sid":
            assert not events and not desk.offer
            return
        question = events[-1]["offer"]
        assert question in result and "11:00" in question
        assert "SPR 23" in question
        before = time.time()
        assert await desk.options() == spoken.SUPERSEDED
        if case != "voice_early":
            say(
                question.replace("11:00", "10:00")
                if case == "voice_mismatch"
                else question,
                "assistant",
                interrupted=case == "voice_interrupt",
            )
            if desk.render:
                await desk.render
        if case == "voice_disconnect":
            desk.release()
            assert not posts and not agent.record("P-1")
            return
        if case == "voice_nospeech":
            desk.receive("started_at", time.time())
            desk.receive("caller", "Yes, please")
            await desk.options()
            assert not posts and not agent.record("P-1")
            return
        if case == "voice_change":
            flight["freiePlaetze"] = 0
        assert not posts
        say(
            {
                "voice_de": "Ja, bitte!",
                "voice_ambiguous": "Yes, please, but tomorrow",
                "voice_cancel": "No",
            }.get(case, "Yes, please."),
            start=before if case == "voice_stale" else None,
        )
        result = await desk.options()
        if case in ("voice", "voice_de", "voice_lost"):
            assert len(posts) == 1
            assert (
                "unknown"
                if case == "voice_lost"
                else "bestätigt"
                if lang == "de"
                else "Confirmed"
            ) in result
            assert events[-1] == {"outcome": result}
            say("Yes, please.")
            await desk.options()
            assert len(posts) == 1
        else:
            assert not posts and not agent.record("P-1")
    finally:
        desk.release()
        if desk.delivery:
            await asyncio.gather(desk.delivery, return_exceptions=True)
        voice.offer.close()
        await server.aclose()
