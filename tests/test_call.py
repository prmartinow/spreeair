"""Rehearse callers against the dialogue and the simulated airline together."""

import pytest

from spreeair.airline import Airline
from spreeair.call import Call, StaleTurn


pytestmark = pytest.mark.usefixtures("rehearsal_clock")


def review(scenario="standard", *, direct=True):
    call = Call(Airline(scenario), direct=direct)
    state = call.turn("four eight two six", version=0)
    assert state["phase"] == "review"
    return call, state


def respond(call, state, phrase):
    return call.turn(phrase, version=state["version"], decision=state["decision"])


def test_same_sports_topic_can_be_a_detour_or_a_constraint():
    call, offer = review()
    aside = respond(call, offer, "How did Bayern Munich play yesterday?")
    assert aside["offer"] == offer["offer"]
    assert "SP 204" in aside["reply"]
    update = respond(call, aside, "I need to get to the Bayern match by six.")
    assert update["deadline"] == "18:00"
    assert update["offer"]["kind"] == "rail"
    assert update["booking"]["attempts"] == 0


def test_earliest_arrival_can_meet_by_but_not_before():
    call, state = review()
    exact = respond(call, state, "I need to arrive by 19:40")
    assert exact["offer"]["id"] == "SP204"
    assert respond(call, exact, "Before 19:40")["offer"]["kind"] == "rail"


def test_conditional_yes_and_correction_do_not_grant_consent():
    call, state = review()
    aside = respond(call, state, "Yes, but will my bag make it?")
    assert "bag" in aside["reply"].lower()
    assert aside["offer"] == state["offer"]
    assert aside["decision"] != state["decision"]
    correction = respond(call, aside, "Actually there are three of us.")
    assert not correction["offer"] and not correction["decision"]
    assert correction["booking"]["attempts"] == 0


def test_changed_reference_takes_priority_over_new_deadline():
    call, state = review()
    changed = respond(call, state, "My code is 4825 and I have to be home by eight.")
    assert changed["booking"]["status"] == "unverified"
    assert not changed["offer"] and not changed["decision"]


@pytest.mark.parametrize("phrase", [
    "yes?", "yes…", "Ja, aber", "confirm", "mm-hmm", "confirm flight?", "confirm flight…", "don't confirm flight",
    "confirm flight but only if it's free", "confirm voucher", "leave my booking alone",
])
def test_unqualified_consent_must_match_offer_kind(phrase):
    call, state = review()
    assert respond(call, state, phrase)["booking"]["attempts"] == 0


def test_untrusted_channel_cannot_authorize_booking():
    call, state = review(direct=False)
    assert not state["decision"]
    assert respond(call, state, "confirm flight")["booking"]["attempts"] == 0


def test_revised_offer_invalidates_both_version_and_approval():
    call, first = review()
    second = respond(call, first, "Later flight")
    assert second["offer"]["id"] == "SP318"
    with pytest.raises(StaleTurn):
        respond(call, first, "confirm flight")
    assert call.data() == second
    for invalid in [first["decision"], ""]:
        second = call.turn("confirm flight", version=second["version"], decision=invalid)
        assert second["booking"]["attempts"] == 0
    done = respond(call, second, "confirm flight")
    assert done["booking"]["selected"] == "SP318"
    with pytest.raises(StaleTurn):
        respond(call, second, "confirm flight")
    assert respond(call, done, "confirm flight")["booking"]["writes"] == 1


@pytest.mark.parametrize("scenario", ["standard", "reply_lost"])
def test_verify_the_receipt_even_if_the_reply_was_lost(scenario):
    call, state = review(scenario)
    done = respond(call, state, "confirm flight")
    assert done["phase"] == "complete"
    assert done["booking"]["selected"] == "SP204"
    assert done["booking"]["attempts"] == done["booking"]["writes"] == 1
    assert "TK-204" in done["reply"]


def test_rail_only_gives_redemption_instructions():
    call, state = review("rail_only")
    done = respond(call, state, "confirm voucher")
    assert done["booking"]["selected"] == "RAIL"
    assert "RV-4826" in done["reply"] and "ticket desk" in done["reply"]


def test_seat_conflict_requires_new_approval():
    call, first = review("seat_lost")
    next_offer = respond(call, first, "confirm flight")
    assert next_offer["booking"]["writes"] == 0
    assert next_offer["offer"]["id"] == "SP318"
    assert next_offer["decision"] != first["decision"]
    done = respond(call, next_offer, "confirm flight")
    assert done["booking"]["writes"] == 1


def test_pending_booking_blocks_substitute_and_informs_case():
    call, state = review("pending")
    state = respond(call, state, "confirm flight")
    for phrase in ("check status", "train voucher", "confirm voucher"):
        state = respond(call, state, phrase)
        assert state["phase"] == "waiting"
        assert state["booking"]["attempts"] == 1
    case = respond(call, state, "talk to a person")["booking"]
    assert case["case_id"] and "SP 204" in case["summary"]
    assert "unknown" in case["summary"]


