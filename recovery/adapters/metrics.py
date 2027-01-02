"""Private, server-measured active intervals. No inference or price estimates."""

import json
import secrets
import sqlite3
import time
from datetime import UTC, datetime

SERVICE = "spreeair-pilot"
SEGMENT_MS = 300_000


def opaque(n):
    return secrets.token_hex(n - 1) + f"{secrets.randbelow(255) + 1:02x}"


def encode(data):
    return json.dumps(data, separators=(",", ":")).encode()


def duration(start, ms):
    if (
        type(ms) is not int
        or not 1 <= ms <= SEGMENT_MS
        or type(start) is not int
        or not 10**18 <= start < 10**19 - ms * 1_000_000
    ):
        raise ValueError()
    end = start + ms * 1_000_000
    ident = opaque(16)
    return ident, encode(
        {
            "specversion": "1.0",
            "source": "urn:vega:internal:spreeair-pilot",
            "subject": SERVICE,
            "id": ident,
            "type": "vega.internal.spreeair.pilot.duration.v1",
            "time": datetime.fromtimestamp(end // 10**9, UTC).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
            "data": {"duration_ms": ms},
        }
    )


class Outbox:
    def __init__(self, path):
        self.sender = None
        self.db = sqlite3.connect(path, timeout=0)
        self.db.execute("""create table if not exists outgoing(
        id text primary key, kind text, body blob, state text default 'local')""")

    def record(self, start, ms):
        if type(ms) is not int or ms <= 0 or type(start) is not int:
            raise ValueError()
        count = (ms + SEGMENT_MS - 1) // SEGMENT_MS
        with self.db:
            if (
                self.db.execute("select count(*) from outgoing").fetchone()[0] + count
                > 4096
            ):
                raise BufferError()
            rows = [
                duration(start + offset * 1_000_000, min(SEGMENT_MS, ms - offset))
                for offset in range(0, ms, SEGMENT_MS)
            ]
            self.db.executemany(
                "insert into outgoing(id,kind,body) values(?,'usage',?)", rows
            )
        # Only fresh measurements are eligible. Never drain historical lab rows,
        # ambiguous deliveries or pending entries automatically after restart.
        if self.sender:
            for ident, body in rows:
                self.sender.submit_duration(ident, body, self)
        return [ident for ident, _ in rows]

    def transition(self, ident, body, previous, state):
        with self.db:
            return (
                self.db.execute(
                    """update outgoing set state=? where id=? and kind='usage'
                and body=? and state=?""",
                    (state, ident, body, previous),
                ).rowcount
                == 1
            )


class Intervals:
    def __init__(self, outbox, clock=time.monotonic_ns, wall=time.time_ns):
        self.outbox, self.clock, self.wall = outbox, clock, wall
        self.sid = None
        self.total = 0
        self.available = True
        self.ids = set()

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
                self.ids.update(self.outbox.record(self.walltime, ms))
            except (sqlite3.Error, BufferError, ValueError, RuntimeError, OSError):
                self.available = False

    def snapshot(self):
        state = "local"
        if self.outbox.sender and self.ids:
            state = "pending"
            # Check only receipts belonging to this interaction. Even a 204
            # stays pending until the native sink is reconciled independently.
            for ident, result in self.outbox.sender.receipts:
                if ident in self.ids and result != "accepted":
                    self.available = False
            if not self.outbox.sender.enabled:
                self.available = False
        return {
            "measured_ms": self.total + self.elapsed(),
            "export": state if self.available else "unknown",
            "committed_ms": None,
        }
