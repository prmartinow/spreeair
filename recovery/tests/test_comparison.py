"""Private inventory fixtures only. No requests or booking authority."""

import pytest

from domains.spreeair.assistance import advise, planning, preferences


def flight(n, when, delay=0, destination="MUC"):
    return {
        "flugNr": f"SPR {n}",
        "ziel": destination,
        "stat": "DLY" if delay else "OK",
        "freiePlaetze": 1,
        "verspaetungMin": delay,
        "voraussichtlich": when,
    }


MUC = {"ziel": "MUC"}
FIRST = flight(3, "16.12.2026 10:30", 25)
NEXT = flight(7, "17.12.2026 09:00")
RESULT = {"heute": "2026-12-16", "fluege": [NEXT, FIRST]}


@pytest.mark.parametrize("lang", ["en", "de"])
def test_guided_comparison(lang):
    goals = preferences("today or tomorrow" if lang == "en" else "heute oder morgen")
    brief, terms = advise(MUC, RESULT, goals, lang)
    guided, explanation = advise(MUC, RESULT, goals, lang, guided=True)
    assert brief == guided == [FIRST, NEXT]
    for response in (terms, explanation):
        assert "SPR 3" in response and "25" in response
        assert ("free" if lang == "en" else "kostenlos") in response
    assert "22 h 30 min" in explanation and "22 h 30 min" not in terms
    assert planning(MUC, RESULT, goals, brief) == {
        "matches": "many",
        "rail": True,
        "earlier": False,
        "later": False,
    }


def test_constraints_must_be_explicitly_relaxed():
    goals = preferences("Today only, departure before 10:30")
    options, message = advise(MUC, RESULT, goals, "en")
    assert not options and "No match" in message and "either day" in message
    assert "SPR" not in message and goals == {"day": "today", "before": "10:30"}
    assert planning(MUC, RESULT, goals, options)["later"]
    goals.update(preferences("beide Tage"))
    options, _ = advise(MUC, RESULT, goals, "de")
    assert options == [NEXT]
    assert planning(MUC, RESULT, goals, options)["earlier"]
    goals.update(preferences("today only, departure before 08:00"))
    options, message = advise(MUC, RESULT, goals, "en")
    assert not options and "later departure" in message


def test_onward_and_rail():
    trip = {"ziel": "FRA", "sonderstatus": "ANSCHLUSS"}
    later = flight(9, "17.12.2026 10:30", destination="FRA")
    options, message = advise(
        trip, {**RESULT, "fluege": [later]}, {}, "en", guided=True
    )
    assert options == [later] and "rail first" in message and "callback" in message
    assert "fresh offer" not in message
    out = {"ziel": "ZRH"}
    empty = {**RESULT, "fluege": []}
    assert "domestic routes only" in advise(out, empty, {}, "en")[1]
    assert not planning(out, empty, {}, [])["rail"]


@pytest.mark.parametrize(
    "change",
    [
        {"ziel": "FRA"},
        {"stat": "CNL"},
        {"freiePlaetze": 0},
        {"flugNr": "untrusted"},
        {"voraussichtlich": "18.12.2026 01:00"},
    ],
)
def test_reject_invalid_alternative(change):
    with pytest.raises(ValueError):
        advise(MUC, {**RESULT, "fluege": [FIRST, NEXT | change]}, {}, "en")
