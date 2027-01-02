"""Networkless native wire checks. Never send the owner fixtures."""

import asyncio
import hashlib
import json
from unittest.mock import Mock

import httpx
import pytest

from adapters import metrics
from app import adviser
from app import telemetry as t
from tests.test_adviser import CASE

T = 1798027200000000000
UUID = "c083afce-e15c-42d7-ad6f-9ffa9b2b61fd"
USAGE = {"prompt_tokens": 17, "completion_tokens": 3, "total_tokens": 20}


def test_owner_vectors(monkeypatch):
    ids = iter(["9" * 32, "1" * 16, "2" * 16])
    monkeypatch.setattr(t, "opaque", lambda _: next(ids))
    _, body = t.trace(T, 1250, 200, 250)
    assert (
        hashlib.sha256(body).hexdigest()
        == "52edfefa11a806b007f4dc3d6518b1f5f52053d3c30de204b8ba4fd7462e4f2f"
    )
    monkeypatch.setattr(metrics, "opaque", lambda _: "624" + "0" * 28 + "1")
    _, event = metrics.duration(T - 1250_000_000, 1250)
    assert (
        hashlib.sha256(event).hexdigest()
        == "0bfe83b817f06564a69f040fab86bbe0b305d450f20c681926965eb7daa04e12"
    )
    for args in [
        (T, 1, 1, 1),
        (T, 300001, 0, 1),
        (T, 0, -1, 1),
        (T, 1, 0, True),
        ({"entityRefs": []}, 1, 0, 0),
    ]:
        with pytest.raises(ValueError):
            t.trace(*args)


def test_default_off_and_private_usage(monkeypatch):
    for name in ("TRACE", "DURATION"):
        monkeypatch.delenv(f"SPREEAIR_{name}_ENABLED", raising=False)
    assert not t.Diagnostics().traces.enabled and not t.Sender(t.DURATION).enabled
    for status, value in [
        (403, UUID),
        (200, "invalid"),
        (200, UUID + "," + UUID),
        (200, "0" * 32),
    ]:
        a = t.Attempt()
        a.response(httpx.Response(status, headers={"X-Request-Id": value}))
        a.observe(USAGE)
        assert a.request_id is None and a.tokens is None
    for obj in [
        None,
        {},
        {"total_tokens": 0},
        dict(USAGE, total_tokens=21),
        dict(USAGE, completion_tokens=True),
        dict(USAGE, prompt_tokens=-1, total_tokens=2),
    ]:
        a = t.Attempt(request_id=UUID, status=200)
        a.observe(obj)
        assert a.tokens is None
    a.observe(dict.fromkeys(USAGE, 0))
    assert a.tokens == (0, 0, 0)


def fixture(monkeypatch, respond):
    monkeypatch.setenv("SPREEAIR_TRACE_ENABLED", "1")
    monkeypatch.setenv("SPREEAIR_DURATION_ENABLED", "1")
    monkeypatch.setattr(t, "tls_context", lambda directory: directory.name)
    monkeypatch.setattr(adviser, "gateway_context", lambda: "adviser")

    def transport(**kw):
        assert kw["trust_env"] is False and kw["retries"] == 0
        return httpx.MockTransport(lambda req: respond(kw["verify"], req))

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", transport)