@pytest.mark.parametrize("phrase", ["Your staff are on strike", "No, I don’t want a person"])
def test_mentioning_staff_does_not_request_a_case(phrase):
    call, state = review()
    assert not respond(call, state, phrase)["booking"]["case_id"]


def test_failed_handoff_returns_to_open_choice():
    call, state = review("desk_busy")
    failed = respond(call, state, "Talk to a person")
    assert not failed["booking"]["case_id"]
    assert failed["phase"] == "review" and failed["offer"] == state["offer"]
    assert respond(call, failed, "train voucher")["offer"]["kind"] == "rail"


@pytest.mark.parametrize("opening,answer,question", [
    ("4826", "Yes, please.", "Shall I rebook both of you on SP 204 to Munich on December 16 at 18:30?"),
    ("4826", "Yes!", "Shall I rebook both of you on SP 204 to Munich on December 16 at 18:30?"),
    ("Hallo, Buchungsnummer 4826", "Ja", "Soll ich Sie beide auf SP 204 nach München am 16. Dezember um 18:30 Uhr umbuchen?"),
    ("Deutsch, Buchungscode 4826", "Ja, bitte.", "Soll ich Sie beide auf SP 204 nach München am 16. Dezember um 18:30 Uhr umbuchen?"),
])
def test_one_complete_question_and_one_answer(opening, answer, question):
    call = Call(Airline())
    offer = call.turn(opening)
    assert offer["reply"].endswith(question) and offer["reply"].count("?") == 1
    assert offer["decision"] and offer["booking"]["attempts"] == 0
    done = respond(call, offer, answer)
    assert done["phase"] == "complete" and "TK-204" in done["reply"]
    assert done["booking"]["attempts"] == done["booking"]["writes"] == 1


@pytest.mark.parametrize("detour", ["What about a hotel?", "English please", "Deutsch", "Nein", "No"])
def test_yes_after_a_different_question_cannot_use_an_old_decision(detour):
    call, offer = review()
    aside = respond(call, offer, detour)
    assert not aside["decision"]
    reply = call.turn("Yes", version=aside["version"], decision=offer["decision"])
    assert reply["booking"]["attempts"] == 0


def test_new_terms_for_same_flight_require_a_new_yes():
    from dataclasses import replace

    call, first = review()
    call.airline._available[0] = replace(call.offer, departure="18:45")
    updated = respond(call, first, "Yes")
    assert updated["booking"]["attempts"] == 0
    assert "18:45" in updated["reply"] and updated["decision"] != first["decision"]
    done = respond(call, updated, "Yes, please")
    assert done["booking"]["attempts"] == 1


def test_one_short_answer_is_never_replayed_after_a_pending_submission():
    call, offer = review("pending")
    waiting = respond(call, offer, "Ja, bitte")
    assert waiting["phase"] == "waiting"
    assert respond(call, waiting, "Yes")["booking"]["attempts"] == 1


def test_delay_and_next_day_are_spoken_and_displayed(rehearsal_clock):
    from dataclasses import replace
    from datetime import date

    desk = Airline(clock=lambda: rehearsal_clock[0])
    flight = desk._available[0]
    rehearsal_clock[0] = rehearsal_clock[0].replace(hour=19, minute=30)
    desk._available = [replace(flight, delay_minutes=70, status="delayed")]
    delayed = Call(desk).turn("4826")
    assert delayed["offer"]["departure"] == "19:40"
    assert "19:40" in delayed["reply"] and "20:50" in delayed["reply"]
    rehearsal_clock[0] = rehearsal_clock[0].replace(hour=23, minute=59)
    for german in (False, True):
        desk._available = [replace(flight, service_date=date(2026, 12, 17), departure="00:05")]
        state = Call(desk).turn("Hallo, Buchungscode 4826" if german else "4826")
        assert state["offer"]["date"] == "2026-12-17"
        assert ("17. Dezember" if german else "December 17") in state["reply"]
        assert state["expires_in"] == 360


@pytest.mark.parametrize("reply", ["Yes", "Repeat", "Baggage?"])
def test_expired_review_cannot_be_approved_or_replayed(rehearsal_clock, reply, monkeypatch):
    call, state = review()
    rehearsal_clock[0] = rehearsal_clock[0].replace(hour=18, minute=30)
    monkeypatch.setattr(call.airline, "commit", lambda *a, **k: pytest.fail("expired submission"))
    stale = respond(call, state, reply)
    assert not stale["decision"] and not stale["offer"]
    assert "SP 204" not in stale["reply"] and "alternatives" in stale["reply"]
    assert stale["booking"]["attempts"] == 0
    assert respond(call, stale, "Yes")["offer"]["id"] == "SP318"
