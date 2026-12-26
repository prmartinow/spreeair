import asyncio

import pytest

from adapters.desk import SUPERSEDED, VoiceDesk, itinerary
from domains.spreeair.competition import Unavailable


def desk():
    return VoiceDesk(lambda: True, language=lambda: "en")


@pytest.mark.parametrize(
    "city,original,offer", [("Bremen", "SP101", "SPR502"), ("Kiel", "SP102", "SPR602")]
)
def test_spoken_verification(city, original, offer):
    async def check():
        d = desk()
        d.receive("assistant", "Alex Winter 1991 Bremen")
        assert "full name" in await d.options()
        d.receive("caller", "I'm Alex Winter")
        assert "birth year" in await d.options()
        d.receive("caller", "1991")
        assert "home city" in await d.options()
        d.receive("caller", city + ". Alternatives and baggage please")
        result, bags = await asyncio.gather(d.options(), d.lookup("bags"))
        assert (
            original in result
            and offer in result
            and "11:25" in result
            and "23 kg" in bags
        )
        assert "Hotel bookings are closed" in result
        assert ("15:50" in result) == (city == "Bremen")
        assert "1991" not in result and city not in result
        d.receive("caller", "Sam Lee 1995 Potsdam")
        assert "SP" not in await d.options()

    asyncio.run(check())


@pytest.mark.parametrize(
    "text",
    [
        "Alex Winter 1991",
        "Alex Winter 1991 Kiel Bremen",
        "Alex Winter 1991 Bremen SP 102",
        "Sam Lee 1996 Potsdam",
        "Mika Snow 2015 Berlin",
        "Alex Winter 1991 not Bremen",
        "Alex Winter 1991 Bremen and Sam Lee",
    ],
)
def test_deny(text):
    d = desk()
    d.receive("caller", text)
    assert "SP" not in asyncio.run(d.options())


def test_superseded(monkeypatch):
    async def check():
        d = desk()
        d.receive("caller", "Sam Lee Potsdam")
        d.receive("caller", "1995 SP 303")
        assert "SP303" in await d.options()

        async def change(*args):
            assert await d.options() == SUPERSEDED
            d.receive("caller", "Actually, that's another question")
            return []

        monkeypatch.setattr(itinerary, "alternatives", change)
        assert await d.options() == SUPERSEDED

        async def unavailable(*args):
            raise Unavailable()

        monkeypatch.setattr(itinerary, "alternatives", unavailable)
        assert "couldn’t verify" in await d.options()
        d.current = lambda: False
        with pytest.raises(PermissionError):
            await d.options()

    asyncio.run(check())


@pytest.mark.parametrize(
    "year", ["nineteen ninety-one", "neunzehnhunderteinundneunzig", "1 9 9 1", "19 91"]
)
def test_year_as_spoken(year):
    d = desk()
    d.receive("caller", f"Alex Winter {year} Kiel, nach Berlin")
    assert "SP102" in asyncio.run(d.options())
