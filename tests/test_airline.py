from concurrent.futures import ThreadPoolExecutor

import pytest

from spreeair.airline import Airline, RAIL


pytestmark = pytest.mark.usefixtures("rehearsal_clock")


def booking(scenario="standard"):
    airline = Airline(scenario)
    assert airline.verify("4826")
    return airline


def test_verification_required_even_after_reference_correction():
    desk = Airline()
    assert not desk.verify("4286")
    assert desk.options() == []
    assert desk.commit("SP204", "op") == "rejected"
    assert desk.verify("4826")
    assert desk.commit("SP204", "op") == "confirmed"
    assert not desk.verify("4827")
    assert desk.status("op") == "unknown"
    assert desk.commit("SP204", "op") == "rejected"
    assert not desk.snapshot()["receipt"]
    assert desk.snapshot()["writes"] == desk.snapshot()["attempts"] == 0
    assert "original" not in desk.snapshot()


def test_reference_and_inventory_are_isolated_between_rehearsals():
    failed, fresh = booking("seat_lost"), booking()
    assert failed.commit("SP204", "a") == "sold_out"
    assert failed.commit("SP204", "a") == "sold_out"
    assert failed.commit("SP318", "a") == "rejected"
    assert failed.snapshot()["writes"] == 0
    assert [o.id for o in failed.options()] == ["SP318", "RAIL"]
    assert failed.commit("SP318", "b") == "confirmed"
    assert failed.snapshot()["attempts"] == 2
    assert failed.snapshot()["selected"] == "SP318"
    assert fresh.snapshot()["status"] == "cancelled"
    assert fresh.commit("SP204", "a") == "confirmed"


def test_rail_issues_voucher_without_promising_a_train():
    desk = booking("rail_only")
    assert desk.options() == [RAIL]
    assert not RAIL.departure and not RAIL.arrival
    assert desk.commit("SP204", "a") == "rejected"
    assert desk.commit("RAIL", " ") == "rejected"
    assert desk.commit("RAIL", "b") == "confirmed"
    assert desk.snapshot()["receipt"].startswith("RV-")
    assert desk.options() == []
    assert desk.snapshot()["party"] == 2


def test_lost_receipt_can_be_verified_without_resubmitting():
    desk = booking("reply_lost")
    assert desk.commit("SP204", "a") == "unknown"
    assert desk.status("a") == "confirmed"
    assert desk.status("other") == "unknown"
    assert desk.snapshot()["receipt"] == "TK-204"
    assert desk.commit("SP204", "a") == "confirmed"
    assert desk.commit("RAIL", "a") == "rejected"
    assert desk.commit("RAIL", "b") == "rejected"
    assert desk.snapshot()["writes"] == desk.snapshot()["attempts"] == 1


def test_unresolved_request_blocks_substitutes_and_preserves_case():
    desk = booking("pending")
    assert desk.commit("SP204", "a") == "unknown"
    assert desk.status("a") == "unknown"
    assert desk.commit("RAIL", "b") == "rejected"
    assert not desk.options()
    summary = "Check SP 204 issuance before making another change."
    case = desk.handoff(summary)
    assert case and desk.handoff("duplicate") == case
    record = desk.snapshot()
    assert record["summary"] == summary
    assert record["status"] == "pending"
    assert record["attempts"] == 1
    assert not record["receipt"] and not record["selected"]


def test_busy_desk_does_not_invent_a_case():
    desk = booking("desk_busy")
    assert not desk.handoff("Request for help")
    assert not desk.snapshot()["case_id"]
    assert desk.options()


def test_unverified_caller_can_request_help_without_booking_access():
    desk = Airline()
    assert desk.handoff("Unverified details")
    assert desk.snapshot()["summary"] == ""
    assert desk.verify("4826")
    assert "Unverified details" not in desk.snapshot()["summary"]
    assert desk.commit("SP204", "a") == "rejected"


@pytest.mark.parametrize("duplicate", [True, False])
def test_concurrent_commits_have_one_business_effect(duplicate):
    desk = booking()

    def submit(i):
        if duplicate:
            return desk.commit("SP204", "same")
        return desk.commit(("SP204", "SP318", "RAIL")[i % 3], str(i))

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(submit, range(16)))
    assert results.count("confirmed") == (16 if duplicate else 1)
    assert desk.snapshot()["writes"] == desk.snapshot()["attempts"] == 1


@pytest.mark.parametrize("hour, minute", [(18, 30), (19, 30)])
def test_departure_is_exclusive_and_never_submitted(hour, minute, rehearsal_clock):
    rehearsal_clock[0] = rehearsal_clock[0].replace(hour=hour, minute=minute)
    desk = booking()
    assert [o.id for o in desk.options()] == ["SP318", "RAIL"]
    assert desk.commit("SP204", "late") == "rejected"
    assert desk.snapshot()["attempts"] == 0


def test_delay_never_resurrects_a_cancelled_or_departed_flight(rehearsal_clock):
    from dataclasses import replace

    desk = booking()
    flight = desk.options()[0]
    rehearsal_clock[0] = rehearsal_clock[0].replace(hour=19)
    delayed = replace(flight, status="delayed", delay_minutes=60)
    desk._available = [delayed]
    assert desk.options() == [delayed]
    assert desk.commit("SP204", "old-terms", expected=flight) == "rejected"
    for change in ({"status": "cancelled"}, {"status": "departed"},
                   {"actual_departure": rehearsal_clock[0]}):
        desk._available = [replace(delayed, **change)]
        assert not desk.options()
        assert desk.commit("SP204", "departed") == "rejected"
    assert desk.snapshot()["attempts"] == 0
