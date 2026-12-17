"""Exercise the same agent and partner boundary without an external call."""
import asyncio
import hashlib
import json
import secrets
from unittest.mock import ANY, AsyncMock, Mock

import pytest

pytest.importorskip("deepslate.livekit")
from deepslate.core import TriggerMode
from deepslate.core.session import DeepslateSession

from spreeair import hotline
from spreeair.stream import read_chat


@pytest.fixture
def airline(monkeypatch):
    for name in ("SPREEAIR_KEY", "DEEPSLATE_VENDOR_ID", "DEEPSLATE_ORGANIZATION_ID", "DEEPSLATE_API_KEY"):
        monkeypatch.setenv(name, "fixture")
    monkeypatch.delenv("DEEPSLATE_HOSTED_VOICE_ID", raising=False)
    partner = AsyncMock(spec=hotline.Partner)
    factory = Mock(return_value=partner)
    monkeypatch.setattr(hotline, "Partner", factory)
    monkeypatch.setattr(DeepslateSession, "start", Mock())
    monkeypatch.setattr(DeepslateSession, "initialize", AsyncMock())
    return partner, factory


def test_chat_corrects_explicit_comma_order_and_distinguishes_lookup_results(monkeypatch, airline):
    partner, _ = airline
    monkeypatch.setattr(DeepslateSession, "send_text", AsyncMock())

    async def run():
        events = AsyncMock()
        session, agent = hotline.create_session(text_only=True, on_tool=events)
        try:
            await session.start(agent=agent, record=False)
            await agent.send_text("Müller, Jörg", "")
            for status, label in [
                ("suche_pausiert", "Suche pausiert"),
                ("name_pruefen", "wie auf der Buchung"),
                ("fehler", "derzeit nicht verfügbar"),
                ("geburtsjahr_noetig", "Geburtsjahr benötigt"),
            ]:
                partner.suche.return_value = {"status": status, "hinweis": "Private details"}
                await agent.suche("Jörg", "Müller")
                partner.suche.assert_awaited_with("Müller", "Jörg")
                event = events.await_args.args[0]
                assert label in event["message"] and "outcome" not in event
                assert all(value not in str(event) for value in ("Jörg", "Müller", "Private details"))
            await agent.send_text("My name is Jörg Müller, please help.", "")
            await agent.suche("Müller", "Jörg")
            partner.suche.assert_awaited_with("Müller", "Jörg")
            partner.bestaetigen.assert_not_awaited()
        finally:
            agent.disconnect()
            await session.aclose()
            await agent.aclose()

    asyncio.run(run())


def test_chat_uses_opal_and_requires_a_reply_to_the_current_question(monkeypatch, airline):
    partner, factory = airline
    send = AsyncMock()
    monkeypatch.setattr(DeepslateSession, "send_text", send)

    async def run():
        session, agent = hotline.create_session(allow_writes=True, text_only=True)
        factory.assert_called_once_with("fixture", allow_writes=True, coordinator=None)
        assert not session.llm.capabilities.audio_output
        messages = asyncio.Queue()

        def collect(event):
            if event.item.type == "message":
                messages.put_nowait(event.item)

        session.on("conversation_item_added", collect)
        try:
            await session.start(agent=agent, record=False)
            await agent.send_text("Welche Flüge gibt es?", "")
            send.assert_awaited_once_with("Welche Flüge gibt es?", trigger=TriggerMode.IMMEDIATE)
            rt = agent.realtime_llm_session
            assert "fluege" not in rt.tools.function_tools

            question = "Soll ich Sie kostenlos auf Flug SPR 23 nach München am 16.12.2026 um 19:30 Uhr umbuchen?"
            partner.vorbereiten.return_value = {
                "status": "bestaetigung_noetig", "vorschlag_id": "opaque", "frage": question,
            }
            partner.bestaetigen.return_value = {"status": "erfolg", "aktion": "umbuchung"}
            for turn, answer in enumerate(("Ja, aber was kostet das?", "Yes", "Ja, bitte"), 1):
                await agent.vorbereiten("umbuchung", "F-23")
                await rt.on_response_begin(turn)
                await rt.on_text_fragment(question, turn)
                await rt.on_response_end(turn)
                item = await asyncio.wait_for(messages.get(), 3)
                assert item.text_content == question
                await agent.send_text(answer, "stale" if turn == 2 else item.id)
                result = json.loads(await agent.bestaetigen(True))
                if turn < 3:
                    assert result["status"] == "fehler"
                    partner.bestaetigen.assert_not_awaited()
                else:
                    assert result["status"] == "erfolg"
                    assert json.loads(await agent.bestaetigen(True))["status"] == "fehler"
            partner.bestaetigen.assert_awaited_once_with("opaque", True, still_confirmed=ANY)
        finally:
            agent.disconnect()
            await session.aclose()
            await agent.aclose()

    asyncio.run(run())


