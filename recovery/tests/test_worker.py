import asyncio
import json
import time
from dataclasses import asdict, replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from livekit.protocol import agent

import worker
from adapters.native import model_for


@pytest.fixture
def lease(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    for k in list(worker.os.environ):
        if k.startswith(("LIVEKIT_", "OPENAI_")) or k.lower().endswith("_proxy"):
            monkeypatch.delenv(k)
    lease = worker.Lease(
        "gen",
        tmp_path.name.replace("-", "_"),
        "room",
        "RM1",
        "guest",
        "PA1",
        "voice",
        int(time.time() * 1000) + 30000,
        1,
        "mock",
        worker.SIGNAL,
        worker.MOCK,
    )
    (tmp_path / "lease.json").write_text(json.dumps(asdict(lease)))
    return lease


def state(lease, phase="armed"):
    (worker.ROOT / "current.json").write_text(
        json.dumps(
            {
                "generation": "gen",
                "attempt_id": lease.attempt_id,
                "phase": phase,
                "until_ms": lease.expires_ms,
                "worker_id": "",
                "job_id": "",
                "worker_sid": "",
                "dispatch_id": "",
            }
        )
    )


def offer(lease):
    job = agent.Job(
        id="AJ1",
        dispatch_id="AD1",
        agent_name=worker.NAME,
        room={"name": "room", "sid": "RM1"},
        metadata=json.dumps({"generation": "gen", "attempt_id": lease.attempt_id}),
    )
    return SimpleNamespace(job=job, accept=AsyncMock(), reject=AsyncMock())


def test_lease_denials(lease):
    for changes in (
        {"expires_ms": 0},
        {"version": True},
        {"mode": "live"},
        {"livekit_url": "ws://example.invalid"},
        {"mock_url": "http://localhost:8787/v1"},
        {"caller_sid": ""},
        {"attempt_id": "../"},
        {"worker_identity": "guest"},
    ):
        with pytest.raises(PermissionError):
            replace(lease, **changes).validate()
    with pytest.raises(FileNotFoundError):
        lease.state()
    state(lease)
    assert lease.state()["phase"] == "armed"
    with pytest.raises(PermissionError):
        replace(lease, room="other").state()
    with pytest.raises(PermissionError):
        json.loads('{"key":1,"key":2}', object_pairs_hook=worker.unique)


def test_named_one_shot(lease):
    async def run():
        state(lease)
        server = worker.make_server(lease, "test")
        assert (
            server._token_mode
            and server._agent_name == worker.NAME
            and server._max_retry == 0
        )
        assert (
            not server._permissions.can_publish
            and not server._permissions.can_subscribe
        )
        request = offer(lease)
        await server._request_fnc(request)
        request.reject.assert_awaited_once()
        server._id = "AW1"
        state(lease, "pending")
        for field, value in (
            ("agent_name", "another"),
            ("id", ""),
            ("dispatch_id", ""),
            ("metadata", "{}"),
            ("type", agent.JT_PARTICIPANT),
            ("enable_recording", True),
        ):
            req = offer(lease)
            setattr(req.job, field, value)
            await server._request_fnc(req)
            req.reject.assert_awaited_once()
        for field in ("name", "sid"):
            req = offer(lease)
            setattr(req.job.room, field, "other")
            await server._request_fnc(req)
            req.reject.assert_awaited_once()
        a, b = offer(lease), offer(lease)
        await asyncio.gather(server._request_fnc(a), server._request_fnc(b))
        a.accept.assert_awaited_once_with(identity="voice")
        b.reject.assert_awaited_once()
        b.accept.assert_not_awaited()

    asyncio.run(run())


def test_no_ambient_overrides(lease, monkeypatch):
    for key in (
        "LIVEKIT_AGENT_NAME_OVERRIDE",
        "LIVEKIT_TOKEN",
        "LIVEKIT_API_SECRET",
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "HTTPS_PROXY",
    ):
        with monkeypatch.context() as m:
            m.setenv(key, "invalid")
            with pytest.raises(PermissionError):
                worker.check_environment()
    monkeypatch.setenv("OPENAI_BASE_URL", "http://example.invalid")
    model = model_for(worker.GPT, "offline", None)
    assert model._opts.base_url == "https://api.openai.com/v1"
    assert (
        model._opts.conn_options.max_retry == 0
        and model._opts.max_session_duration is None
    )
    assert (
        not model._opts.delegation_recovery and not model._opts.resend_unheard_results
    )


def test_child_rejects_wrong_job_and_untrusted_url(lease):
    async def run():
        for bad in ("job_id", "worker_id", "dispatch_id", "url"):
            grant = {
                "phase": "assigned",
                "worker_id": "AW1",
                "job_id": "AJ1",
                "dispatch_id": "AD1",
                "worker_sid": "",
                "generation": "gen",
                "attempt_id": lease.attempt_id,
                "until_ms": lease.expires_ms,
            }
            if bad != "url":
                grant[bad] = "other"
            (worker.ROOT / "current.json").write_text(json.dumps(grant))
            ctx = SimpleNamespace(
                job=offer(lease).job,
                room=SimpleNamespace(isconnected=lambda: False),
                proc=SimpleNamespace(
                    userdata={"lease": lease, "deadline": time.monotonic() + 2}
                ),
                worker_id="AW1",
                _info=SimpleNamespace(
                    url="ws://foreign" if bad == "url" else worker.SIGNAL
                ),
                shutdown=lambda **_: None,
                add_shutdown_callback=lambda _: None,
                connect=AsyncMock(),
            )
            await worker.run_job(ctx)
            ctx.connect.assert_not_awaited()
            lease.closed.unlink()

    asyncio.run(run())


def test_ack_is_not_effective_configuration():
    for bad in (
        {"type": "session.updated"},
        {"type": "error", "error": {"code": "responses_validation_failed"}},
        {"type": "session.output_audio.delta"},
        {"type": "response.event", "delegation_id": "foreign"},
    ):
        stop = asyncio.Event()
        observer = worker.Evidence(stop.set)
        observer({"type": "session.started", "session": {"id": "s1"}})
        assert not observer.complete
        observer(bad)
        assert stop.is_set() and not observer.complete
