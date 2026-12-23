"""One worker, one page capability per visitor. Persist only hashed handles."""

import hashlib
import secrets
import sqlite3
import time
from dataclasses import dataclass
from typing import Protocol


class Denied(Exception):
    pass


class Output(Protocol):
    async def speak(self, text: str): ...
    async def close(self): ...


@dataclass(frozen=True)
class Call:
    page: str
    generation: int
    thread: str
    subject: str
    case: str


class Sessions:
    def __init__(self, path, clock=time.time, lease=90):
        self.now = clock
        self.lease = lease
        self.conn = sqlite3.connect(path)
        self.conn.execute("""create table if not exists pages(
            page text primary key, generation integer, thread text, subject text unique,
            scope text, expires real, deadline real)""")

        self.conn.execute("""create table if not exists links(thread text primary key,
          mode text, deadline real, paused integer)""")

    def remember(self, call, mode, seconds):
        self.check(call)
        with self.conn:
            self.conn.execute(
                "insert into links values(?,?,?,0)",
                (call.thread, mode, self.now() + seconds),
            )

    def pause(self, call, paused):
        self.check(call)
        with self.conn:
            self.conn.execute(
                "update links set paused=? where thread=?", (int(paused), call.thread)
            )

    def recover(self, call):
        self.check(call)
        row = self.conn.execute(
            "select mode,deadline,paused from links where thread=? and deadline>?",
            (call.thread, self.now()),
        ).fetchone()
        if not row:
            raise Denied()
        with self.conn:
            n = self.conn.execute(
                "update pages set generation=generation+1 where page=? and thread=? and generation=? and expires>?",
                (call.page, call.thread, call.generation, self.now()),
            ).rowcount
            if n != 1:
                raise Denied()
        return (
            self.get(call.page, call.generation + 1),
            row[0],
            row[1] - self.now(),
            bool(row[2]),
        )

    def admit(self):
        token = secrets.token_urlsafe(32)
        with self.conn:
            self.conn.execute(
                "insert into pages values(?,0,null,null,null,?,?)",
                (self.key(token), self.now() + 1800, self.now() + 3600),
            )
        return token

    @staticmethod
    def key(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def get(self, page, generation=None):
        row = self.conn.execute(
            "select page,generation,thread,subject,scope from pages where page=? and expires>? and deadline>?",
            (page, self.now(), self.now()),
        ).fetchone()
        if not row or (generation is not None and row[1] != generation):
            raise Denied()
        return Call(*row)

    def start(self, page, generation):
        with self.conn:
            n = self.conn.execute(
                """update pages set generation=generation+1,thread=?,expires=min(?,deadline)
             where page=? and generation=? and thread is null and expires>?""",
                (
                    secrets.token_hex(16),
                    self.now() + self.lease,
                    page,
                    generation,
                    self.now(),
                ),
            ).rowcount
            if not n:
                raise Denied()
        return self.get(page, generation + 1)

    def claim(self, call, subject, case):
        if not subject or not case or not call.thread:
            raise Denied()
        try:
            with self.conn:
                self.conn.execute("delete from pages where expires<=?", (self.now(),))
                n = self.conn.execute(
                    """update pages set subject=?,scope=? where page=? and generation=?
                  and thread=? and subject is null and expires>?""",
                    (
                        subject,
                        case,
                        call.page,
                        call.generation,
                        call.thread,
                        self.now(),
                    ),
                ).rowcount
                if n != 1:
                    raise Denied()
        except sqlite3.IntegrityError as e:
            raise Denied() from e
        return self.get(call.page, call.generation)

    def check(self, call, renew=False):
        if not call.thread or self.get(call.page, call.generation) != call:
            raise Denied()
        if renew:
            with self.conn:
                self.conn.execute(
                    "update pages set expires=min(?,deadline) where page=? and generation=?",
                    (self.now() + self.lease, call.page, call.generation),
                )

    def end(self, call, logout=False):
        self.get(call.page, call.generation)
        with self.conn:
            self.conn.execute("delete from links where thread=?", (call.thread,))
            self.conn.execute(
                (
                    "delete from pages"
                    if logout
                    else """update pages set generation=generation+1,
              thread=null,subject=null,scope=null,expires=min(deadline,?)"""
                )
                + " where page=? and generation=?",
                (() if logout else (self.now() + 1800,)) + (call.page, call.generation),
            )


class Idle:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.since = clock()
        self.busy = set()
        self.paused = False

    def activity(self, key, active):
        if active:
            self.busy.add(key)
        else:
            self.busy.discard(key)
        self.since = self.clock()

    async def tick(self, output):
        if not self.busy and not self.paused and self.clock() - self.since >= 10:
            self.paused = True
            await output.close()
        return self.paused
