"""Exercise LiveKit and the real tool schemas without connecting to either service."""

import asyncio
import json
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import ANY, AsyncMock, Mock, patch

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
        self.factory.assert_called_once_with("team", allow_writes=True, coordinator=None)
        tools = self.agent.realtime_llm_session.tools.function_tools
        assert set(tools) == {
            "suche", "verifiziere", "regeln", "lage",
            "vorbereiten", "bestaetigen",
        }
        opts = self.session.llm._opts
        assert opts.model == "opal-v3.0-preview"
        assert opts.experiments == {
            "time-note:1": True,
            "terminal-check:1": True,
            "code-tool:1": True,
        }
        assert "Keine Ankündigung" in opts.system_prompt
        assert "Die einzige Rückruffrage" in opts.system_prompt
        assert all("Sag vorher" not in tool.info.description for tool in self.agent.tools)
        assert self.session.llm._tts_config.voice_id == "voice"
        assert self.session.llm.capabilities.audio_output
        assert self.session.llm.capabilities.turn_detection

    async def test_opening_language_follows_the_selection_and_defaults_to_english(self):
        assert hotline.GREETING == hotline.GREETINGS["en"]
        for text in (*hotline.GREETINGS.values(), *hotline.WELCOMES.values()):
            assert ("English" in text and "German" in text) or ("Deutsch" in text and "Englisch" in text)
        english = self.session.llm._opts.system_prompt
        assert hotline.LANGUAGE_RULES["en"] in english and hotline.LANGUAGE_RULES["de"] not in english
        assert not self.agent.welcome

        self.speak.reset_mock()
        session, agent = hotline.create_session(language="de")
        self.addAsyncCleanup(agent.aclose)
        self.addAsyncCleanup(session.aclose)
        german = session.llm._opts.system_prompt
        assert hotline.LANGUAGE_RULES["de"] in german and hotline.LANGUAGE_RULES["en"] not in german
        # Only the opening language differs. Consent and booking rules stay identical.
        assert german.replace(hotline.LANGUAGE_RULES["de"], "") == english.replace(
            hotline.LANGUAGE_RULES["en"], "")
        await session.start(agent=agent, record=False)
        async with asyncio.timeout(2):
            while not self.speak.await_count:
                await asyncio.sleep(0.01)
        self.speak.assert_awaited_once_with(hotline.GREETINGS["de"], True, False)

        for language, expected in (("en", "en"), ("de", "de"), ("fr", "en"), ("", "en")):
            session, agent = hotline.create_session(text_only=True, language=language)
            assert agent.welcome == hotline.WELCOMES[expected]
            assert hotline.LANGUAGE_RULES[expected] in session.llm._opts.system_prompt
            await agent.aclose()
            await session.aclose()

    async def test_resume_only_speaks_the_pending_question(self):
        for question in ("", "What day works for you?", "Welcher Tag passt Ihnen?"):
            self.speak.reset_mock()
            session, agent = hotline.create_session(resume_question=question)
            self.addAsyncCleanup(agent.aclose)
            self.addAsyncCleanup(session.aclose)
            entered = asyncio.Event()
            original = agent.on_enter

            async def enter():
                await original()
                entered.set()

            with patch.object(agent, "on_enter", enter):
                await session.start(agent=agent, record=False)
                await asyncio.wait_for(entered.wait(), 2)
            if question:
                self.speak.assert_awaited_once_with(question, True, False)
            else:
                self.speak.assert_not_awaited()

        chat, agent = hotline.create_session(text_only=True, resume_question="")
        self.addAsyncCleanup(agent.aclose)
        self.addAsyncCleanup(chat.aclose)
        assert not agent.welcome

    async def test_only_last_complete_unanswered_question_can_survive_idle(self):
        for self.question in (*hotline.GREETINGS.values(), "How can I help?", "Wie kann ich helfen?"):
            self.readback()
            assert not self.agent.resume_question
        self.question = "I can look into that. Which day works best?"
        self.readback()
        assert self.agent.resume_question == "Which day works best?"
        self.speech("listening", "speaking")
        assert not self.agent.resume_question
        self.speech("speaking", "listening")
        self.readback(interrupted=True)
        assert not self.agent.resume_question
        self.question = "Gerne. Was ist Ihr Ziel?"
        self.readback()
        assert self.agent.resume_question == "Was ist Ihr Ziel?"
        self.transcribe("Berlin")
        assert not self.agent.resume_question
        self.readback()
        self.question = "I have checked the flight."
        self.readback()
        assert not self.agent.resume_question
        await self.offer()
        self.readback()
        assert not self.agent.resume_question

    async def test_missing_config_and_read_only_default(self):
        del self.config["DEEPSLATE_VENDOR_ID"]
        with pytest.raises(ValueError, match="DEEPSLATE_VENDOR_ID"):
            hotline.create_session()
        self.config.update(DEEPSLATE_VENDOR_ID="vendor", DEEPSLATE_MODEL="opal-v2.1")
        coordinator = hotline.BookingCoordinator()
        session, agent = hotline.create_session(coordinator=coordinator)
        assert session.llm._opts.model == "opal-v2.1"
        self.factory.assert_called_with("team", allow_writes=False, coordinator=coordinator)
        await agent.aclose()
        self.partner.aclose.assert_awaited_once()

    async def test_partner_arguments_and_private_progress(self):
        cases = [
            ("suche", ("Müller", "Klara")), ("verifiziere", (1971, "Leipzig", "SPR 21")),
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
        for private in ("Müller", "Klara", "1971", "Leipzig", "SPR 21", "F-23", "Gespräch"):
            assert private not in str(events)

    async def test_flight_tools_follow_verified_identity(self):
        names = {"passagier", "fluege", "flug"}
        rt = self.agent.realtime_llm_session
        assert names.isdisjoint(rt.tools.function_tools)
        assert json.loads(await self.agent.fluege())["status"] == "fehler"
        self.partner.fluege.assert_not_awaited()
        self.partner.verifiziere.return_value = {"status": "ok"}
        await self.agent.verifiziere(1987)
        assert names <= rt.tools.function_tools.keys()
        self.partner.suche.return_value = {"status": "geburtsjahr_noetig"}
        await self.agent.suche("Jones", "Pat")
        assert names.isdisjoint(rt.tools.function_tools)
        assert json.loads(await self.agent.flug("F-23"))["status"] == "fehler"
        self.partner.flug.assert_not_awaited()

    async def test_final_voice_name_can_arrive_after_tool_arguments(self):
        self.partner.suche.return_value = {"status": "geburtsjahr_noetig"}
        self.speech("listening", "speaking")
        self.speech("speaking", "listening")
        task = asyncio.create_task(self.agent.suche("Schmit", "Thomas"))
        await asyncio.sleep(0)
        self.partner.suche.assert_not_awaited()
        self.transcribe("Thomas Schmidt.")
        await task
        self.partner.suche.assert_awaited_once_with("Schmidt", "Thomas")
        self.speech("listening", "speaking")
        self.transcribe("My name is Thomas Jones.")
        await self.agent.suche("Jones", "Tomas")
        self.partner.suche.assert_awaited_with("Jones", "Thomas")

    async def test_name_correction_does_not_guess_from_unrelated_words(self):
        for text in ("Thomas bitte", "Thomas Schmidt or Jones", "Tomas Schmidt", "Elena Schmidt"):
            assert hotline._spoken_names(text, "Schmit", "Thomas") == ("Schmit", "Thomas")
        assert hotline._spoken_names("Äh, ich bin Thomas Schmidt.", "Schmit", "Thomas") == (
            "Schmidt", "Thomas",
        )

    async def test_unresolved_names_request_a_detail_without_disclosing_matches(self):
        for status, label in [
            ("wohnort_noetig", "Wohnort"), ("ursprungsflug_noetig", "Flugnummer"),
        ]:
            self.partner.verifiziere.return_value = {"status": status}
            await self.agent.verifiziere(1971)
            event = self.progress.await_args.args[0]
            assert label in event["message"]
            assert "1971" not in str(event) and "outcome" not in event

    async def offer(self, action="umbuchung", flight="F-23"):
        self.question = "Soll ich Sie kostenlos auf Flug SPR 23 nach München am 16.12.2026 um 19:30 Uhr umbuchen?"
        self.partner.vorbereiten.return_value = {
            "status": "bestaetigung_noetig", "vorschlag_id": "opaque", "frage": self.question,
            "frage_en": "Shall I rebook you free of charge on flight SPR 23 to Munich on 16 December 2026 at 19:30?",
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
        self.partner.bestaetigen.return_value = {
            "status": "erfolg", "aktion": "umbuchung", "beleg": {"flugNr": "SPR 23"}
        }
        asyncio.get_running_loop().call_later(0.05, self.transcribe, "Ja, bitte.")
        assert json.loads(await self.agent.bestaetigen(True))["status"] == "erfolg"
        assert self.progress.await_args.args[0]["outcome"] == "umbuchung"
        assert json.loads(await self.agent.bestaetigen(True))["status"] == "fehler"
        self.partner.bestaetigen.assert_awaited_once_with("opaque", True, still_confirmed=ANY)
        assert "opaque" not in str(self.progress.await_args_list)

    async def test_one_spoken_processing_notice_and_one_final_outcome(self):
        self.enterContext(patch.object(hotline, "NOTICE_AFTER", .005))
        for question, answer, line, final in (
            ("Soll ich Sie kostenlos auf Flug SPR 23 nach München am 16.12.2026 um 19:30 Uhr umbuchen?", "Ja, bitte.",
             "Die Buchung wird gerade bearbeitet, einen Moment bitte.", "unconfirmed"),
            ("Shall I rebook you free of charge on flight SPR 23 to Munich on 16 December 2026 at 19:30?", "Yes, please.",
             "Your booking is being processed. One moment, please.", "success"),
        ):
            await self.offer()
            self.question = question
            self.readback()
            self.speech("listening", "speaking")
            self.speech("speaking", "listening")
            self.transcribe(answer)
            self.speak.reset_mock()
            self.progress.reset_mock()

            async def submit(*args, **kwargs):
                await self.partner.on_processing()
                self.speak.assert_not_awaited()
                await self.partner.on_processing()
                await asyncio.sleep(.02)
                self.speak.assert_awaited_once_with(line, True, False)
                if final == "success":
                    return {"status": "erfolg", "aktion": "umbuchung", "beleg": {"flugNr": "SPR 23"}}
                return {"status": "unklar", "aktion": "umbuchung", "in_bearbeitung": True}

            self.partner.bestaetigen.side_effect = submit
            result = json.loads(await self.agent.bestaetigen(True))
            duplicate = json.loads(await self.agent.bestaetigen(True))
            assert "Neu vorbereiten" not in duplicate["hinweis"]
            self.speak.assert_awaited_once_with(line, True, False)
            events = [call.args[0] for call in self.progress.await_args_list]
            assert [e["status"] for e in events] == ["started", "processing", final]
            assert all("notice" not in e for e in events)
            assert "outcome" not in events[1]
            if final == "success":
                assert events[-1]["outcome"] == "umbuchung" and result["status"] == "erfolg"
            else:
                assert "Mitarbeiter" in events[-1]["message"] and "outcome" not in events[-1]
                assert result["status"] == "unklar"
        assert self.partner.bestaetigen.await_count == 2

    async def test_fast_pending_result_cancels_the_wait_notice(self):
        self.enterContext(patch.object(hotline, "NOTICE_AFTER", .005))
        await self.offer()
        self.readback()
        self.speech("listening", "speaking")
        self.speech("speaking", "listening")
        self.transcribe("Ja, bitte.")
        self.speak.reset_mock()

        async def submit(*args, **kwargs):
            await self.partner.on_processing()
            return {"status": "erfolg", "aktion": "umbuchung"}

        self.partner.bestaetigen.side_effect = submit
        await self.agent.bestaetigen(True)
        await asyncio.sleep(.02)
        self.speak.assert_not_awaited()

    async def test_tool_removes_internal_references_but_keeps_passenger_voucher(self):
        private = {"vorgangId": "V-1", "rueckrufId": "R-1"}
        self.partner.bestaetigen.return_value = {
            "status": "erfolg", "aktion": "bahn-gutschein",
            "beleg": {**private, "gutscheinId": "B-2"},
        }
        result = await self.agent._invoke("bestaetigen", self.partner.bestaetigen)
        assert json.loads(result)["beleg"] == {"gutscheinId": "B-2"}
        for reference in private.values():
            assert reference not in str(self.progress.await_args_list)

    async def test_follow_up_question_needs_a_new_confirmation(self):
        await self.offer()
        self.readback()
        self.speech("listening", "speaking")
        self.speech("speaking", "listening")
        self.transcribe("Und was kostet das?")
        self.partner.regeln.return_value = {"status": "ok"}
        await self.agent.regeln()
        assert json.loads(await self.agent.bestaetigen(True))["status"] == "fehler"
        self.partner.bestaetigen.assert_not_awaited()

    async def test_only_public_lookups_preserve_an_active_confirmation_turn(self):
        await self.offer()
        self.readback()
        self.speech("listening", "speaking")
        self.partner.regeln.return_value = self.partner.lage.return_value = {"status": "ok"}
        await asyncio.gather(self.agent.regeln(), self.agent.lage())
        self.transcribe("Ja, bitte")
        self.speech("speaking", "listening")
        self.partner.bestaetigen.return_value = {"status": "erfolg", "aktion": "umbuchung"}
        assert json.loads(await self.agent.bestaetigen(True))["status"] == "erfolg"
        self.partner.bestaetigen.assert_awaited_once()

    async def test_different_flight_readback_cannot_authorize(self):
        await self.offer()
        self.question = "Soll ich Sie auf SPR 27 umbuchen?"
        self.readback()
        self.speech("listening", "speaking")
        self.speech("speaking", "listening")
        self.transcribe("Ja, bitte")
        assert json.loads(await self.agent.bestaetigen(True))["status"] == "fehler"
        self.partner.bestaetigen.assert_not_awaited()

    async def test_interruption_and_hangup_revoke_consent_during_preflight(self):
        for interrupt in (lambda: self.speech("listening", "speaking"), self.agent.disconnect):
            await self.offer()
            self.readback()
            self.speech("listening", "speaking")
            self.speech("speaking", "listening")
            self.transcribe("Ja, bitte")
            checking, resume = asyncio.Event(), asyncio.Event()

            async def check(token, decision, *, still_confirmed):
                assert still_confirmed()
                checking.set()
                await resume.wait()
                assert not still_confirmed()
                return {"status": "fehler"}

            self.partner.bestaetigen.side_effect = check
            task = asyncio.create_task(self.agent.bestaetigen(True))
            await asyncio.wait_for(checking.wait(), 1)
            interrupt()
            resume.set()
            assert json.loads(await task)["status"] == "fehler"
            assert not any("outcome" in e.args[0] for e in self.progress.await_args_list)

    async def test_concurrent_confirmations_do_not_announce_success_early_or_repeat(self):
        await self.offer()
        self.readback()
        self.speech("listening", "speaking")
        self.speech("speaking", "listening")
        self.transcribe("Yes, please")
        started, finish = asyncio.Event(), asyncio.Event()

        async def submit(*args, **kwargs):
            started.set()
            await finish.wait()
            return {"status": "erfolg", "aktion": "umbuchung"}

        self.partner.bestaetigen.side_effect = submit
        first = asyncio.create_task(self.agent.bestaetigen(True))
        await asyncio.wait_for(started.wait(), 1)
        duplicate = asyncio.create_task(self.agent.bestaetigen(True))
        await asyncio.sleep(0)
        assert not any("outcome" in e.args[0] for e in self.progress.await_args_list)
        finish.set()
        assert json.loads(await first)["status"] == "erfolg"
        assert json.loads(await duplicate)["status"] == "fehler"
        self.partner.bestaetigen.assert_awaited_once()
        assert sum("outcome" in e.args[0] for e in self.progress.await_args_list) == 1

    async def test_changed_offer_resets_turn_and_refusal_discards(self):
        await self.offer()
        self.readback()
        self.speech("listening", "speaking")
        self.speech("speaking", "listening")
        await self.offer("bahn-gutschein", "")
        assert json.loads(await self.agent.bestaetigen(True))["status"] == "fehler"
        self.partner.bestaetigen.return_value = {"status": "abgebrochen"}
        assert json.loads(await self.agent.bestaetigen(False))["status"] == "abgebrochen"
        self.partner.bestaetigen.assert_awaited_once_with("opaque", False, still_confirmed=ANY)

    async def test_failure_is_sanitized_and_telemetry_never_retries(self):
        self.partner.lage.side_effect = RuntimeError("sensitive transport error")
        result = await self.agent.lage()
        assert "sensitive" not in result
        assert self.progress.await_args.args[0]["status"] == "error"
        self.progress.side_effect = ConnectionError()
        self.partner.regeln.return_value = {"status": "ok"}
        assert json.loads(await self.agent.regeln()) == {"status": "ok"}
        self.partner.regeln.assert_awaited_once()

    def transcribe(self, text):
        event = hotline.UserInputTranscribedEvent(transcript=text, is_final=True)
        self.session.emit("user_input_transcribed", event)

    async def test_unrelated_question_or_conditional_yes_cannot_authorize(self):
        for question, reply in [
            ("Soll ich einen Rückruf vereinbaren?", "Ja."),
            ("Shall I prepare a rebooking for SPR 23?", "Yes, please."),
            ("Sorry, the booking didn't go through yet. Shall I rebook you", "Yes."),
            ("The fee is 50 euros. Shall I rebook you free of charge on flight SPR 23 to Munich on 16 December 2026 at 19:30?", "Yes."),
            ("Sorry. Shall I rebook you free of charge on flight SPR 23 to Munich on 16 December 2026 at 19:45?", "Yes."),
            ("Shall I rebook you free of charge on flight SPR 23 to Munich on 16 December 2026 at 19:30?", "Yes, make the booking if the hotel is included."),
            ("Soll ich Sie kostenlos auf Flug SPR 23 nach München am 16.12.2026 um 19:45 Uhr umbuchen?", "Ja."),
            ("Soll ich Sie kostenlos auf Flug SPR 23 nach Frankfurt am 16.12.2026 um 19:30 Uhr umbuchen?", "Ja."),
            ("Shall I rebook you free of charge on flight SPR 23 to Munich on 17 December 2026 at 19:30?", "Yes."),
            ("Shall I rebook you free of charge on flight SPR 23 to Frankfurt on 16 December 2026 at 19:30?", "Yes."),
            ("Shall I rebook you free of charge on flight SPR 23 to Munich on 16 December 2026 at 19:30? Is English OK?", "Yes."),
            ("Shall I rebook you free of charge on flight SPR 23 to Munich on 16 December 2026 at 19:30?", "Yes, but only if it's free."),
            ("Soll ich Sie kostenlos auf Flug SPR 23 nach München am 16.12.2026 um 19:30 Uhr umbuchen?", "Ja…"),
            ("Soll ich Sie kostenlos auf Flug SPR 23 nach München am 16.12.2026 um 19:30 Uhr umbuchen?", "Nein."),
            ("Ich prüfe das für Sie.", "Ja."),
            ("Soll ich Sie auf SPR 23 umbuchen?", "Ja, aber was ist mit meinem Koffer?"),
            ("Soll ich Sie auf SPR 23 umbuchen?", "Ja, nur wenn es kostenlos ist."),
            ("Should I rebook you?", "Yes, wait, no."),
        ]:
            await self.offer()
            self.question = question
            self.readback()
            self.speech("listening", "speaking")
            self.speech("speaking", "listening")
            self.transcribe(reply)
            assert json.loads(await self.agent.bestaetigen(True))["status"] == "fehler"
        self.partner.bestaetigen.assert_not_awaited()

    async def test_zurich_search_cannot_bundle_an_unrequested_callback(self):
        def say(text):
            self.speech("listening", "speaking")
            self.transcribe(text)
            self.speech("speaking", "listening")

        async def prepare():
            return json.loads(await self.agent.vorbereiten(
                "rueckruf", grund="Zürich", zusammenfassung="Kein freier Ersatzflug verfügbar.",
            ))

        self.partner.verifiziere.return_value = {"status": "ok"}
        self.partner.fluege.return_value = {"status": "ok", "fluege": []}
        say("Mein Geburtsjahr ist 1985.")
        await self.agent.verifiziere(1985)
        await self.agent.fluege()
        result = await prepare()
        assert result["status"] == "option" and "frage" not in result
        self.partner.vorbereiten.assert_not_awaited()
        self.question = "Kein Flug verfügbar. Ich kann einen Rückruf anbieten."
        self.readback()
        say("Können Sie bitte einen Rückruf organisieren?")
        # Opal mistook the request for permission to submit in the voice rehearsal.
        early = json.loads(await self.agent.bestaetigen(True))
        assert early["status"] == "anfrage" and "vorbereiten" in early["hinweis"]
        self.partner.bestaetigen.assert_not_awaited()
        self.question = "Soll ich für Sie einen Rückruf durch SpreeAir anfordern?"
        self.partner.vorbereiten.return_value = {
            "status": "bestaetigung_noetig", "frage": self.question, "vorschlag_id": "once",
        }
        assert (await prepare())["frage"] == self.question
        self.partner.bestaetigen.assert_not_awaited()
        self.readback()
        say("Ja, ja, mach mal.")
        self.partner.bestaetigen.return_value = {"status": "erfolg", "aktion": "rueckruf"}
        assert json.loads(await self.agent.bestaetigen(True))["status"] == "erfolg"
        self.partner.bestaetigen.assert_awaited_once_with("once", True, still_confirmed=ANY)

    async def test_callback_loop_needs_a_fresh_request_and_then_separate_consent(self):
        self.question = "Soll ich für Sie einen Rückruf durch SpreeAir anfordern?"
        self.partner.vorbereiten.return_value = {
            "status": "bestaetigung_noetig", "vorschlag_id": "opaque", "frage": self.question,
        }
        self.partner.bestaetigen.return_value = {"status": "erfolg", "aktion": "rueckruf"}

        async def prepare():
            return json.loads(await self.agent.vorbereiten(
                "rueckruf", grund="Hotel", zusammenfassung="Unterkunft am BER benötigt.",
            ))

        def say(text):
            self.speech("listening", "speaking")
            self.transcribe(text)
            self.speech("speaking", "listening")

        assert (await prepare())["status"] == "bestaetigung_noetig"
        self.readback()
        for text in ("Ja, ja, schicken Sie mir per E-Mail.", "Ja, wie oft denn noch?",
                     "Ich habe doch schon Ja gesagt!", "Ja, bitte."):
            say(text)
            assert json.loads(await self.agent.bestaetigen(True))["status"] == "fehler"
            assert (await prepare())["status"] == "fehler"
        self.partner.vorbereiten.assert_awaited_once()
        self.partner.bestaetigen.assert_not_awaited()
        say("Kannst du einen Rückruf organisieren?")
        assert (await prepare())["status"] == "bestaetigung_noetig"
        self.partner.bestaetigen.assert_not_awaited()
        self.readback()
        say("Ja, ja, mach mal.")
        assert json.loads(await self.agent.bestaetigen(True))["status"] == "erfolg"
        self.partner.bestaetigen.assert_awaited_once()

    async def test_confirmation_does_not_cross_between_caller_turns(self):
        await self.offer()
        self.readback()
        self.speech("listening", "speaking")
        self.speech("speaking", "listening")
        request = asyncio.create_task(self.agent.bestaetigen(True))
        await asyncio.sleep(0)
        self.speech("listening", "speaking")
        self.transcribe("Ja, bitte")
        assert json.loads(await request)["status"] == "fehler"
        self.partner.bestaetigen.assert_not_awaited()


@pytest.mark.parametrize("phrase", [
    "Ja, bitte buchen Sie mich verbindlich auf diesen Flug um.", "Ja, bitte.",
    "Ja, ja, mach mal.", "Ja, klar, machen Sie das.", "Ja, das wäre super.", "Machen Sie das mal.",
    "Ja.", "Gerne", "Ja, machen Sie das bitte!", "Ich bestätige die Umbuchung.",
    "Yes, please.", "Yes", "Okay, mach das.", "OK mach das!", "Go ahead", "Yes, please do.",
])
def test_clear_answers(phrase):
    assert hotline.clear_consent(phrase)


@pytest.mark.parametrize("phrase", [
    "", "Nur wenn", "Nein", "Nicht umbuchen", "Ja, aber", "Yes if it's free",
    "What does it cost?", "Okay, mach das?", "Okay, mach das nur wenn es gratis ist",
    "Ja, mach mal, aber nur wenn es kostenlos ist.", "Ja, wie oft denn noch?",
    "Ja, ja, schicken Sie mir per E-Mail.", "Ja ja, schicken Sie mir Infos. Ja, klar, machen Sie das.",
    "Ja, halt!", "Ja?", "Ja, lieber den anderen.", "Ich weiß nicht", "Bitte?",
])
def test_ambiguous_answers(phrase):
    assert not hotline.clear_consent(phrase)