@pytest.mark.parametrize("event", [
    {"bytes": b"audio"}, {"text": "not json"}, {"text": '{"aktion":"umbuchung"}'},
    {"text": '{"text":" ", "replyTo":""}'}, {"text": json.dumps({"text": "x" * 1001, "replyTo": ""})},
])
def test_chat_rejects_non_messages(event):
    socket, agent = AsyncMock(), AsyncMock()
    socket.receive.return_value = {"type": "websocket.receive", **event}
    with pytest.raises(ValueError):
        asyncio.run(read_chat(socket, agent, Mock()))
    agent.send_text.assert_not_awaited()


@pytest.fixture
def draining_bridge():
    """Wait for the real bridge to finish before TestClient cancels the app."""
    from spreeair.stream import bridge
    from threading import Event
    finished = Event()

    async def run(*args, **kwargs):
        try:
            await bridge(*args, **kwargs)
        finally:
            finished.set()

    return run, finished


def test_chat_round_trip_with_public_lookup(monkeypatch, airline, draining_bridge):
    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from spreeair.live_app import make_app

    origin = "https://hotline.example"
    url = "wss://hotline.example/live/api/chat"
    code = secrets.token_urlsafe(24)
    monkeypatch.setenv("SPREEAIR_PUBLIC_HOST", "hotline.example")
    monkeypatch.setenv("SPREEAIR_CODE_SHA256", hashlib.sha256(code.encode()).hexdigest())
    monkeypatch.setenv("SPREEAIR_MAX_CALLS", "1")
    partner, _ = airline
    partner.lage.return_value = {"status": "ok", "meldungen": ["Testmeldung"]}
    agents = []

    def factory(**kwargs):
        assert kwargs["text_only"] and not kwargs["allow_writes"]
        session, agent = hotline.create_session(**kwargs)
        agents.append(agent)
        return session, agent

    async def question(_, text, trigger):
        assert text == "Lage?" and trigger == TriggerMode.IMMEDIATE
        rt = agents[0].realtime_llm_session
        await rt.on_response_begin(1)
        await rt.on_tool_call("lookup", "lage", {}, 1)
        await rt.on_response_end(1)

    async def result(_, call_id, body):
        assert call_id == "lookup" and "Testmeldung" in body
        rt = agents[0].realtime_llm_session
        await rt.on_response_begin(2)
        await rt.on_text_fragment("Testmeldung", 2)
        await rt.on_response_end(2)

    monkeypatch.setattr(DeepslateSession, "send_text", question)
    monkeypatch.setattr(DeepslateSession, "send_tool_response", result)
    run, finished = draining_bridge
    with TestClient(make_app(run, factory), base_url=origin, follow_redirects=False) as http:
        assert http.get("/").headers["location"] == "/live/"
        headers = {"origin": origin}
        with pytest.raises(WebSocketDisconnect):
            with http.websocket_connect(url, headers=headers):
                pytest.fail("anonymous chat opened")
        assert http.post("/live/login", headers=headers, data={"code": code}).status_code == 303
        with pytest.raises(WebSocketDisconnect):
            with http.websocket_connect(url, headers={"origin": "https://other.example"}):
                pytest.fail("foreign chat opened")
        with http.websocket_connect(url, headers=headers) as ws:
            ready = ws.receive_json()
            assert ready["type"] == "ready" and not ready["allowWrites"]
            # The opening line names both languages before the guest has typed anything.
            welcome = ws.receive_json()
            while welcome["type"] == "state":
                welcome = ws.receive_json()
            assert welcome == {"type": "transcript", "role": "assistant",
                               "text": hotline.WELCOMES["en"]}
            assert "English or German" in welcome["text"]
            with http.websocket_connect("wss://hotline.example/live/api/live", headers=headers) as other:
                assert other.receive_json()["type"] == "error"
            ws.send_json({"text": "Lage?", "replyTo": ""})
            seen = []
            for _ in range(20):
                event = ws.receive_json()
                seen.append(event)
                if event.get("role") == "assistant":
                    break
            assert [x["text"] for x in seen if x["type"] == "transcript"] == ["Lage?", "Testmeldung"]
            assert seen[-1]["id"]
            assert [x["status"] for x in seen if x.get("name") == "lage"] == ["started", "success"]
            partner.lage.assert_awaited_once()
            partner.bestaetigen.assert_not_awaited()
            ws.close()
            assert finished.wait(3)

