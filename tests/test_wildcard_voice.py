"""Exercise the published LiveKit schema and call-specific lounge consent offline."""

import json
from unittest import IsolatedAsyncioTestCase
from unittest.mock import ANY, AsyncMock

import pytest

pytest.importorskip("deepslate.livekit")
from livekit.agents import (
    ConversationItemAddedEvent,
    UserInputTranscribedEvent,
    UserStateChangedEvent,
    llm,
)

from spreeair.consent import asks_about
from spreeair.hotline import Hotline
from spreeair.partner import Partner


QUESTION = "Soll ich Ihnen als GOLD-Gast einen Lounge-Zugang am BER ausstellen?"


@pytest.mark.parametrize("speech", [
    "Haben Sie bereits Loungezugang?",
    "Wo ist die Lounge?",
    "Soll ich Sie umbuchen? Ich könnte auch Lounge-Zugang ausstellen.",
    "Did you already book lounge access?",
    "Ich kann Ihnen einen Lounge-Zugang ausstellen.",
    "Soll ich Ihnen einen Bahn-Gutschein ausstellen?",
    "Should I book your flight?",
])
def test_unrelated_questions_cannot_authorize_lounge(speech):
    assert not asks_about("lounge", speech, QUESTION)


class TestWildcardVoice(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.partner = AsyncMock(spec=Partner)
        self.progress = AsyncMock()
        self.agent = Hotline(self.partner, AsyncMock(), self.progress)
        self.addAsyncCleanup(self.agent.aclose)
        self.partner.vorbereiten.return_value = {
            "status": "bestaetigung_noetig", "aktion": "lounge",
            "vorschlag_id": "internal", "frage": QUESTION,
        }

    async def test_lounge_uses_ordinary_prepare_and_confirm_tools(self):
        schema = llm.utils.build_legacy_openai_schema(self.agent.vorbereiten, internally_tagged=True)
        action = schema["parameters"]["properties"]["aktion"]
        assert "lounge" in action["enum"]
        assert "GOLD" in action["description"]
        assert "lounge" in self.agent.instructions.casefold()

    async def test_live_hints_reach_the_model_without_rewriting(self):
        self.partner.verifiziere.return_value = {"status": "ok"}
        await self.agent.verifiziere(1987)
        notice = {
            "status": "ok", "hinweis": "Anschluss prüfen.",
            "meldungen": [{"text": "Umsteigeverbindungen über FRA betroffen"}],
        }
        for name, args in [("passagier", ()), ("fluege", ()), ("flug", ("F-2",))]:
            operation = getattr(self.agent, name)
            assert "meldungen" in operation.info.description
            getattr(self.partner, name).return_value = notice
            assert json.loads(await operation(*args)) == notice

    async def ask(self, question, reply):
        offer = json.loads(await self.agent.vorbereiten("lounge"))
        assert offer["frage"] == QUESTION and "vorschlag_id" not in offer
        item = llm.ChatMessage(role="assistant", content=[question])
        self.agent._message(ConversationItemAddedEvent(item=item))
        self.agent._turn(UserStateChangedEvent(old_state="listening", new_state="speaking"))
        self.agent._transcript(UserInputTranscribedEvent(transcript=reply, is_final=True))
        self.agent._turn(UserStateChangedEvent(old_state="speaking", new_state="listening"))
        return json.loads(await self.agent.bestaetigen(True))

    async def test_german_offer_needs_new_unqualified_consent_and_receipt(self):
        assert (await self.ask(QUESTION, "Ja, aber was kostet das?"))["status"] == "fehler"
        self.partner.bestaetigen.assert_not_awaited()
        self.partner.bestaetigen.return_value = {
            "status": "erfolg", "aktion": "lounge", "beleg": {"gutscheinId": "L-1", "lounge": "SpreeAir Lounge am BER"},
        }
        assert (await self.ask(QUESTION, "Ja, bitte."))["status"] == "erfolg"
        self.partner.bestaetigen.assert_awaited_once_with("internal", True, still_confirmed=ANY)
        assert self.progress.await_args.args[0]["outcome"] == "lounge"

    async def test_english_offer_with_uncertain_outcome_is_not_replayed(self):
        self.partner.bestaetigen.return_value = {"status": "unklar", "aktion": "lounge"}
        response = await self.ask("Shall I arrange lounge access for you?", "Yes, please.")
        assert response["status"] == "unklar"
        assert json.loads(await self.agent.bestaetigen(True))["status"] == "fehler"
        self.partner.bestaetigen.assert_awaited_once()
        assert not any("outcome" in call.args[0] for call in self.progress.await_args_list)
