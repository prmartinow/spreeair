"""One private rehearsal process. No free-form values or automatic exports."""

import json
import re
import secrets
import sqlite3
import time
from datetime import datetime, timezone

SERVICE = "spreeair-pilot"


def opaque(n):
    return secrets.token_hex(n - 1) + f"{secrets.randbelow(255) + 1:02x}"


def encode(data):
    return json.dumps(data, separators=(",", ":")).encode()


def pair(scope, start, ms):
    if (
        not re.fullmatch(r"[a-z]{2,20}\.internal", scope)
        or type(ms) is not int
        or not 1 <= ms <= 300000
        or type(start) is not int
        or not 10**18 <= start < 10**19 - ms * 1000000
    ):
        raise ValueError()
    event_id = opaque(16)
    event = encode(
        dict(
            specversion="1.0",
            source="urn:" + scope.replace(".", ":") + ":" + SERVICE,
            subject=SERVICE,
            id=event_id,
            type=scope + ".spreeair.pilot.duration.v1",
            time=datetime.fromtimestamp(start // 10**9, timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
            data=dict(duration_ms=ms),
        )
    )

    def attr(key, value):
        return dict(key=key, value=dict(stringValue=value))

    span = dict(
        traceId=opaque(16),
        spanId=opaque(8),
        name=scope + ".request",
        startTimeUnixNano=str(start),
        endTimeUnixNano=str(start + ms * 1000000),
        attributes=[attr("langfuse.observation.type", "span")],
    )
    trace = encode(
        dict(
            resourceSpans=[
                dict(
                    resource=dict(attributes=[attr("service.name", SERVICE)]),
                    scopeSpans=[dict(scope=dict(name=scope), spans=[span])],
                )
            ]
        )
    )
    return [(event_id, "usage", event), (span["traceId"], "trace", trace)]


class Outbox:
    def __init__(self, path, scope="lab.internal"):
        self.scope = scope
        self.db = sqlite3.connect(path, timeout=0)
        self.db.execute("""create table if not exists outgoing(
        id text primary key, kind text, body blob, state text default 'local')""")

    def record(self, start, ms):
        with self.db:
            if self.db.execute("select count(*) from outgoing").fetchone()[0] >= 4096:
                raise BufferError()
            self.db.executemany(
                "insert into outgoing(id,kind,body) values(?,?,?)",
                pair(self.scope, start, ms),
            )

    async def deliver(self, kind, post):
        # Claim before the await. A lost response or crash needs reconciliation.
        if kind not in ("usage", "trace"):
            raise ValueError()
        with self.db:
            row = self.db.execute(
                """update outgoing set state='unknown'
              where id=(select id from outgoing where state='local' and kind=? order by rowid limit 1)
              returning id,body""",
                (kind,),
            ).fetchone()
        if not row:
            return
        ident, body = row
        status = await post(body)
        if status == (204 if kind == "usage" else 200):
            with self.db:
                self.db.execute(
                    "update outgoing set state='accepted' where id=?", (ident,)
                )
        return ident


class Intervals:
    def __init__(self, outbox, clock=time.monotonic_ns, wall=time.time_ns):
        self.outbox, self.clock, self.wall = outbox, clock, wall
        self.sid = None
        self.total = 0
        self.available = True

    def join(self, sid):
        if not sid or sid == self.sid:
            return
        self.leave()
        self.sid = sid
        self.started = self.clock()
        self.walltime = self.wall()

    def elapsed(self):
        return (self.clock() - self.started) // 1000000 if self.sid else 0

    def leave(self, sid=None):
        if not self.sid or (sid is not None and sid != self.sid):
            return
        ms = self.elapsed()
        self.sid = None
        self.total += ms
        if ms > 0:
            try:
                self.outbox.record(self.walltime, ms)
            except (sqlite3.Error, BufferError, ValueError):
                self.available = False

    def snapshot(self):
        return {
            "measured_ms": self.total + self.elapsed(),
            "export": "local" if self.available else "unknown",
            "committed_ms": None,
        }