@pytest.mark.parametrize("language", ["en", "de"])
def test_chat_resumes_paused_name_search_before_selecting_a_passenger(monkeypatch, airline, language, draining_bridge):
    import httpx
    from starlette.testclient import TestClient
    from spreeair import partner as api
    from spreeair.live_app import make_app

    records = {
        "P-1": dict(id="P-1", vorname="Kim", nachname="Müller", geburtsjahr=1971,
                    wohnort="Berlin", ziel="HAM", status="GESTRANDET"),
        "P-2": dict(id="P-2", vorname="Kim", nachname="Mueller", geburtsjahr=1987,
                    wohnort="Bonn", ziel="MUC", status="GESTRANDET"),
    }
    clock = Mock(return_value=100)
    monkeypatch.setattr(api, "monotonic", clock)
    searches, replies, agents = [], [], []

    def transport(request):
        assert request.method == "GET"
        path = request.url.path.split("/")[-1]
        if path != "passagiere":
            return httpx.Response(200, json=records[path])
        assert request.url.params["vorname"] == "Kim"
        searches.append(request.url.params["nachname"])
        if len(searches) == 2:
            return httpx.Response(429, headers={"Retry-After": "12"})
        matches = [p for p in records.values() if p["nachname"] == searches[-1]]
        return httpx.Response(200, json={"treffer": matches})

    _, constructor = airline
    constructor.side_effect = lambda *a, **kw: api.Partner(*a, **kw, transport=httpx.MockTransport(transport))

    def factory(**kwargs):
        session, agent = hotline.create_session(**kwargs)
        agents.append(agent)
        return session, agent

    async def question(_, text, trigger):
        turn = 2 * len(replies) + 1
        tool, args = "suche", {"nachname": "Müller", "vorname": "Kim"}
        if text == "Müller, Kim":
            args = {"nachname": "Kim", "vorname": "Müller"}
        if text == "1987":
            tool, args = "verifiziere", {"geburtsjahr": 1987}
        rt = agents[0].realtime_llm_session
        await rt.on_response_begin(turn)
        await rt.on_tool_call(str(turn), tool, args, turn)
        await rt.on_response_end(turn)

    async def result(_, call_id, body):
        replies.append(json.loads(body))
        turn = int(call_id) + 1
        rt = agents[0].realtime_llm_session
        await rt.on_response_begin(turn)
        await rt.on_text_fragment("Testantwort", turn)
        await rt.on_response_end(turn)

    monkeypatch.setattr(DeepslateSession, "send_text", question)
    monkeypatch.setattr(DeepslateSession, "send_tool_response", result)
    origin = "https://hotline.example"
    headers = {"origin": origin}
    code = secrets.token_urlsafe(24)
    monkeypatch.setenv("SPREEAIR_PUBLIC_HOST", "hotline.example")
    monkeypatch.setenv("SPREEAIR_CODE_SHA256", hashlib.sha256(code.encode()).hexdigest())
    run, finished = draining_bridge
    with TestClient(make_app(run, factory), base_url=origin, follow_redirects=False) as http:
        assert http.post("/live/login", headers=headers, data={"code": code}).status_code == 303
        with http.websocket_connect("wss://hotline.example/live/api/chat/" + language, headers=headers) as ws:
            assert ws.receive_json()["type"] == "ready"
            for at, text, expected in [
                (100, "Müller, Kim", "suche_pausiert"), (111, "Bitte erneut prüfen", "suche_pausiert"),
                (112, "Jetzt bitte", "geburtsjahr_noetig"), (113, "1987", "ok"),
            ]:
                clock.return_value = at
                ws.send_json({"text": text, "replyTo": ""})
                for _ in range(20):
                    event = ws.receive_json()
                    if event["type"] == "tool":
                        assert "outcome" not in event and "P-" not in str(event)
                    if event.get("role") == "assistant" and event.get("id"):
                        break
                assert event.get("id")
                assert replies[-1]["status"] == expected
                if expected != "ok":
                    assert set(replies[-1]) == {"status", "hinweis"}
                if at < 112:
                    assert searches == ["Müller", "Mueller"]
            assert replies[-1]["passagier"]["ziel"] == "MUC"
            assert searches == ["Müller", "Mueller", "Mueller"]
            ws.close()
            assert finished.wait(3)


