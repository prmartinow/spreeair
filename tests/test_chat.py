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
            assert "fluege" in rt.tools.function_tools

            question = "Soll ich Sie auf SPR 23 umbuchen?"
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


def test_chat_round_trip_with_public_lookup(monkeypatch, airline):
    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from spreeair.live_app import make_app
    from spreeair.stream import bridge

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
    with TestClient(make_app(bridge, factory), base_url=origin, follow_redirects=False) as http:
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

def test_chat_resumes_paused_name_search_before_selecting_a_passenger(monkeypatch, airline):
    import httpx
    from starlette.testclient import TestClient
    from spreeair import partner as api
    from spreeair.live_app import make_app
    from spreeair.stream import bridge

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
    with TestClient(make_app(bridge, factory), base_url=origin, follow_redirects=False) as http:
        assert http.post("/live/login", headers=headers, data={"code": code}).status_code == 303
        with http.websocket_connect("wss://hotline.example/live/api/chat", headers=headers) as ws:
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
                    if event.get("role") == "assistant":
                        break
                assert event.get("role") == "assistant"
                assert replies[-1]["status"] == expected
                if expected != "ok":
                    assert set(replies[-1]) == {"status", "hinweis"}
                if at < 112:
                    assert searches == ["Müller", "Mueller"]
            assert replies[-1]["passagier"]["ziel"] == "MUC"
            assert searches == ["Müller", "Mueller", "Mueller"]
