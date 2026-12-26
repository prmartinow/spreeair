import subprocess
import sys

from adapters import journal
from domains.spreeair.cases import PEOPLE
from domains.spreeair.service import answer, intent, result, terms


def test_consent():
    for text in [
        "Yes but only free",
        "ja falls kostenlos",
        "yes?",
        "yes, and another flight",
    ]:
        assert "agree" not in intent(text)
    assert not terms("flight", PEOPLE[3])
    for lang in ["en", "de"]:
        for guided in [True, False]:
            assert all(
                x in answer("Hamburg", lang, guided)
                for x in ["16:40", "16:30", "15:50"]
            )
        for state in ["confirmed", "pending", "rejected", "unknown"]:
            s = result(
                {"terms": {"kind": "callback"}, "state": state, "ref": "r"}, lang
            )
            assert ("Europe/Berlin" in s) == (state == "confirmed")


def test_process_death(tmp_path):
    script = """from adapters.journal import *
import sys
root=Path(sys.argv[1])
setup(root)
try:
    if sys.argv[2]=='first':
        execute(root,'one','a',dict(kind='flight'),'crash')
    else:
        assert execute(root,'one','a',dict(kind='flight'),'crash')['state']=='confirmed'
        for fault in ['pending','missing','mismatch','rejected']:
            state=execute(root,fault,fault,dict(kind='callback'),fault)['state']
            assert state==({'pending':'pending','rejected':'rejected'}.get(fault,'unknown'))
        with connect(root/'authority') as db:
            db.execute("update receipts set result='confirmed' where id='pending'")
        assert readback(root,'pending')['state']=='confirmed'
finally:DBOS.destroy()
"""
    for mode, rc in (("first", 73), ("second", 0)):
        p = subprocess.run(
            [sys.executable, "-c", script, str(tmp_path), mode], check=False, timeout=30
        )
        assert p.returncode == rc
    with journal.connect(tmp_path / "authority") as db:
        assert db.execute(
            "select count(*),count(distinct id) from attempts"
        ).fetchone() == (5, 5)


def test_receipt_conflicts_survive_restart(tmp_path):
    journal.setup(tmp_path)
    try:
        for index, (field, value) in enumerate(
            [
                ("ref", "another"),
                ("result", "rejected"),
                ("result", "pending"),
                ("scope", "wrong-trip"),
                ("terms", "{}"),
            ]
        ):
            op = f"op{index}"
            booking = {"kind": "flight", "booking": op}
            row = journal.execute(tmp_path, op, op, booking)
            assert row["state"] == "confirmed"
            pinned = journal.pending(tmp_path, op)
            with journal.connect(tmp_path / "authority") as db:
                original = db.execute(
                    "select * from receipts where id=?", (op,)
                ).fetchone()
                db.execute("delete from receipts where id=?", (op,))
            assert journal.readback(tmp_path, op)["state"] == "unknown"
            assert journal.pending(tmp_path, op) == pinned
            with journal.connect(tmp_path / "authority") as db:
                db.execute("insert into receipts values(?,?,?,?,?)", original)
                db.execute(f"update receipts set {field}=? where id=?", (value, op))
            assert journal.readback(tmp_path, op, persist=False)["state"] == "unknown"
            assert journal.execute(tmp_path, op, op, booking)["ref"] is None
            assert journal.pending(tmp_path, op) == pinned
            with journal.connect(tmp_path / "authority") as db:
                db.execute(
                    "insert or replace into receipts values(?,?,?,?,?)", original
                )
    finally:
        journal.DBOS.destroy()
    journal.initialize_actions(tmp_path)
    for index in range(5):
        row = journal.readback(tmp_path, f"op{index}")
        assert row["state"] == "unknown" and row["ref"] is None
    with journal.connect(tmp_path / "authority") as db:
        assert db.execute("select count(*) from attempts").fetchone() == (5,)
