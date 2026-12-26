import asyncio
from types import SimpleNamespace

import pytest

from adapters.public import SUPERSEDED, PublicLookup


def test_native_tool_requires_current_caller_question():
    async def verify():
        live = True
        lookup = PublicLookup(lambda: live)
        lookup.receive("assistant", "Hamburg")
        assert await lookup.lookup("Hamburg") == SUPERSEDED
        lookup.receive("caller", "Berlin and bags")
        lookup.receive("caller", "Actually Hamburg")
        assert await lookup.lookup("Berlin") == SUPERSEDED
        assert "23 kg" in await lookup.lookup("bags")
        assert "16:40" in await lookup.lookup("Hamburg")
        assert "Already answered" in await lookup.lookup("Hamburg")
        with pytest.raises(PermissionError):
            await lookup.lookup("rebook")
        live = False
        with pytest.raises(PermissionError):
            await lookup.lookup("Hamburg")

    asyncio.run(verify())


@pytest.mark.parametrize("bags_first", [True, False])
def test_native_tool_revokes_before_completion(bags_first):
    async def verify():
        waiting, release = asyncio.Event(), asyncio.Event()

        async def reason(key, topic, rev):
            if topic == "Berlin":
                waiting.set()
                await release.wait()

        lookup = PublicLookup(lambda: True, reason=reason)
        lookup.receive("caller", "Berlin")
        stale = asyncio.create_task(lookup.lookup("Berlin"))
        await waiting.wait()
        assert "in progress" in await lookup.lookup("Berlin")
        lookup.receive("caller", "Hamburg and baggage")
        for topic in ["bags", "Hamburg"] if bags_first else ["Hamburg", "bags"]:
            assert ("23 kg" if topic == "bags" else "16:40") in await lookup.lookup(
                topic
            )
        release.set()
        assert await stale == SUPERSEDED
        assert not lookup.pending
        lookup.receive("caller", "Berlin")
        assert "15:10" in await lookup.lookup("Berlin")

    asyncio.run(verify())


def test_withdrawal_between_result_and_publication():
    async def verify():
        live = True

        def current():
            return live

        def emit(kind, value):
            nonlocal live
            if kind == "result":
                live = False

        async def reason(*args):
            return SimpleNamespace(choice="test", conflicts=[], evidence="test")

        lookup = PublicLookup(current, reason=reason, emit=emit)
        lookup.receive("caller", "Hamburg")
        assert await lookup.lookup("Hamburg") == SUPERSEDED

    asyncio.run(verify())


@pytest.mark.parametrize(
    "lang, correction, answer, bags",
    [
        ("de", "Hamburg statt Berlin, und mein Gepäck?", "Anschluss", "23 Kilo"),
        ("en", "Hamburg, not Berlin. How much luggage?", "connection", "23 kg"),
        ("en", "Actually Hamburg instead of Berlin and baggage", "connection", "23 kg"),
    ],
)
def test_spoken_change_with_independent_question(lang, correction, answer, bags):
    async def verify():
        lookup = PublicLookup(lambda: True, language=lambda: lang)
        lookup.receive("caller", "Berlin")
        lookup.receive("caller", correction)
        assert await lookup.lookup("Berlin") == SUPERSEDED
        assert answer in await lookup.lookup("Hamburg")
        assert bags in await lookup.lookup("bags")

    asyncio.run(verify())
