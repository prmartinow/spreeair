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
    row = pending(root, scope)
    if not row:
        return None
    op, terms, _, _ = row
    with connect(root / "authority") as db:
        receipt = db.execute(
            "select result,ref from receipts where id=? and scope=? and terms=?",
            (op, scope, terms),
        ).fetchone()
    state, ref = "unknown", None
    if receipt and receipt[0] in ("confirmed", "rejected", "pending") and receipt[1]:
        state, ref = receipt
    if persist:
        with connect(root / "actions") as db:
            db.execute(
                "update actions set state=?,receipt=coalesce(?,receipt) where id=?",
                (state, ref, op),
            )
    return {"id": op, "state": state, "ref": ref, "terms": json.loads(terms)}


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
        return workflow(str(root), op, scope, json.dumps(terms, sort_keys=True), fault)