@pytest.mark.parametrize("case", ["flight", "rail", "timeout", "wrong", "retry", "explicit"])
@pytest.mark.parametrize("language", ["en", "de"])
@pytest.mark.parametrize("mode", ["chat", "live"])
def test_pending_booking(monkeypatch, airline, case, language, mode, draining_bridge):
    voice = mode == "live"
    de = language == "de"
    rail = case == "rail"
    success = case in ("rail", "flight", "retry", "explicit")
    prefix = ""
    answer = ("Ja" if rail else "Ja, bitte.") if de else "Yes, please."
    if case == "retry":
        prefix = "Es tut mir leid. " if de else "Sorry, the booking didn't go through yet. "
        answer = "Ja." if de else "Yes."
    elif case == "explicit":
        answer = "Ja, bitte buchen Sie mich um." if de else "Yes, make the booking, please."
    action = "bahn-gutschein" if rail else "umbuchung"
    monkeypatch.setenv("DEEPSLATE_HOSTED_VOICE_ID", "fixture")
    notices = []
    from datetime import date
    import httpx
    from starlette.testclient import TestClient
    from spreeair import partner as api
    from spreeair.live_app import make_app

    person = dict(id="P-1", vorname="Kim", nachname="Müller", geburtsjahr=1971,
                  wohnort="Berlin", ziel="MUC", status="GESTRANDET")
    flight = dict(id="F-23", flugNr="SPR 23", ziel="MUC", zielName="München",
                  datum="2026-12-16", abflug="19:30", stat="OK", freiePlaetze=2)
    clock = Mock(return_value=0)
    monkeypatch.setattr(api, "monotonic", clock)
    if not voice:
        # Advance the chat rate limiter along with the simulated airline's clock.
        monkeypatch.setattr("spreeair.stream.monotonic", clock)
    posts, reads, agents, results = [], [], [], []

    def transport(request):
        path = request.url.path.removeprefix("/api/v1/")
        if request.method == "POST":
            posts.append(path)
            return httpx.Response(202, json={"status": "PENDING", "vorgangId": "V-9"})
        if posts:
            assert request.method == "GET" and path == "passagiere/P-1"
            reads.append(clock())
            if clock() >= 11 and case != "timeout":
                if rail:
                    person.update(status="BAHN", gutscheinId="B-21")
                else:
                    person.update(status="UMGEBUCHT", aktuellerFlug="SPR 99" if case == "wrong" else "SPR 23")
        return httpx.Response(200, json={
            "passagiere": {"treffer": [person]}, "passagiere/P-1": person,
            "fluege": {"fluege": [flight]}, "fluege/F-23": flight, "regeln": {"version": "v1", "regeln": ["Gleiches Ziel"]},
            "lage": {"meldungen": []},
        }[path])

    monkeypatch.setattr(hotline, "NOTICE_AFTER", .005)

    async def wait(_, seconds):
        clock.return_value += seconds
        await asyncio.sleep(.02 if len(reads) == 1 else 0)

    monkeypatch.setattr(api.Partner, "_wait", wait)
    _, constructor = airline
    constructor.side_effect = lambda *a, **kw: api.Partner(
        *a, **kw, today=date(2026, 12, 16), transport=httpx.MockTransport(transport),
    )

    def factory(**kwargs):
        session, agent = hotline.create_session(**kwargs)
        agents.append(agent)
        return session, agent

    turns = [
        ("Kim Müller", "suche", {"vorname": "Kim", "nachname": "Müller"}),
        ("1971", "verifiziere", {"geburtsjahr": 1971}),
        (("Bahn bitte" if de else "Train please") if rail else ("SPR 23 bitte" if de else "SPR 23 please"),
         "vorbereiten", {"aktion": action, "flug_id": "" if rail else "F-23"}),
        (answer, "bestaetigen", {"bestaetigt": True}),
    ]

    async def question(_, text, trigger):
        turn = 2 * len(results) + 1
        expected, tool, args = turns[len(results)]
        assert expected == text
        rt = agents[0].realtime_llm_session
        await rt.on_response_begin(turn)
        await rt.on_tool_call(str(turn), tool, args, turn)
        await rt.on_response_end(turn)

    async def microphone(_, audio, rate, channels):
        rt = agents[0].realtime_llm_session
        index = len(results)
        text = turns[index][0]
        await rt.on_vad_state_event("SPEECH_STARTING", "SPEECH", 0, index)
        await rt.on_user_transcription(text, language, index)
        await rt.on_vad_state_event("SPEECH_ENDING", "SILENCE", 20, index)
        await asyncio.sleep(0)
        await question(None, text, None)

    async def direct(_, text, *args):
        if text != hotline.GREETING:
            notices.append((text, len(reads)))

    async def result(_, call_id, body):
        results.append(json.loads(body))
        turn = int(call_id) + 1
        rt = agents[0].realtime_llm_session
        await rt.on_response_begin(turn)
        # Script the provider, leaving consent, polling and browser events to the real hotline.
        response = results[-1]
        if turn == 6:
            line = prefix + response["frage" if de else "frage_en"]
        elif turn == 8 and response["status"] == "erfolg":
            receipt = response["beleg"]
            if rail:
                line = ("Bahn-Gutschein " if de else "Train voucher ") + receipt["gutscheinId"]
            else:
                line = ("Umgebucht auf " if de else "Rebooked on ") + receipt["flugNr"]
        elif turn == 8:
            assert response.get("in_bearbeitung") and "Rückruf" in response["hinweis"]
            line = ("Noch unbestätigt. Ich kann eine Prüfung per Rückruf anbieten." if de
                    else "Still unconfirmed. I can arrange a callback for human review.")
        else:
            line = response["status"]
        await rt.on_text_fragment(line, turn)
        if voice:
            await rt.on_audio_chunk(bytes(960), 24000, 1, line, turn)
            await rt.on_model_speech_progress(turn, line, 960, True)
        await rt.on_response_end(turn)

    monkeypatch.setattr(DeepslateSession, "send_audio", microphone)
    monkeypatch.setattr(DeepslateSession, "send_direct_speech", direct)
    monkeypatch.setattr(DeepslateSession, "send_text", question)
    monkeypatch.setattr(DeepslateSession, "send_tool_response", result)
    origin = "https://hotline.example"
    headers = {"origin": origin}
    code = secrets.token_urlsafe(24)
    monkeypatch.setenv("SPREEAIR_PUBLIC_HOST", "hotline.example")
    monkeypatch.setenv("SPREEAIR_CODE_SHA256", hashlib.sha256(code.encode()).hexdigest())
    run, finished = draining_bridge
    with TestClient(make_app(run, factory, writable=True), base_url=origin, follow_redirects=False) as http:
        assert http.post("/live/login", headers=headers, data={"code": code}).status_code == 303
        with http.websocket_connect("wss://hotline.example/live/api/" + mode, headers=headers) as ws:
            assert ws.receive_json()["allowWrites"]
            reply = ""
            spoken = []
            for text, _, _ in turns:
                if voice:
                    ws.send_bytes(bytes(640))
                else:
                    ws.send_json({"text": text, "replyTo": reply})
                events = []
                for _ in range(25):
                    frame = ws.receive()
                    if "bytes" in frame:
                        continue
                    event = json.loads(frame["text"])
                    events.append(event)
                    if event.get("role") == "assistant" and event.get("id"):
                        spoken.append(event["text"])
                        reply = event["id"]
                        break
                assert event.get("id")
            assert posts == [action]
            assert reads == list(range(0, 25 if case == "timeout" else 13, 3))
            assert "V-9" not in str(events) + str(results) and "P-1" not in str(events)
            assert len(spoken) == 4 and sum("?" in line for line in spoken) == 1
            assert spoken[2] == prefix + results[2]["frage" if de else "frage_en"]
            if success:
                assert ("B-21" if rail else "SPR 23") in spoken[3]
            else:
                assert ("Rückruf" if de else "human review") in spoken[3]
            expected = ("Die Buchung wird gerade bearbeitet, einen Moment bitte." if de
                        else "Your booking is being processed. One moment, please.")
            feed = [e for e in events if e["type"] == "tool"]
            final = "success" if success else "unconfirmed"
            assert [e["status"] for e in feed] == ["started", "processing", final]
            assert not any(e.get("interim") for e in events)
            assert notices == ([(expected, 1)] if voice else [])
            if success:
                assert feed[-1]["outcome"] == action
                if rail:
                    assert results[-1]["beleg"] == {"gutscheinId": "B-21"}
                else:
                    assert results[-1]["beleg"]["flugNr"] == "SPR 23"
            else:
                assert "outcome" not in feed[-1] and "Rückruf" in results[-1]["hinweis"]
                assert "beleg" not in results[-1]
            print(mode, language, case, spoken[2], turns[-1][0], expected, posts, reads, final, spoken[3])
            if rail:
                assert "Keine weiteren Flüge" in results[-1]["hinweis"]
                # Even a late flight lookup from the agent cannot reopen the rail choice.
                turns.append(("Flüge" if de else "Flights", "fluege", {}))
                if voice:
                    ws.send_bytes(bytes(640))
                else:
                    ws.send_json({"text": turns[-1][0], "replyTo": reply})
                for _ in range(25):
                    packet = ws.receive()
                    if "text" in packet and json.loads(packet["text"]).get("id"):
                        break
                assert len(results) == 5 and results[-1]["fluege"] == []
                assert "Rückruf" in results[-1]["hinweis"] and posts == [action]
            # Let the bridge drain before TestClient cancels the application task.
            ws.close()
            assert finished.wait(3)