@pytest.mark.parametrize("status,sample", [(200, 0), (200, 1), (504, 0), (403, 0)])
def test_adviser_correlation(monkeypatch, status, sample):
    model = adviser.MODELS[0]
    monkeypatch.setenv("SPREEAIR_AGENTGATEWAY_ENABLED", "1")
    monkeypatch.setenv(
        "SPREEAIR_AGENTGATEWAY_ORIGIN",
        "https://agentgateway.vega-agentgateway.svc.cluster.local:8443",
    )
    monkeypatch.setenv("SPREEAIR_ADVISER", model)
    monkeypatch.setattr(adviser, "available", lambda: [model])
    monkeypatch.setattr(t.secrets, "randbelow", lambda n: sample if n == 10 else 1)
    seen = []
    barrier = asyncio.Event()
    entered = asyncio.Event()

    async def respond(role, req):
        seen.append((role, req))
        if role == "adviser":
            data = {
                "id": "provider-id",
                "model": model,
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "baggage"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": USAGE,
                "extra_fields": {"entityRefs": ["forbidden"], "secret": "forbidden"},
            }
            return httpx.Response(
                status,
                headers={"x-request-id": UUID},
                stream=httpx.ByteStream(json.dumps(data).encode()),
            )
        entered.set()
        await barrier.wait()
        return httpx.Response(200, stream=httpx.ByteStream(b"{}"))

    fixture(monkeypatch, respond)

    async def run():
        d = t.Diagnostics()
        token = t.CURRENT.set(d)
        try:
            desk = adviser.Adviser(model)
            desk.start(CASE, "en", 0)
            await asyncio.wait_for(desk.task, 1)
            assert ("Local checks continue" in desk.note) == (status != 200)
            (attempt,) = d.attempts
            assert attempt.request_id == (None if status == 403 else UUID)
            assert attempt.tokens == ((17, 3, 20) if status == 200 else None)
            assert "forbidden" not in repr(attempt) and UUID not in desk.note
            assert "x-request-id" not in seen[0][1].headers
            if sample:
                assert len(seen) == 1 and attempt.trace_id is None
                return
            await asyncio.wait_for(entered.wait(), 1)
            assert [role for role, _ in seen] == ["adviser", "trace"]
            req = seen[1][1]
            assert req.method == "POST" and str(req.url) == t.ORIGIN + t.TRACE
            assert req.headers["content-type"] == "application/json"
            assert not {"authorization", "cookie", "x-request-id", "traceparent"} & set(
                req.headers
            )
            assert not any(
                word in req.content
                for word in (
                    b"entityRefs",
                    b"forbidden",
                    b"baggage",
                    b"usage",
                    UUID.encode(),
                    model.encode(),
                    b"provider-id",
                )
            )
            spans = json.loads(req.content)["resourceSpans"][0]["scopeSpans"][0][
                "spans"
            ]
            assert spans[0]["traceId"] == spans[1]["traceId"] == attempt.trace_id
            assert spans[0]["spanId"] == spans[1]["parentSpanId"] != spans[1]["spanId"]
            barrier.set()
            await asyncio.gather(*d.traces.tasks)
            assert list(d.traces.receipts) == [(attempt.trace_id, "accepted")]
        finally:
            t.CURRENT.reset(token)
            await d.traces.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    "code,state",
    [(204, "accepted"), (403, "denied"), (429, "unknown"), (307, "unknown")],
)
def test_duration_ingress(tmp_path, monkeypatch, code, state):
    requests = []

    def respond(role, req):
        requests.append((role, req))
        return httpx.Response(code, headers={"Location": "https://invalid.invalid/"})

    fixture(monkeypatch, respond)

    async def run():
        box = metrics.Outbox(tmp_path / "events")
        box.record(T, 1)
        box.sender = t.Sender(t.DURATION)
        box.record(T, 1250)
        await asyncio.gather(*box.sender.tasks)
        rows = box.db.execute(
            "select state,body from outgoing order by rowid"
        ).fetchall()
        assert rows[0][0] == "local" and rows[1][0] == state
        ((role, req),) = requests
        assert role == "duration" and str(req.url) == t.ORIGIN + t.DURATION
        assert req.headers["content-type"] == "application/cloudevents+json"
        assert req.content == rows[1][1]
        assert box.sender.enabled == (code != 403)
        if code == 403:
            box.record(T, 2)
            assert len(requests) == 1
        await box.sender.close()
        box.db.close()

    asyncio.run(run())


