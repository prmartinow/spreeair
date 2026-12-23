import asyncio
import json
from datetime import datetime
from uuid import uuid4

import httpx
import pytest

from domains.spreeair.competition import CompetitionReads, Unavailable
from domains.spreeair.receiver import PREFIX, Receiver


def case(condition="ok"):
    live = True
    calls = []

    def mock(req):
        nonlocal live
        assert req.method == "GET" and not req.headers.get("authorization")
        key = req.url.path.removeprefix("/api/v1/")
        calls.append(key)
        if key == "passagiere":
            assert dict(req.url.params) == {"vorname": "Alex", "nachname": "Winter"}
            body = {"treffer": [{"id": "x"}, {"id": "y"}]}
        elif key in ("passagiere/x", "passagiere/y"):
            body = {
                "id": key[-1],
                "status": "GESTRANDET",
                "vorname": "Alex",
                "nachname": "Winter",
                "geburtsjahr": 1991,
                "wohnort": "Kiel"
                if key[-1] == "x" or condition == "ambiguous"
                else "Bremen",
                "ursprungsflug": "SPR123",
                "ziel": "HAM",
            }
            if condition == "changed" and calls.count("passagiere/x") >= 3:
                body["ziel"] = "FRA"
        elif key == "regeln":
            body = {"version": "v3", "regeln": ["test"]}
        elif key == "lage":
            body = {
                "meldungen": [
                    {
                        "zeit": "2026-12-01T10:00",
                        "text": "Alle Flüge nach HAM heute annulliert",
                    }
                ]
                if condition == "closed"
                else []
            }
        elif key == "fluege":
            assert dict(req.url.params) == {"ziel": "HAM"}
            body = {"fluege": [{"id": "a", "ziel": "HAM"}]}
        else:
            assert key == "fluege/a"
            if condition == "late":
                live = False
            body = {
                "id": "a",
                "ziel": "FRA" if condition == "mismatch" else "HAM",
                "datum": "2026-12-01",
                "abflug": "10:30",
                "stat": "DLY",
                "verspaetungMin": 5 if condition == "past" else 45,
                "flugNr": "SPR456",
                "freiePlaetze": 2 if condition == "protected" else 3,
                "prioPlaetze": 2,
            }
        return httpx.Response(200, json=body)

    box = Receiver(
        CompetitionReads(httpx.MockTransport(mock), clock=lambda: 1),
        lambda: datetime.fromisoformat("2026-12-01T11:00:00+01:00"),
    )

    def call(op="verify", session="A", generation=1, body=None, rid=None, **args):
        data = (
            {
                "first": "Alex",
                "last": "Winter",
                "year": "1991",
                "city": "Kiel",
                "original_flight": "SPR123",
                "session": session,
            }
            if op == "verify"
            else {}
        )
        data.update(generation=generation, request_id=rid or str(uuid4()))
        data.update(args)
        return asyncio.run(
            box.receive(
                PREFIX + op,
                body or json.dumps(data).encode(),
                session=session,
                generation=generation,
                cutoff=10,
                current=lambda: live,
            )
        )

    return box, call, calls


def test_binding_and_projection():
    box, call, _calls = case()
    rid = str(uuid4())
    token = call(rid=rid)
    for check in [
        lambda: call(rid=rid),
        lambda: call(session="B"),
        lambda: call("rules", generation=2, **token),
        lambda: call("rules", session="B", **token),
        lambda: call("alternatives", id="a", **token),
    ]:
        with pytest.raises(Unavailable):
            check()
    assert call("rules", **token)["hotels_closed"]
    response = call("alternatives", **token)
    assert response["options"] == [
        {
            "id": "a",
            "destination": "HAM",
            "number": "SPR456",
            "departure": "2026-12-01T11:15:00+01:00",
            "status": "DLY",
            "available": 1,
        }
    ]
    assert "Kiel" not in repr(response)
    box.release("A", 1)
    with pytest.raises(Unavailable):
        call("rules", **token)
    assert call(session="B") != token


@pytest.mark.parametrize(
    "condition",
    ["late", "mismatch", "changed", "ambiguous", "past", "protected", "closed"],
)
def test_fail_closed(condition):
    _box, call, _calls = case(condition)
    if condition in ("past", "protected", "closed"):
        assert not call("alternatives", **call())["options"]
    else:
        with pytest.raises(Unavailable):
            call("alternatives", **call())


def test_no_arbitrary_forwarding():
    _box, call, calls = case()
    for attempt in [
        lambda: call(first="*"),
        lambda: call(first="A/B"),
        lambda: call("verify?"),
        lambda: call("write"),
        lambda: call(body=b'{"a":1,"a":2}'),
        lambda: call(body=b"A" * 1025),
        lambda: call(authorization="x"),
    ]:
        with pytest.raises(Unavailable):
            attempt()
    assert not calls