@pytest.mark.parametrize("language", ["en", "de"])
@pytest.mark.parametrize("chat", [True, False])
def test_lookup_prompts_follow_the_result_and_channel(monkeypatch, airline, language, chat):
    partner, _ = airline
    monkeypatch.setenv("DEEPSLATE_HOSTED_VOICE_ID", "fixture")
    monkeypatch.setattr(DeepslateSession, "send_text", AsyncMock())
    monkeypatch.setattr(DeepslateSession, "send_direct_speech", AsyncMock())

    async def run():
        session, agent = hotline.create_session(text_only=chat, language=language)
        try:
            await session.start(agent=agent, record=False)
            if chat:
                await agent.send_text("Müller, José", "")
                assert "buchstabieren lassen" not in agent.instructions
            for status, hint in [
                ("fehler", "Dienst derzeit nicht verfügbar."),
                ("suche_pausiert", "12 Sekunden warten."),
                ("geburtsjahr_noetig", "Bitte das Geburtsjahr erfragen."),
                ("name_pruefen", "Keine Übereinstimmung."),
            ]:
                partner.suche.return_value = {"status": status, "hinweis": hint}
                result = json.loads(await agent.suche("Jose", "Mueller"))
                partner.suche.assert_awaited_with(*(("Müller", "José") if chat else ("Jose", "Mueller")))
                assert set(result) == {"status", "hinweis"}
                if status != "name_pruefen":
                    assert result["hinweis"] == hint
                else:
                    typed = "eintippen" if language == "de" else "retype"
                    spell = "buchstabieren" if language == "de" else "spell"
                    assert (typed in result["hinweis"]) == chat
                    assert (spell in result["hinweis"]) != chat
            partner.verifiziere.return_value = {"status": "wohnort_noetig", "hinweis": "Nur Wohnort erfragen."}
            assert json.loads(await agent.verifiziere(1987)) == partner.verifiziere.return_value
            partner.passagier.assert_not_awaited()
            partner.bestaetigen.assert_not_awaited()
        finally:
            agent.disconnect()
            await session.aclose()
            await agent.aclose()

    asyncio.run(run())


