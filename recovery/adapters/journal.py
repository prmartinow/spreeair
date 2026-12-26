"""One DBOS worker. Commit intent before I/O, never replay a send on recovery."""

import json
import os
import sqlite3
from pathlib import Path

from dbos import DBOS, SetWorkflowID


def connect(path):
    return sqlite3.connect(path, timeout=5)


def initialize_actions(root):
    root = Path(root).resolve()
    for file, sql in [
        (
            "actions",
            "create table if not exists actions(id text primary key,scope text unique,terms text,state text,receipt text)",
        ),
        ("actions", "create table if not exists conflicts(id text primary key)"),
        (
            "authority",
            "create table if not exists receipts(id text primary key,scope text,terms text,result text,ref text)",
        ),
        ("authority", "create table if not exists attempts(id text)"),
    ]:
        with connect(root / file) as db:
            db.execute(sql)


def setup(root):
    root = Path(root).resolve()
    initialize_actions(root)
    DBOS(
        config={
            "name": "offline-recovery",
            "system_database_url": f"sqlite:///{root / 'workflow.sqlite'}",
            "admin_server": False,
            "enable_otlp": False,
        }
    )
    DBOS.launch()


def pending(root, scope):
    with connect(root / "actions") as db:
        return db.execute(
            "select id,terms,state,receipt from actions where scope=?", (scope,)
        ).fetchone()


def readback(root, scope, *, persist=True):
    # Serialize reconciliation with the intent writer. Pin the first reference
    # and terminal outcome even when the authority temporarily disappears.
    with connect(root / "actions") as log:
        log.execute("begin immediate" if persist else "begin")
        row = log.execute(
            "select id,terms,state,receipt from actions where scope=?", (scope,)
        ).fetchone()
        if not row:
            return None
        op, terms, previous, pinned = row
        unknown = {
            "id": op,
            "state": "unknown",
            "ref": None,
            "terms": json.loads(terms),
        }
        if log.execute("select 1 from conflicts where id=?", (op,)).fetchone():
            return unknown
        try:
            with connect(root / "authority") as db:
                receipt = db.execute(
                    "select scope,terms,result,ref from receipts where id=?", (op,)
                ).fetchone()
        except sqlite3.OperationalError:
            return unknown
        if not receipt:
            return unknown
        state, ref = receipt[2:]
        if (
            receipt[:2] != (scope, terms)
            or state not in ("confirmed", "rejected", "pending")
            or not isinstance(ref, str)
            or not ref.strip()
            or (pinned and ref != pinned)
            or (previous in ("confirmed", "rejected") and state != previous)
        ):
            if persist:
                log.execute("insert or ignore into conflicts values(?)", (op,))
            return unknown
        if persist:
            log.execute(
                "update actions set state=?,receipt=? where id=?", (state, ref, op)
            )
        return {**unknown, "state": state, "ref": ref}


@DBOS.step()
def once(directory, op, scope, terms, fault):
    root = Path(directory)
    with connect(root / "actions") as db:
        send = db.execute(
            "insert or ignore into actions values(?,?,?,'unknown',null)",
            (op, scope, terms),
        ).rowcount
    if send:
        with connect(root / "authority") as db:
            db.execute("insert into attempts values(?)", (op,))
            if fault != "missing":
                db.execute(
                    "insert into receipts values(?,?,?,?,?)",
                    (
                        op,
                        scope,
                        terms if fault != "mismatch" else "{}",
                        fault if fault in ("pending", "rejected") else "confirmed",
                        "REF-" + op[:8],
                    ),
                )
        if fault == "crash":
            os._exit(73)
    return readback(root, scope)


@DBOS.workflow()
def workflow(directory, op, scope, terms, fault):
    return once(directory, op, scope, terms, fault)


def execute(root, op, scope, terms, fault=""):
    with SetWorkflowID(op):
        workflow(str(root), op, scope, json.dumps(terms, sort_keys=True), fault)
    # A cached workflow completion cannot establish the latest external outcome.
    row = readback(root, scope)
    if not row or row["id"] != op or row["terms"] != terms:
        return {"id": op, "terms": terms, "state": "unknown", "ref": None}
    return row
