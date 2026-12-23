import asyncio
import json
import time
from types import SimpleNamespace
from uuid import UUID

import pytest
from yarl import URL

from private_caller import Caller, body, check_expiry, selected, unique


def test_admission():
    for action, status in [("start", None), ("join", "a" * 32), ("end", "a" * 32)]:
        raw = body(action, status)
        parsed = json.loads(raw)
        assert UUID(parsed["request_id"]).version == 4
        assert (
            parsed["action"] == action
            and raw == json.dumps(parsed, separators=(",", ":")).encode()
        )
        assert parsed.get("slot") == ("a" if action == "join" else None)
    for action, sid in [
        ("start", "b" * 32),
        ("join", "BAD"),
        ("rejoin", "a" * 32),
        ("join", "A" * 32),
        ("end", None),
    ]:
        with pytest.raises(PermissionError):
            body(action, sid)
    with pytest.raises(PermissionError):
        json.loads('{"expires":1,"expires":2}', object_pairs_hook=unique)


def test_cutoff():
    now = time.time()
    for value in (now - 1, now + 15, True, None, float("nan"), now + 125):
        with pytest.raises(PermissionError):
            check_expiry(value, now + 10, 15)
    with pytest.raises(PermissionError):
        Caller("192.0.2.1", "edge.invalid", "worker", now + 95)
    check_expiry(now + 4, now + 6, 15)


def test_no_retry_after_ambiguous_send():
    async def probe():
        client = Caller("192.0.2.1", "edge.invalid", "worker", time.time() + 30)
        client.ticket_expiry = time.time() + 9
        client.action = "start"
        sent = []

        async def lost(req):
            sent.append(req.method)
            raise ConnectionResetError

        for method, url in (
            ("GET", "wss://192.0.2.1:18496/rtc/v1"),
            ("POST", "https://192.0.2.1:18492/livekit/v1/speedair/spreeair/admission"),
        ):
            req = SimpleNamespace(method=method, url=URL(url))
            with pytest.raises(ConnectionResetError):
                await client.once(req, lost)
            with pytest.raises(PermissionError):
                await client.once(req, lost)
        assert sent == ["GET", "POST"]

    asyncio.run(probe())


def test_tcp_selected_only():
    def item(name, **fields):
        return SimpleNamespace(
            HasField=lambda key: key == name, **{name: SimpleNamespace(**fields)}
        )

    dst = SimpleNamespace(address="192.0.2.1", port=30781, protocol="tcp")
    stats = SimpleNamespace(
        publisher_stats=[],
        subscriber_stats=[
            item(
                "transport", transport=SimpleNamespace(selected_candidate_pair_id="s")
            ),
            item(
                "candidate_pair",
                rtc=SimpleNamespace(id="s"),
                candidate_pair=SimpleNamespace(remote_candidate_id="r"),
            ),
            item("remote_candidate", rtc=SimpleNamespace(id="r"), candidate=dst),
        ],
    )
    assert selected(stats, "192.0.2.1") == 1
    for field, v in [("protocol", "udp"), ("port", 443), ("address", "192.0.2.2")]:
        old = getattr(dst, field)
        setattr(dst, field, v)
        with pytest.raises(PermissionError):
            selected(stats, "192.0.2.1")
        setattr(dst, field, old)
    stats.subscriber_stats = []
    with pytest.raises(PermissionError):
        selected(stats, "192.0.2.1")


def test_closed_or_mic_only():
    from private_caller import MIC, ready

    p = SimpleNamespace(
        hidden=False,
        can_subscribe_metrics=False,
        can_publish_data=False,
        can_update_metadata=False,
        can_manage_agent_session=False,
        can_publish=False,
        can_subscribe=False,
        can_publish_sources=[],
    )
    assert not ready(p)
    p.can_subscribe = True
    with pytest.raises(PermissionError):
        ready(p)
    p.can_publish = True
    p.can_publish_sources = [MIC]
    assert ready(p)
    for name in (
        "can_publish_data",
        "can_manage_agent_session",
        "can_update_metadata",
        "hidden",
        "can_subscribe_metrics",
    ):
        setattr(p, name, True)
        with pytest.raises(PermissionError):
            ready(p)
        setattr(p, name, False)


def test_no_worker_substitution_during_hold():
    from unittest.mock import patch

    from private_caller import wait_for_grants

    async def check():
        me = SimpleNamespace(sid="local", permissions=None)
        peer = SimpleNamespace(sid="worker1", permissions=None)
        room = SimpleNamespace(
            local_participant=me, remote_participants={"voice": peer}
        )
        with patch("private_caller.ready", return_value=False):
            task = asyncio.create_task(wait_for_grants(room, "voice", asyncio.Event()))
            await asyncio.sleep(0)
            peer.sid = "worker2"
            with pytest.raises(PermissionError):
                await asyncio.wait_for(task, 1)

    asyncio.run(check())
