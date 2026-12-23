import asyncio

from aiohttp.test_utils import TestClient, TestServer

from adapters import journal
from adapters.voice import Studio, Voice
from app.server import build


def test_slow_voice_join_does_not_suspend_other_callers(tmp_path, monkeypatch):
    async def run():
        blocked = asyncio.Event()
        allowed = asyncio.Event()

        async def hold(_):
            blocked.set()
            await allowed.wait()

        async def noop(_):
            return

        monkeypatch.setattr(Studio, "start", noop)
        monkeypatch.setattr(Studio, "stop", noop)
        monkeypatch.setattr(Voice, "start", hold)
        monkeypatch.setattr(Voice, "close", noop)
        async with TestClient(TestServer(build(tmp_path, "test-only"))) as client:

            async def post(op, key=None, generation=0, **data):
                headers = {"Host": "localhost:8797"}
                if key:
                    headers["X-Page"] = key
                reply = await client.post(
                    "/api/" + op,
                    headers=headers,
                    json=dict(generation=generation, **data),
                )
                assert reply.status == 200
                return await reply.json()

            pages = [
                (await post("entry", password="test-only"))["page"] for _ in range(5)
            ]

            async def begin(k, mode):
                return await post("start", k, mode=mode, lang="en", consent=True)

            async def other(page):
                await begin(page, "chat")
                await post(
                    "message",
                    page,
                    1,
                    text="Alex Winter 1991 Bremen",
                    seen=0,
                    lang="en",
                )
                await asyncio.sleep(0.01)
                return (await post("events", page, 1))["events"]

            slow = asyncio.create_task(begin(pages[0], "voice"))
            try:
                await asyncio.wait_for(blocked.wait(), 2)
                replies = await asyncio.wait_for(
                    asyncio.gather(*(other(k) for k in pages[1:])), 2
                )
                assert (
                    sum(
                        any(e["kind"] == "verified" for e in events)
                        for events in replies
                    )
                    == 1
                )
                assert not slow.done()
            finally:
                allowed.set()
                await slow

    journal.setup(tmp_path)
    try:
        asyncio.run(run())
    finally:
        journal.DBOS.destroy()
