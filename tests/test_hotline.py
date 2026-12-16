"""Exercise LiveKit and the real tool schemas without connecting to either service."""

import asyncio
import json
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

import pytest

pytest.importorskip("deepslate.livekit")
from deepslate.core.session import DeepslateSession
from livekit.agents import ConversationItemAddedEvent, UserStateChangedEvent, llm

from spreeair import hotline


class TestHotline(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.config = {
            "SPREEAIR_KEY": "team",
            "DEEPSLATE_VENDOR_ID": "vendor",
            "DEEPSLATE_ORGANIZATION_ID": "organization",
            "DEEPSLATE_API_KEY": "dummy",
            "DEEPSLATE_HOSTED_VOICE_ID": "voice",
        }
        self.enterContext(patch.object(hotline, "os", SimpleNamespace(environ=self.config)))
        self.partner = AsyncMock(spec=hotline.Partner)
        self.factory = self.enterContext(patch.object(hotline, "Partner", return_value=self.partner))
        self.enterContext(patch.object(DeepslateSession, "start", Mock()))
        self.speak = self.enterContext(patch.object(DeepslateSession, "send_direct_speech", AsyncMock()))
        self.progress = AsyncMock()
        self.session, self.agent = hotline.create_session(allow_writes=True, on_tool=self.progress)
        self.addAsyncCleanup(self.agent.aclose)
        self.addAsyncCleanup(self.session.aclose)
        await self.session.start(agent=self.agent, record=False)
        async with asyncio.timeout(2):
            while not self.speak.await_count:
                await asyncio.sleep(0.01)

    async def test_real_session_greeting_tools_and_settings(self):
        self.speak.assert_awaited_once_with(hotline.GREETING, True, False)
        self.factory.assert_called_once_with("team", allow_writes=True)
        tools = self.agent.realtime_llm_session.tools.function_tools
        assert set(tools) == {
            "suche", "verifiziere", "passagier", "regeln", "lage", "flug", "fluege",
            "vorbereiten", "bestaetigen",
        }
        opts = self.session.llm._opts
        assert opts.model == "opal-v3.0-preview"
        assert opts.experiments == {"tool-keepalive:1": True, "time-note:1": True}
        assert self.session.llm._tts_config.voice_id == "voice"
        assert self.session.llm.capabilities.audio_output
        assert self.session.llm.capabilities.turn_detection

    async def test_missing_config_and_read_only_default(self):
        del self.config["DEEPSLATE_VENDOR_ID"]
        with pytest.raises(ValueError, match="DEEPSLATE_VENDOR_ID"):
            hotline.create_session()
        self.config.update(DEEPSLATE_VENDOR_ID="vendor", DEEPSLATE_MODEL="opal-v2.1")
        session, agent = hotline.create_session()
        assert session.llm._opts.model == "opal-v2.1"
        self.factory.assert_called_with("team", allow_writes=False)
        await agent.aclose()
        self.partner.aclose.assert_awaited_once()

    async def test_partner_arguments_and_private_progress(self):
        cases = [
            ("suche", ("Müller", "Klara")), ("verifiziere", (1971, "Leipzig")),
            ("passagier", ()), ("regeln", ()), ("lage", ()), ("flug", ("F-23",)), ("fluege", ()),
        ]
        for name, args in cases:
            method = getattr(self.partner, name)
            method.return_value = {"status": "ok", "hinweis": "Nur für das Gespräch"}
            result = await getattr(self.agent, name)(*args)
            assert json.loads(result) == method.return_value
            method.assert_awaited_once_with(*args)
        events = [call.args[0] for call in self.progress.await_args_list]
        assert [e["status"] for e in events] == ["started", "success"] * len(cases)
        for private in ("Müller", "Klara", "1971", "Leipzig", "F-23", "Gespräch"):
            assert private not in str(events)

    async def offer(self, action="umbuchung", flight="F-23"):
        self.question = "Soll ich Sie auf SPR 23 umbuchen?"
        self.partner.vorbereiten.return_value = {
            "status": "bestaetigung_noetig", "vorschlag_id": "opaque", "frage": self.question,
        }
        response = await self.agent.vorbereiten(action, flight)
        self.partner.vorbereiten.assert_awaited_with(action, flight, "", "")
        assert json.loads(response)["frage"] == self.question
        assert "opaque" not in response

    def readback(self, interrupted=False):
        item = llm.ChatMessage(role="assistant", content=[self.question], interrupted=interrupted)
        self.session.emit("conversation_item_added", ConversationItemAddedEvent(item=item))

    def speech(self, old, new):
        event = UserStateChangedEvent(old_state=old, new_state=new)
        self.session.emit("user_state_changed", event)

    async def test_no_same_turn_or_interrupted_or_duplicate_confirmation(self):
        await self.offer()
        assert json.loads(await self.agent.bestaetigen(True))["status"] == "fehler"
        self.readback(interrupted=True)
        self.speech("listening", "speaking")
        self.speech("speaking", "listening")
        assert json.loads(await self.agent.bestaetigen(True))["status"] == "fehler"
        self.readback()
        self.speech("listening", "speaking")
        assert json.loads(await self.agent.bestaetigen(True))["status"] == "fehler"
        self.partner.bestaetigen.assert_not_awaited()
        self.speech("speaking", "listening")
        self.partner.bestaetigen.return_value = {"status": "erfolg", "beleg": {"flugNr": "SPR 23"}}
        assert json.loads(await self.agent.bestaetigen(True))["status"] == "erfolg"
        assert json.loads(await self.agent.bestaetigen(True))["status"] == "fehler"
        self.partner.bestaetigen.assert_awaited_once_with("opaque", True)
        assert "opaque" not in str(self.progress.await_args_list)

    async def test_follow_up_question_needs_a_new_confirmation(self):
        await self.offer()
        self.readback()
        self.speech("listening", "speaking")
        self.speech("speaking", "listening")
        self.partner.regeln.return_value = {"status": "ok"}
        await self.agent.regeln()
        assert json.loads(await self.agent.bestaetigen(True))["status"] == "fehler"
        self.partner.bestaetigen.assert_not_awaited()

    async def test_changed_offer_resets_turn_and_refusal_discards(self):
        await self.offer()
        self.readback()
        self.speech("listening", "speaking")
        self.speech("speaking", "listening")
        await self.offer("bahn-gutschein", "")
        assert json.loads(await self.agent.bestaetigen(True))["status"] == "fehler"
        self.partner.bestaetigen.return_value = {"status": "abgebrochen"}
        assert json.loads(await self.agent.bestaetigen(False))["status"] == "abgebrochen"
        self.partner.bestaetigen.assert_awaited_once_with("opaque", False)

    async def test_failure_is_sanitized_and_telemetry_never_retries(self):
        self.partner.lage.side_effect = RuntimeError("sensitive transport error")
        result = await self.agent.lage()
        assert "sensitive" not in result
        assert self.progress.await_args.args[0]["status"] == "error"
        self.progress.side_effect = ConnectionError()
        self.partner.regeln.return_value = {"status": "ok"}
        assert json.loads(await self.agent.regeln()) == {"status": "ok"}
        self.partner.regeln.assert_awaited_once()
