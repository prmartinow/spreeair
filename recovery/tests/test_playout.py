import asyncio
from core.playout import Playout
from app.runtime import Runtime


def test_browser_signal_is_single_use_and_scoped():
    async def run():
        p = Playout()
        old = p.begin()
        p.clear()
        assert not await p.finish(old)
        new = p.begin()
        assert not p.observe(old)
        assert p.observe(new)
        assert not p.observe(new)
        assert await p.finish(new)
        assert not p.observe(new)
        assert not await p.finish(p.begin(), timeout=0.001)

    asyncio.run(run())


def test_unbound_restart_keeps_latest_open_work_only(tmp_path):
    async def run():
        app = Runtime(tmp_path, None)
        page = app.pages.key(app.pages.admit())
        x = app.open(app.pages.get(page), "chat", "en")
        x.search("Berlin")
        x.search("Hamburg")
        x.search("bags")
        x.goals.apply("ready", "bags", revision=1)
        x.goals.apply("sent", "bags", revision=1)
        await x.finish()
        y = Runtime(tmp_path, None).recover(x.call, "en")
        assert [e["value"] for e in y.events] == ["Hamburg"]
        assert y.goals.read()["goals"]["bags"]["status"] == "sent"
        await y.finish()

    asyncio.run(run())
