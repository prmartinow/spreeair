"""Offline flight comparisons with no caller records, live sockets or credentials."""

import asyncio
import json
import socket
import ssl
import subprocess
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from aiohttp import web

from app import adviser
from domains.spreeair.assistance import advise, planning

HOST = "agentgateway.vega-agentgateway.svc.cluster.local"
ORIGIN = f"https://{HOST}:8443"


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    def enable(model, *, ranked=True):
        monkeypatch.setenv("SPREEAIR_AGENTGATEWAY_ENABLED", "1")
        monkeypatch.setenv("SPREEAIR_AGENTGATEWAY_ORIGIN", ORIGIN)
        monkeypatch.setenv("SPREEAIR_ADVISER", model)
        monkeypatch.setenv("SPREEAIR_ADVISERS", model)
        monkeypatch.setenv("SPREEAIR_PLANNERS", model if ranked else "")
        monkeypatch.setattr(adviser, "GATEWAY_TLS", tmp_path)
        for name in ("ca.crt", "tls.crt", "tls.key"):
            (tmp_path / name).touch()

    return enable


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
def test_budget_and_rendering(monkeypatch, gateway, model, goals, limit, answer):
    context, inventory = scenario(goals)
    requests = []

    def respond(req):
        assert req.method == "POST"
        assert str(req.url) == ORIGIN + "/bifrost/v1/chat/completions"
        body = json.loads(req.content)
        assert set(body) == {"model", "messages", "max_tokens", "stream"}
        assert body["stream"] is False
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

    gateway(model)
    ctx = object()
    monkeypatch.setattr(adviser, "gateway_context", lambda: ctx)

    def transport(**kw):
        assert kw == {"verify": ctx, "trust_env": False, "retries": 0}
        return httpx.MockTransport(respond)

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", transport)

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
def test_incomplete_valid_looking_answer_stays_local(monkeypatch, gateway, reason):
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

    gateway(model)
    monkeypatch.setattr(adviser, "gateway_context", Mock())
    monkeypatch.setattr(
        httpx, "AsyncHTTPTransport", lambda **kw: httpx.MockTransport(respond)
    )

    async def verify():
        desk = adviser.Adviser(model)
        desk.start(context, "en", 0, inventory=inventory)
        assert await desk.task is None
        assert "Local checks continue" in desk.note
        assert len(requests) == 1

    asyncio.run(verify())


def test_gateway_default_off_and_strict_projection(monkeypatch, gateway):
    model = adviser.MODELS[0]
    gateway(model)
    context, inventory = scenario({"bags": True})
    facts = adviser.project(context, inventory)
    transport = Mock(side_effect=AssertionError("unexpected network"))
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", transport)
    monkeypatch.delenv("SPREEAIR_AGENTGATEWAY_ENABLED")
    desk = adviser.Adviser(model)
    desk.start(context, "en", 0, inventory=inventory)
    assert not adviser.configured() and not desk.task
    with pytest.raises(ValueError):
        asyncio.run(adviser.choose(model, facts))
    monkeypatch.setenv("SPREEAIR_AGENTGATEWAY_ENABLED", "1")
    for bad in (
        "",
        "http://localhost",
        "https://example.org:443",
        ORIGIN + "/x",
        ORIGIN + "@evil",
        ORIGIN + "?key=x",
    ):
        monkeypatch.setenv("SPREEAIR_AGENTGATEWAY_ORIGIN", bad)
        assert not adviser.configured()
    monkeypatch.setenv("SPREEAIR_AGENTGATEWAY_ORIGIN", ORIGIN)
    assert adviser.configured() == model
    for bad in (
        dict(facts, sid="x"),
        dict(facts, bags=1),
        dict(facts, choices=["first", "free text"]),
        dict(facts, day="x"),
        adviser.project(context),
    ):
        with pytest.raises(ValueError):
            asyncio.run(adviser.choose(model, bad))
    with pytest.raises(ssl.SSLError):
        asyncio.run(adviser.choose(model, facts))
    (adviser.GATEWAY_TLS / "tls.key").unlink()
    assert not adviser.configured()
    transport.assert_not_called()


