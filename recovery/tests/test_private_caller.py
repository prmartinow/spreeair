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