def test_withdrawal_and_failure(monkeypatch):
    async def run():
        entered = asyncio.Event()

        async def hold(role, req):
            entered.set()
            await asyncio.Event().wait()

        fixture(monkeypatch, hold)
        d = t.Diagnostics()
        d.traces.submit_trace(T, 2, 0, 1)
        await asyncio.wait_for(entered.wait(), 1)
        d.traces.submit_trace(T, 2, 0, 1)
        await d.traces.close()
        assert d.traces.counts["unknown"] == 1 and not d.traces.tasks
        d.traces.submit_trace(T, 2, 0, 1)
        assert not d.traces.tasks
        monkeypatch.setattr(
            t, "tls_context", Mock(side_effect=FileNotFoundError("forbidden"))
        )
        sender = t.Sender(t.TRACE)
        sender.submit_trace(T, 2, 0, 1)
        await asyncio.gather(*sender.tasks)
        assert sender.counts["unknown"] == 1 and "forbidden" not in repr(
            sender.receipts
        )

    asyncio.run(run())


@pytest.mark.parametrize(
    "status,body,state",
    [
        (
            200,
            b'{"partialSuccess":{"rejectedSpans":"1","errorMessage":"forbidden"}}',
            "partial",
        ),
        (403, b"forbidden", "denied"),
        (200, b"x" * 4097, "unknown"),
        (500, b"forbidden", "unknown"),
    ],
)
def test_isolated_trace_failure(monkeypatch, status, body, state):
    seen = []

    def respond(role, request):
        seen.append(role)
        return httpx.Response(status, stream=httpx.ByteStream(body))

    fixture(monkeypatch, respond)

    async def verify():
        traces = t.Sender(t.TRACE)
        duration = t.Sender(t.DURATION)
        ident = traces.submit_trace(T, 100, 10, 40)
        await asyncio.gather(*traces.tasks)
        assert list(traces.receipts) == [(ident, state)]
        assert traces.enabled == (status != 403)
        assert duration.enabled and seen == ["trace"]
        with pytest.raises(ValueError):
            duration.submit_trace(T, 100, 10, 40)
        await traces.close()
        await duration.close()

    asyncio.run(verify())


def test_duplicate_usage_is_unknown():
    a = t.Attempt(request_id=UUID, status=200)
    usage = json.loads(
        '{"prompt_tokens":0,"completion_tokens":0,"total_tokens":9,"total_tokens":0}',
        object_pairs_hook=a.fields,
    )
    a.observe(usage)
    assert a.ambiguous and a.tokens is None


def test_private_duration_state(tmp_path, monkeypatch):
    codes = iter([204, 503])
    fixture(monkeypatch, lambda role, request: httpx.Response(next(codes)))

    async def verify():
        box = metrics.Outbox(tmp_path / "events")
        box.sender = t.Sender(t.DURATION)
        calls = []
        for i in range(2):
            call = metrics.Intervals(box, iter([0, 10_000_000]).__next__, lambda: T)
            call.join("local")
            call.leave()
            calls.append(call)
            await asyncio.gather(*box.sender.tasks)
        assert [x.snapshot()["export"] for x in calls] == ["pending", "unknown"]
        assert all(x.snapshot()["committed_ms"] is None for x in calls)
        await box.sender.close()
        box.db.close()

    asyncio.run(verify())


def test_queued_withdrawal_and_capacity(monkeypatch):
    async def verify():
        requests = []
        fixture(monkeypatch, lambda role, req: requests.append(role))
        sender = t.Sender(t.TRACE)
        for _ in range(129):
            sender.submit_trace(T, 2, 0, 1)
        assert len(sender.tasks) == 128 and sender.counts["dropped"] == 1
        monkeypatch.delenv("SPREEAIR_TRACE_ENABLED")
        await asyncio.gather(*sender.tasks)
        assert sender.counts["dropped"] == 129
        assert not sender.enabled and not requests

    asyncio.run(verify())
