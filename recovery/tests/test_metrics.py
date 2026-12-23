import asyncio
import json
import pytest
from adapters.metrics import Outbox, Intervals, pair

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
    assert x.snapshot() == dict(measured_ms=1500, export="local", committed_ms=None)
    rows = box.db.execute("select id,kind,body from outgoing").fetchall()
    assert len(rows) == len(set(r[0] for r in rows)) == 4
    for (ident, kind, body), ms in zip(rows, [1250, 1250, 250, 250], strict=True):
        assert b"first" not in body and b"replacement" not in body and b" " not in body
        if kind == "usage":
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
        else:
            span = json.loads(body)["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
            assert span["traceId"] == ident and len(span["spanId"]) == 16
            assert (
                int(span["endTimeUnixNano"]) - int(span["startTimeUnixNano"])
                == ms * 1000000
            )
    box.db.close()
    x.join("last")
    now += 1
    x.leave()
    assert x.snapshot()["export"] == "unknown"


def test_ambiguous_never_replayed(tmp_path):
    path = tmp_path / "events"
    box = Outbox(path)
    box.record(T, 1)
    sent = []

    async def lost(body):
        sent.append(body)
        raise TimeoutError

    with pytest.raises(TimeoutError):
        asyncio.run(box.deliver("usage", lost))
    box.db.close()
    box = Outbox(path)
    assert asyncio.run(box.deliver("usage", lost)) is None
    assert box.db.execute(
        "select body,state from outgoing where kind='usage'"
    ).fetchone() == (sent[0], "unknown")

    async def accepted(body):
        return 204

    box.record(T, 2)
    ident = asyncio.run(box.deliver("usage", accepted))
    assert box.db.execute(
        "select state from outgoing where id=?", (ident,)
    ).fetchone() == ("accepted",)
    for bad in (0, -1, 300001, True, 1.1):
        with pytest.raises(ValueError):
            pair("lab.internal", T, bad)
