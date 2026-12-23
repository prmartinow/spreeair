import asyncio
from concurrent.futures import ThreadPoolExecutor

import pytest

from adapters.graph import Graph, Summaries
from adapters.reason import Request, compare
from core.goals import Coordinator, reduce
from core.session import Denied, Idle, Sessions
from domains.spreeair.cases import PEOPLE, eligible, synthetic, verify


def test_claim(tmp_path):
    p = tmp_path / "pages"
    s = Sessions(p, lambda: 0)
    calls = [s.start(s.key(s.admit()), 0) for _ in range(5)]

    def claim(c):
        try:
            return Sessions(p, lambda: 0).claim(c, "A", c.thread)
        except Denied:
            return None

    with ThreadPoolExecutor(5) as pool:
        winners = list(filter(None, pool.map(claim, calls)))
    assert len(winners) == 1
    w = winners[0]
    s.end(w)
    with pytest.raises(Denied):
        s.check(w)
    c = s.start(w.page, 2)
    s.claim(c, "A", "B")
    s.now = lambda: 91
    with pytest.raises(Denied):
        s.get(c.page)


def test_blind():
    assert not verify("Alex Winter 1991")
    assert not verify("Mika Snow 2015 Berlin")
    assert not verify("Alex Winter 1991 Bremen Kiel")
    assert verify("Alex Winter 1991 Bremen") == PEOPLE[0]
    r = synthetic(PEOPLE[0])
    assert eligible(r, "p1", r["at"])
    for change in [
        {"seats": 0},
        {"id": "p2"},
        {"policy": "other"},
        {"at": 0},
        {"assisted": None},
        {"at": r["at"] + 1},
    ]:
        assert not eligible(r | change, "p1", r["at"])


class Memory:
    def __init__(self):
        self.data = {}

    def read(self, t):
        return self.data.get(t, {})

    def apply(self, t, e):
        s = self.read(t)
        self.data[t] = s | reduce(s | {"event": e})
        return self.data[t]


@pytest.mark.parametrize("backend", [Graph, lambda _: Memory()])
@pytest.mark.parametrize("order", [("a", "b"), ("b", "a")])
@pytest.mark.parametrize(
    "domain", [("Berlin", "Hamburg", "bags"), ("red", "green", "stock")]
)
def test_orders(tmp_path, backend, order, domain):
    c = Coordinator(backend(tmp_path / "graph"), "a")
    c.ask("a", domain[0])
    c.ask("a", domain[1])
    c.ask("b", domain[2])
    heard = []
    for key, rev in [
        (order[0], 2 if order[0] == "a" else 1),
        ("a", 1),
        (order[1], 2 if order[1] == "a" else 1),
        ("b", 1),
    ]:
        if c.admit(key, rev, "open", 0, 6) and c.admit(key, rev, "ready", 5, 6):
            heard.append(c.read()["goals"][key]["target"])
    assert sorted(heard) == sorted(domain[1:])


def test_resume(tmp_path):
    p = tmp_path / "graph"
    c = Coordinator(Graph(p), "a")
    c.apply("question", "origin")
    c.ask("a", "Hamburg")
    r = Coordinator(Graph(p), "a")
    assert r.read()["goals"]["a"]["target"] == "Hamburg"
    assert not r.reminder(False)
    assert r.reminder(True) == "origin"
    assert not r.reminder(True)
    assert not Coordinator(Graph(p), "b").read()
    db = tmp_path / "store"
    Summaries(db).update("a", 0, question="origin")
    assert Summaries(db).read("a")["question"] == "origin"
    assert not Summaries(db).read("b")["question"]
    with pytest.raises(ValueError):
        Summaries(db).update("a", 0, question="late")


def test_reason():
    r = Request(
        goal="route",
        target="Hamburg",
        revision=2,
        preference="before connection, no alternate airport",
    )
    assert asyncio.run(compare(r)).preference == r.preference
    with pytest.raises(ValueError):
        Request(**r.model_dump(), name="private")


def test_idle():
    class Fake:
        closed = 0

        async def close(self):
            self.closed += 1

    f = Fake()
    t = 0
    idle = Idle(lambda: t)
    for k in ("talk", "playback", "lookup"):
        idle.activity(k, True)
        t += 15
        assert not asyncio.run(idle.tick(f))
        idle.activity(k, False)
    t += 9.9
    assert not asyncio.run(idle.tick(f))
    t = 55
    assert asyncio.run(idle.tick(f)) and f.closed == 1
