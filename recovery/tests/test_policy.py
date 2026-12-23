import asyncio
import time

import httpx
import pytest

from adapters.recall import MemoryDouble, Scope
from domains.spreeair.competition import CompetitionReads, Unavailable


def test_memory():
    vault = MemoryDouble()
    a = Scope("x", "one", time.time() + 30)
    vault.update(a, "rail", 1)
    assert vault.recall(a, (1, "rail")) == (1, "rail")
    assert vault.recall(a, (2, "flight")) == (2, "flight")
    vault.update(a, "flight", 2)
    for wrong in [Scope("y", "one", a.expires), Scope("x", "two", a.expires)]:
        assert vault.recall(wrong, None) is None
    for invalid in [
        None,
        Scope("", "one", a.expires),
        Scope("x", "", a.expires),
        Scope("x", "one", 0),
    ]:
        for action in (
            lambda invalid=invalid: vault.recall(invalid, None),
            lambda invalid=invalid: vault.update(invalid, "rail", 3),
            lambda invalid=invalid: vault.delete(invalid),
        ):
            with pytest.raises(PermissionError):
                action()
    for fields in [{"bank": "other"}, {"bank": ""}, {"tags": []}, {"tags": ["*"]}]:
        with pytest.raises(PermissionError):
            vault.recall(a, None, **fields)
    vault.online = False
    assert vault.recall(a, (2, "flight")) == (2, "flight")
    vault.delete(a)
    assert vault.items == {}


@pytest.mark.parametrize(
    "failure", ["none", "busy", "outage", "wrong", "old", "late", "missing", "timeout"]
)
def test_airline(failure):
    active = True
    calls = []

    def mock(req):
        nonlocal active
        assert req.method == "GET"
        calls.append(req.url.path)
        if failure == "busy" and len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        if failure == "outage":
            return httpx.Response(503, headers={"Retry-After": "9"})
        if failure == "timeout":
            raise httpx.ReadTimeout("offline")
        if failure == "late":
            active = False
        if req.url.path.endswith("passagiere"):
            return httpx.Response(200, json={"treffer": [{"id": "a"}, {"id": "b"}]})
        if req.url.path.endswith("regeln"):
            return httpx.Response(
                200,
                json={
                    "version": "v1" if failure == "old" else "v3",
                    "regeln": ["test"],
                },
            )
        key = req.url.path[-1]
        return httpx.Response(
            200,
            json={
                "id": "z" if failure == "wrong" else key,
                "vorname": "Alex",
                "nachname": "Winter",
                "geburtsjahr": 1991,
                "wohnort": "Kiel" if key == "b" else "Bremen",
                "ursprungsflug": "SP102",
                "status": "GESTRANDET",
                "ziel": None if failure == "missing" else "BER",
            },
        )

    def run():
        api = CompetitionReads(httpx.MockTransport(mock))
        return asyncio.run(
            api.verify("Alex", "Winter", "1991", "Kiel", "SP102", lambda: active)
        )

    if failure in ("none", "busy"):
        assert run() == "b"
    else:
        with pytest.raises(Unavailable):
            run()
    if failure in ("late", "outage"):
        assert len(calls) == 1
    if failure == "timeout":
        assert len(calls) == 2


def test_conflict():
    from domains.spreeair.options import CONNECTION, OPTIONS, shortlist

    assert shortlist(OPTIONS, CONNECTION, "Hamburg") == ("direct-rail", ["SPR204"])
    assert shortlist([OPTIONS[0], OPTIONS[2]], CONNECTION, "Hamburg") == (
        None,
        ["SPR204"],
    )
