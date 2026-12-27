"""Exercise the actual HTTP client against an isolated, credential-free socket."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from aiohttp import web

from app import adviser
from app.browser_voice import VoiceOffer

CASE = {
    "state": "context",
    "held": False,
    "stranded": True,
    "onward": False,
    "goals": {"day": "today", "before": "12:30", "bags": True, "window": "pm"},
    "question": "SPR879",
    "resume": "ignored",
}


def test_adviser_projection():
    assert adviser.project(CASE) == {
        "day": "today",
        "deadline": True,
        "connection": False,
        "bags": True,
        "complaint": False,
        "choices": ["baggage", "timing", "day"],
    }
    for changes in (
        {"held": True},
        {"state": "offer"},
        {"stranded": False},
        {"goals": {}},
        {"goals": {"day": "unsafe"}},
    ):
        assert adviser.project({**CASE, **changes}) is None


def test_operator_selection(monkeypatch):
    monkeypatch.setattr(adviser, "available", lambda: [adviser.LUNA])
    for unavailable in ("", "other", adviser.MODELS[0], adviser.LUNA + ",other"):
        monkeypatch.setenv("SPREEAIR_ADVISER", unavailable)
        assert adviser.configured() == ""
    monkeypatch.setenv("SPREEAIR_ADVISER", adviser.LUNA)
    assert adviser.configured() == adviser.LUNA


@pytest.mark.parametrize(
    "model,answer",
    [
        (adviser.LUNA, "baggage"),
        (adviser.MODELS[0], "timing"),
        (adviser.LUNA, "specialist"),
        (adviser.LUNA, "untrusted output"),
        (adviser.LUNA, "refused"),
    ],
)
def test_adviser_socket(tmp_path, monkeypatch, model, answer):
    async def verify():
        requests = []

        async def handler(req):
            data = await req.json()
            requests.append(data)
            if answer == "refused":
                raise web.HTTPTooManyRequests()
            return web.json_response(
                {
                    "model": model,
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"role": "assistant", "content": answer},
                        }
                    ],
                }
            )

        app = web.Application()
        app.router.add_post("/v1/chat/completions", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        sock = str(tmp_path / "g.sock")
        monkeypatch.setattr(adviser, "socket", lambda m: sock)
        monkeypatch.setenv("SPREEAIR_ADVISERS", model + ",invalid")
        assert adviser.available() == []
        try:
            await web.UnixSite(runner, sock).start()
            assert adviser.available() == [model]
            monkeypatch.setenv("SPREEAIR_ADVISER", model)
            item = adviser.Adviser(adviser.configured())
            item.start(CASE, "en", 0)
            await item.task
            assert (
                adviser.QUESTIONS[answer][0]
                if answer in ("baggage", "timing")
                else "Unavailable"
            ) in item.note
            item.clear()
            item.start(CASE, "en", 1)
            assert item.task is None
            assert len(requests) == 1
            body = requests[0]
            assert body == {
                "model": model,
                "messages": [
                    {"role": "system", "content": adviser.PROMPT},
                    {
                        "role": "user",
                        "content": json.dumps(
                            adviser.project(CASE), separators=(",", ":")
                        ),
                    },
                ],
                "stream": False,
                "max_tokens": 96,
            }
        finally:
            await runner.cleanup()

    asyncio.run(verify())


def test_adviser_spoken(monkeypatch):
    async def verify():
        model = adviser.LUNA
        monkeypatch.setattr(adviser, "available", lambda: [model])
        send = AsyncMock()
        desk = VoiceOffer(send, ["a", "b"], "de", lambda: True, model)
        request = {
            "sids": ["a", "b"],
            "lang": "de",
            "role": "role1",
            "number": "context",
        }
        monkeypatch.setattr("app.rebooking.ask", AsyncMock(return_value=CASE))
        monkeypatch.setattr(adviser, "choose", AsyncMock(return_value="baggage"))
        assert await desk.turn(request.copy()) == CASE
        await desk.adviser.task
        event = send.send_json.await_args.args[0]
        assert event["event"] == "advice" and "Freigepäck" in event["value"]
        assert not desk.pending and not desk.ready
        send.reset_mock()
        started = asyncio.Event()

        async def slow(*args):
            started.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(adviser, "choose", slow)
        monkeypatch.setattr(
            "app.rebooking.ask", AsyncMock(return_value={**CASE, "onward": True})
        )
        await desk.turn(request.copy())
        await started.wait()
        task = desk.adviser.task
        await desk.turn(
            {"sids": ["a", "b"], "lang": "de", "event": "audio", "value": "speech"}
        )
        with pytest.raises(asyncio.CancelledError):
            await task
        assert send.send_json.await_count == 1 and not desk.adviser.note
        desk.close()

    asyncio.run(verify())