@pytest.mark.parametrize("language", ["en", "de"])
@pytest.mark.parametrize("case", ["angry", "direct", "refused", "pending", "failed", "unrelated", "rebook"])
def test_callback_requires_its_own_question_and_receipt(monkeypatch, airline, language, case):
    import httpx
    from spreeair.partner import BookingCoordinator, Partner

    de = language == "de"
    person = dict(id="P-1", vorname="Kim", nachname="Müller", geburtsjahr=1971,
                  wohnort="Berlin", ziel="MUC", status="GESTRANDET")
    posts = []
    coordinator = BookingCoordinator()
    if case == "pending":
        coordinator.hold["P-1"] = {"umbuchung"}

    def transport(request):
        if request.method == "POST":
            assert request.url.path.endswith("/rueckruf")
            posts.append(json.loads(request.content))
            receipt = {} if case == "failed" else {"rueckrufId": "C-8"}
            return httpx.Response(200, json={"status": "ANGELEGT", **receipt})
        return httpx.Response(200, json={"treffer": [person]} if request.url.path.endswith("/passagiere")
                              else person)

    airline[1].side_effect = lambda *a, **kw: Partner(*a, **kw, transport=httpx.MockTransport(transport))
    monkeypatch.setattr(DeepslateSession, "send_text", AsyncMock())

    async def run():
        session, agent = hotline.create_session(text_only=True, allow_writes=True,
                                                coordinator=coordinator, language=language)
        messages = asyncio.Queue()
        session.on("conversation_item_added", lambda e: messages.put_nowait(e.item)
                   if e.item.type == "message" and e.item.role == "assistant" else None)
        try:
            await session.start(agent=agent, record=False)
            await agent.suche("Müller", "Kim")
            await agent.verifiziere(1971)
            request = "Ich möchte einen Menschen sprechen." if de else "I want a person."
            await agent.send_text(request, "")
            summary = ("München vor 20 Uhr. Bahn abgelehnt. Umbuchung prüfen." if de else
                       "Munich before 20:00. Train declined. Check rebooking.")
            result = json.loads(await agent.vorbereiten("rueckruf", grund="Service",
                                                        zusammenfassung=summary))
            assert not posts
            question = result["frage" if de else "frage_en"]
            if case == "unrelated":
                question = "Rückruf erwähnt. Noch Fragen?" if de else "I mentioned a callback. Any questions?"
            rt = agent.realtime_llm_session
            await rt.on_response_begin(1)
            await rt.on_text_fragment(question, 1)
            await rt.on_response_end(1)
            item = await asyncio.wait_for(messages.get(), 3)
            answer = {
                "angry": "Das ist lächerlich!" if de else "This is ridiculous!",
                "refused": "Nein" if de else "No",
                "rebook": "Buchen Sie mich um" if de else "Rebook me",
            }.get(case, "Ja, bitte." if de else "Yes, please.")
            await agent.send_text(answer, item.id)
            result = json.loads(await agent.bestaetigen(case != "refused"))
            if case in {"angry", "refused", "unrelated", "rebook"}:
                assert not posts and result["status"] in {"abgebrochen", "fehler"}
                again = json.loads(await agent.vorbereiten("rueckruf", grund="Service",
                                                           zusammenfassung=summary))
                assert again["status"] == "fehler" and "frage" not in again
                assert not posts
                return
            assert result["status"] == ("unklar" if case == "failed" else "erfolg")
            assert "C-8" not in str(result) and "Rückruf anbieten" not in result["hinweis"]
            assert json.loads(await agent.bestaetigen(True))["status"] == "fehler"
            if case == "pending":
                summary += " Buchungsstand vor erneutem Versuch prüfen."
            assert posts == [{"passagierId": "P-1", "grund": "Service", "zusammenfassung": summary}]
        finally:
            agent.disconnect()
            await session.aclose()
            await agent.aclose()

    asyncio.run(run())


