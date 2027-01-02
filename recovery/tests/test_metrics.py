import asyncio
import json

import pytest

from adapters.metrics import Intervals, Outbox, duration
from app.telemetry import DURATION, Sender

T = 1798000000000000000


def test_local_intervals(tmp_path):
    box = Outbox(tmp_path / "events")
    now = 0
    x = Intervals(box, lambda: now * 1000000, lambda: T + now * 1000000)
    x.join("first")
    now = 500
    x.join("first")
    now = 1250
    x.join("replacement")
    x.leave("first")
    now = 1500
    x.leave()
    now = 20000
    x.leave()
    assert x.snapshot() == {
        "measured_ms": 1500,
        "export": "local",
        "committed_ms": None,
    }
    rows = box.db.execute("select id,kind,body from outgoing").fetchall()
    assert len(rows) == len({r[0] for r in rows}) == 2
    for (ident, kind, body), ms in zip(rows, [1250, 250], strict=True):
        assert b"first" not in body and b"replacement" not in body and b" " not in body
        assert kind == "usage"
        event = json.loads(body)
        assert list(event) == [
            "specversion",
            "source",
            "subject",
            "id",
            "type",
            "time",
            "data",
        ]
        assert event["id"] == ident and event["data"] == {"duration_ms": ms}
    box.db.close()
    x.join("last")
    now += 1
    x.leave()
    assert x.snapshot()["export"] == "unknown"


def test_ambiguous_never_replayed(tmp_path, monkeypatch):
    path = tmp_path / "events"
    sent = []
    monkeypatch.setenv("SPREEAIR_DURATION_ENABLED", "1")

    async def lost(body):
        sent.append(body)
        raise TimeoutError

    async def verify():
        box = Outbox(path)
        box.sender = Sender(DURATION)
        monkeypatch.setattr(box.sender, "_post", lost)
        box.record(T, 1)
        await asyncio.gather(*box.sender.tasks)
        ident, body, state = box.db.execute(
            "select id,body,state from outgoing"
        ).fetchone()
        assert (body, state) == (sent[0], "unknown")
        box.db.close()
        box = Outbox(path)
        box.sender = Sender(DURATION)
        monkeypatch.setattr(box.sender, "_post", lost)
        box.sender.submit_duration(ident, body, box)
        await asyncio.gather(*box.sender.tasks)
        assert sent == [body]
        box.db.close()

    asyncio.run(verify())


def test_duration_contract(tmp_path):
    for bad in (0, -1, 300001, True, 1.1):
        with pytest.raises(ValueError):
            duration(T, bad)
    box = Outbox(tmp_path / "events")
    box.record(T, 600999)
    events = [json.loads(row[0]) for row in box.db.execute("select body from outgoing")]
    assert len({e["id"] for e in events}) == 3
    assert [e["data"]["duration_ms"] for e in events] == [300000, 300000, 999]
    assert [e["time"] for e in events] == [
        "2026-12-23T04:31:40Z",
        "2026-12-23T04:36:40Z",
        "2026-12-23T04:36:40Z",
    ]
