"""Exercise the private ranked adviser and call boundaries with no provider."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import web

from adapters.desk import VoiceDesk
from adapters.spoken import SpokenDesk
from app import adviser
from app.browser_voice import VoiceOffer
from tests.test_adviser import CASE

INVENTORY = {"matches": "many", "later": True, "rail": False, "earlier": False}


def test_ranked_project():
    facts = adviser.project(CASE, INVENTORY)
    assert list(facts) == [
        "day",
        "deadline",
        "connection",
        "bags",
        "complaint",
        "matches",
        "later",
        "rail",
        "earlier",
        "choices",
    ]
    assert facts["choices"] == ["baggage", "timing", "day", "first", "compare", "later"]
    assert adviser.recommendations("compare,baggage", facts) == ["compare", "baggage"]
    for bad in [
        "rail",
        "compare,compare",
        "first,later,day,baggage",
        "first, none",
        "none,day",
        "approve",
    ]:
        with pytest.raises(ValueError):
            adviser.recommendations(bad, facts)
    assert not adviser.project(CASE, dict(INVENTORY, passenger="not allowed"))
    assert not adviser.project(CASE, dict(INVENTORY, later=1))
    assert not adviser.project({**CASE, "held": True}, INVENTORY)


def test_web_plan(monkeypatch):
    async def verify():
        model = adviser.LUNA
        monkeypatch.setenv("SPREEAIR_PLANNERS", model)
        monkeypatch.setattr(adviser, "available", lambda: [model])
        monkeypatch.setattr("app.rebooking.ask", AsyncMock(return_value=CASE))
        choose = AsyncMock(return_value="compare,baggage")
        monkeypatch.setattr(adviser, "choose", choose)
        ws = AsyncMock()
        desk = VoiceOffer(ws, ["a", "b"], "en", lambda: True, model)

        def turn(**kw):
            return desk.turn({"sids": ["a", "b"], "lang": "en", **kw})

        ctx = await turn(role="role1", number="context")
        assert not choose.await_count
        version = ctx["planning_version"]
        answer = await turn(plan=INVENTORY, version=version)
        assert answer["guidance"].startswith("Compare")
        assert "baggage" in answer["guidance"]
        assert choose.await_args.args == (model, adviser.project(CASE, INVENTORY))
        with pytest.raises(web.HTTPForbidden):
            await turn(plan=INVENTORY, version=version)
        ctx = await turn(role="role1", number="context")
        await turn(event="audio", value="speech")
        with pytest.raises(web.HTTPForbidden):
            await turn(plan=INVENTORY, version=ctx["planning_version"])
        assert choose.await_count == 1 and not desk.ready
        await turn(signal="quiet")
        assert not ws.close.await_count
        await turn(signal="quiet")
        assert ws.close.await_count == 1
        desk.close()

    asyncio.run(verify())


def test_independent_question_and_idle(monkeypatch):
    async def verify():
        monkeypatch.setenv("SPREEAIR_COMPETITION", "read")
        desk = SpokenDesk(lambda: True, language=lambda: "en", sids=["a", "b"])
        desk.exchange = AsyncMock(return_value={})
        desk.session = SimpleNamespace(
            agent_state="listening",
            user_state="listening",
            current_speech=None,
            reset_away_timer=Mock(),
            wait_for_idle=AsyncMock(),
            say=Mock(return_value=None),
        )
        pending = asyncio.Event()

        async def flight(self):
            await pending.wait()
            self.claim = Mock()
            return "SPR 23"

        monkeypatch.setattr(VoiceDesk, "options", flight)
        desk.receive("caller", "Petra Müller 1971 Leipzig")
        original = desk.investigation
        desk.receive("quiet", None)
        assert not desk.quiet
        desk.receive("speech_start", None)
        desk.receive("caller", "What about my luggage?")
        assert desk.investigation is original
        desk.receive("assistant", "The service can check baggage.")
        pending.set()
        await original
        await desk.nudge
        desk.session.say.assert_called_once_with("SPR 23", allow_interruptions=True)
        desk.receive("quiet", None)
        assert desk.quiet
        desk.release()

    asyncio.run(verify())


def test_voice_plan_only_after_idle():
    async def verify():
        desk = SpokenDesk(lambda: True, language=lambda: "en", sids=["a", "b"])
        desk.session = SimpleNamespace(
            agent_state="listening",
            user_state="listening",
            current_speech=None,
            reset_away_timer=Mock(),
            wait_for_idle=AsyncMock(),
            say=Mock(return_value=None),
        )
        desk.claim = Mock()
        desk.exchange = AsyncMock(return_value={"guidance": "Compare both."})
        desk.request_plan({"planning_version": 1}, INVENTORY)
        await asyncio.sleep(0)
        assert not desk.session.say.called
        desk.replied.set()
        await desk.planner
        desk.session.say.assert_called_once_with(
            "Compare both.", allow_interruptions=True
        )
        desk.release()

    asyncio.run(verify())