@pytest.mark.parametrize("language,request_text,next_turn", [
    ("en", "Could you say that more slowly?", "What does this mean?"),
    ("de", "Bitte etwas langsamer.", "Was heißt das?"),
])
@pytest.mark.parametrize("allow_repeat", [False, True])
def test_one_slow_reply_through_voice_bridge(monkeypatch, airline, draining_bridge, language,
                                             request_text, next_turn, allow_repeat):
    """Drive the provider's final transcript and measure the actual browser PCM."""
    from array import array
    from math import pi, sin
    from starlette.testclient import TestClient
    from spreeair.live_app import make_app

    monkeypatch.setenv("DEEPSLATE_HOSTED_VOICE_ID", "fixture")
    code = secrets.token_urlsafe(24)
    monkeypatch.setenv("SPREEAIR_PUBLIC_HOST", "hotline.example")
    monkeypatch.setenv("SPREEAIR_CODE_SHA256", hashlib.sha256(code.encode()).hexdigest())
    if allow_repeat:
        monkeypatch.setenv("SPREEAIR_SLOW_REPEATS", "1")
    else:
        monkeypatch.delenv("SPREEAIR_SLOW_REPEATS", raising=False)
    assert (hotline.SLOW_REPEAT_INSTRUCTIONS in hotline._instructions(False, language)) == allow_repeat
    assert hotline.SLOW_REPEAT_INSTRUCTIONS not in hotline._instructions(True, language)
    tone = array("h", (int(11000 * sin(2 * pi * 440 * i / 24000)) for i in range(9600))).tobytes()
    prompts = iter([request_text, next_turn])

    async def microphone(session, audio, rate, channels):
        rt = session._listener
        text = next(prompts)
        turn = 1 if text == request_text else 2
        await rt.on_vad_state_event("SPEECH_STARTING", "SPEECH", 0, turn)
        await rt.on_user_transcription(text, language, turn)
        await rt.on_vad_state_event("SPEECH_ENDING", "SILENCE", 20, turn)
        await asyncio.sleep(0)
        line = "SPR 23" if turn == 1 else ("Flugnummer" if language == "de" else "Flight number")
        await rt.on_response_begin(turn)
        await rt.on_text_fragment(line, turn)
        await rt.on_audio_chunk(tone, 24000, 1, line, turn)
        await rt.on_model_speech_progress(turn, line, len(tone), True)
        await rt.on_response_end(turn)

    monkeypatch.setattr(DeepslateSession, "send_audio", microphone)
    monkeypatch.setattr(DeepslateSession, "send_direct_speech", AsyncMock())
    origin = "https://hotline.example"
    headers = {"origin": origin}
    run, finished = draining_bridge
    with TestClient(make_app(run, hotline.create_session), base_url=origin) as http:
        assert http.post("/live/login", headers=headers, data={"code": code}, follow_redirects=False).status_code == 303
        with http.websocket_connect("wss://hotline.example/live/api/live/" + language, headers=headers) as ws:
            assert ws.receive_json()["type"] == "ready"
            for prompt in [request_text, next_turn]:
                ws.send_bytes(bytes(640))
                pcm = bytearray()
                heard = []
                for _ in range(60):
                    event = ws.receive()
                    if "bytes" in event:
                        pcm.extend(event["bytes"])
                        continue
                    message = json.loads(event["text"])
                    if message.get("role") == "user":
                        heard.append(message["text"])
                    if message.get("role") == "assistant":
                        break
                assert heard == [prompt]
                if allow_repeat and prompt == request_text:
                    assert 1.10 < len(pcm) / len(tone) < 1.22
                else:
                    assert .86 < len(pcm) / len(tone) < .96
            ws.close()
            assert finished.wait(3)
    airline[0].bestaetigen.assert_not_awaited()


def test_draft_activity_never_goes_to_the_model_or_counts_as_consent():
    socket, agent, emit, activity = AsyncMock(), AsyncMock(), Mock(), Mock()
    socket.receive.side_effect = [
        {"type": "websocket.receive", "text": '{"typing":true}'},
        {"type": "websocket.disconnect"},
    ]
    asyncio.run(read_chat(socket, agent, emit, activity))
    activity.touch.assert_called_once_with()
    emit.assert_not_called()
    agent.send_text.assert_not_awaited()


@pytest.mark.parametrize("text", ['{"typing":1}', '{"typing":true,"text":"yes"}'])
def test_invalid_draft_signal_is_rejected(text):
    socket, agent, activity = AsyncMock(), AsyncMock(), Mock()
    socket.receive.return_value = {"type": "websocket.receive", "text": text}
    with pytest.raises(ValueError):
        asyncio.run(read_chat(socket, agent, Mock(), activity))
    activity.touch.assert_not_called()
    agent.send_text.assert_not_awaited()