def test_v1_gateway_mtls(tmp_path, monkeypatch, gateway):
    """Ephemeral self-signed fixtures, loopback only. No provider or operator material."""
    model = adviser.MODELS[1]
    gateway(model, ranked=False)
    for name in ("web", HOST):
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "ec",
                "-pkeyopt",
                "ec_paramgen_curve:prime256v1",
                "-nodes",
                "-days",
                "1",
                "-subj",
                f"/CN={name}",
                "-addext",
                f"subjectAltName=DNS:{name}",
                "-out",
                tmp_path / f"{name}.crt",
                "-keyout",
                tmp_path / f"{name}.key",
            ],
            check=True,
            capture_output=True,
        )
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(tmp_path / f"{HOST}.crt", tmp_path / f"{HOST}.key")
    tls.verify_mode = ssl.CERT_REQUIRED
    tls.load_verify_locations(cafile=str(tmp_path / "web.crt"))
    (tmp_path / f"{HOST}.crt").replace(tmp_path / "ca.crt")
    (tmp_path / "web.crt").replace(tmp_path / "tls.crt")
    (tmp_path / "web.key").replace(tmp_path / "tls.key")
    seen = []
    original = socket.getaddrinfo

    def resolve(host, port, *args, **kwargs):
        assert host in (HOST, HOST.encode(), "127.0.0.1")
        return original("127.0.0.1", port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")

    async def handler(req):
        assert req.transport.get_extra_info("peercert")
        assert "Authorization" not in req.headers and "Cookie" not in req.headers
        seen.append(await req.json())
        return web.json_response(
            {
                "model": model,
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "baggage"},
                    }
                ],
            }
        )

    async def verify():
        app = web.Application()
        app.router.add_post("/bifrost/v1/chat/completions", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", 0, ssl_context=tls).start()
            monkeypatch.setenv(
                "SPREEAIR_AGENTGATEWAY_ORIGIN",
                f"https://{HOST}:{runner.addresses[0][1]}",
            )
            case, _ = scenario({"bags": True})
            facts = adviser.project(dict(case, prompt="excluded", sid="excluded"))
            assert await adviser.choose(model, facts) == "baggage"
            assert seen == [
                {
                    "model": model,
                    "max_tokens": 96,
                    "stream": False,
                    "messages": [
                        {"role": "system", "content": adviser.PROMPT},
                        {
                            "role": "user",
                            "content": json.dumps(facts, separators=(",", ":")),
                        },
                    ],
                }
            ]
            assert "excluded" not in str(seen)
        finally:
            await runner.cleanup()

    asyncio.run(verify())


@pytest.mark.parametrize(
    "failure",
    [
        "redirect",
        "denied",
        "budget",
        "timeout",
        "wrong-model",
        "withdrawal",
        "cancel",
        "bad-label",
        "tool",
    ],
)
def test_gateway_stops_once(monkeypatch, gateway, failure):
    model = adviser.MODELS[2]
    gateway(model)
    context, inventory = scenario({"bags": True})
    seen = []
    entered = asyncio.Event()

    async def respond(req):
        seen.append(req)
        assert len(seen) == 1
        if failure == "cancel":
            entered.set()
            await asyncio.Event().wait()
        if failure == "timeout":
            raise httpx.ReadTimeout("fixture")
        if failure in ("redirect", "denied", "budget"):
            return httpx.Response(
                {"redirect": 307, "denied": 403, "budget": 429}[failure],
                headers={"Location": ORIGIN + "/other"},
            )
        if failure == "withdrawal":
            (adviser.GATEWAY_TLS / "tls.key").unlink()
        message = {
            "role": "assistant",
            "content": "baggage" if failure != "bad-label" else "unknown",
        }
        if failure == "tool":
            message["tool_calls"] = [{}]
        data = {
            "model": model if failure != "wrong-model" else adviser.LUNA,
            "choices": [{"finish_reason": "stop", "message": message}],
        }
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(data).encode()))

    monkeypatch.setattr(adviser, "gateway_context", Mock())
    monkeypatch.setattr(
        httpx, "AsyncHTTPTransport", lambda **kw: httpx.MockTransport(respond)
    )

    async def verify():
        desk = adviser.Adviser(model)
        desk.start(context, "en", 0, inventory=inventory)
        task = desk.task
        if failure == "cancel":
            await asyncio.wait_for(entered.wait(), 1)
            desk.clear()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert not desk.note
        else:
            assert await task is None and "Local checks continue" in desk.note
        assert len(seen) == 1

    asyncio.run(verify())
