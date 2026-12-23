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
