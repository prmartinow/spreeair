"""Offline flight comparisons with no caller records, live sockets or credentials."""

import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest

from app import adviser
from domains.spreeair.assistance import advise, planning


def scenario(goals, *, onward=False):
    trip = {"ziel": "AMS"}
    result = {
        "heute": "2026-12-16",
        "fluege": [
            {
                "flugNr": f"SPR {i}",
                "ziel": trip["ziel"],
                "voraussichtlich": f"16.12.2026 {time}",
                "stat": "OK",
                "freiePlaetze": 1,
            }
            for i, time in enumerate(["10:20", "12:45"], start=1)
        ],
    }
    flights, _ = advise(trip, result, goals, "en")
    return (
        {
            "state": "context",
            "held": False,
            "stranded": True,
            "onward": onward,
            "goals": goals,
        },
        planning(trip, result, goals, flights),
    )


@pytest.mark.parametrize("model", adviser.MODELS[:-1])
@pytest.mark.parametrize(
    "goals,limit,answer",
    [
        ({}, 1024, "compare,first"),
        ({"bags": True, "before": "10:00"}, 4096, "baggage,timing,later"),
        ({"day": "tomorrow"}, 4096, "day,later"),
        ({"connection": True}, 4096, "connection,compare"),
        ({"complaint": True}, 4096, "specialist"),
    ],
)
def test_budget_and_rendering(monkeypatch, model, goals, limit, answer):
    context, inventory = scenario(goals)
    requests = []

    def respond(req):
        body = json.loads(req.content)
        requests.append(body)
        assert body["max_tokens"] == limit
        assert body["model"] == model
        assert body["messages"][0]["content"] == adviser.PLAN_PROMPT
        facts = json.loads(body["messages"][1]["content"])
        assert facts == adviser.project(context, inventory)
        assert "10:00" not in str(facts) and "AMS" not in str(facts)
        data = {
            "model": model,
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": answer},
                }
            ],
        }
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(data).encode()))

    monkeypatch.setattr(
        httpx, "AsyncHTTPTransport", lambda **kw: httpx.MockTransport(respond)
    )
    monkeypatch.setattr(adviser, "available", lambda: [model])
    monkeypatch.setenv("SPREEAIR_PLANNERS", model)

    async def verify():
        desk = adviser.Adviser(model)
        desk.start(context, "en", 0, inventory=inventory)
        expected = " ".join(
            (adviser.STEPS | adviser.QUESTIONS)[k][0] for k in answer.split(",")
        )
        assert await desk.task == expected
        desk.clear()
        desk.start(context, "en", 1, inventory=inventory)
        assert desk.task is None and len(requests) == 1

    asyncio.run(verify())


def test_no_tradeoff_no_inference(monkeypatch):
    context, inventory = scenario({})
    inventory["matches"] = "one"
    model = adviser.MODELS[0]
    monkeypatch.setenv("SPREEAIR_PLANNERS", model)
    monkeypatch.setattr(adviser, "available", lambda: [model])
    desk = adviser.Adviser(model)
    desk.start(context, "en", 0, inventory=inventory)
    assert desk.task is None and not desk.seen
    assert adviser.completion_limit(model, adviser.project(context, inventory)) == 0
    assert (
        adviser.completion_limit(
            adviser.LUNA, adviser.project(*scenario({"bags": True}))
        )
        == 96
    )


def test_stale_answer_cannot_reach_voice(monkeypatch):
    context, inventory = scenario({"bags": True})
    model = adviser.MODELS[0]
    monkeypatch.setenv("SPREEAIR_PLANNERS", model)
    monkeypatch.setattr(adviser, "available", lambda: [model])

    async def verify():
        entered = asyncio.Event()

        async def late(*args):
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return "baggage"

        monkeypatch.setattr(adviser, "choose", late)
        desk = adviser.Adviser(model)
        speak = AsyncMock()
        desk.start(context, "en", 0, speak, inventory=inventory)
        task = desk.task
        await entered.wait()
        desk.clear()
        assert await task is None and not desk.note
        speak.assert_not_awaited()

    asyncio.run(verify())


@pytest.mark.parametrize("reason", ["length", "content_filter", "tool_calls", None])
def test_incomplete_valid_looking_answer_stays_local(monkeypatch, reason):
    context, inventory = scenario({"connection": True})
    model = adviser.MODELS[0]
    requests = []

    def respond(req):
        requests.append(req)
        data = {
            "model": model,
            "choices": [
                {
                    "finish_reason": reason,
                    "message": {"role": "assistant", "content": "connection"},
                }
            ],
        }
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(data).encode()))

    monkeypatch.setattr(
        httpx, "AsyncHTTPTransport", lambda **kw: httpx.MockTransport(respond)
    )
    monkeypatch.setattr(adviser, "available", lambda: [model])
    monkeypatch.setenv("SPREEAIR_PLANNERS", model)

    async def verify():
        desk = adviser.Adviser(model)
        desk.start(context, "en", 0, inventory=inventory)
        assert await desk.task is None
        assert "Local checks continue" in desk.note
        assert len(requests) == 1

    asyncio.run(verify())
