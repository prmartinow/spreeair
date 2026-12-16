"""The live partner adapter is tested entirely against a synthetic HTTP transport."""

import asyncio
from datetime import date, datetime
from unittest.mock import patch
import json
from unittest import IsolatedAsyncioTestCase

import httpx

from spreeair.partner import BookingCoordinator, Partner


class MockAirline:
    def reset_airline(self):
        self.person = {
            "id": "P-1", "vorname": "Klara", "nachname": "Müller", "geburtsjahr": 1971,
            "wohnort": "Leipzig", "ziel": "MUC", "ursprungsflug": "SPR 21",
            "aktuellerFlug": None, "status": "GESTRANDET", "vielflieger": "SILBER",
            "sonderstatus": "Rollstuhl", "anschlussInfo": "Anschluss in München",
        }
        self.people = {"P-1": self.person}
        self.flight = {
            "id": "F-23", "flugNr": "SPR 23", "ziel": "MUC", "zielName": "München",
            "datum": "2026-12-16", "abflug": "19:30", "stat": "OK", "freiePlaetze": 2,
        }
        self.flights = [self.flight]
        self.rules = {"version": "v1", "regeln": ["Gleiches Ziel"]}
        self.headers = {}
        self.searches = []
        self.posts = []
        self.timeout = False
        self.post_code = 200
        self.update_passenger = True
        self.responses = {
            "umbuchung": {"vorgangId": "V-1", "status": "OK", "neuerFlug": "SPR 23"},
            "hotel": {"gutscheinId": "H-1", "hotel": "Test Hotel"},
            "bahn-gutschein": {"gutscheinId": "B-2", "ziel": "MUC"},
            "rueckruf": {"rueckrufId": "R-2"},
        }

    def airline(self, request):
        assert request.headers["X-SpreeAir-Key"] == "test-placeholder"
        path = request.url.path.removeprefix("/api/v1/")
        if request.method == "POST":
            self.posts.append((path, json.loads(request.content)))
            if path == "umbuchung" and self.update_passenger:
                self.person.update(status="UMGEBUCHT", aktuellerFlug="SPR 23")
            if self.timeout:
                raise httpx.ReadTimeout("Lost response")
            data = {"passagierId": "P-1", **self.responses[path]}
            return httpx.Response(self.post_code, json=data)
        if path == "passagiere":
            self.searches.append(request.url.params["nachname"])
            data = {"treffer": [
                p for p in self.people.values()
                if p["nachname"] == request.url.params["nachname"]
                and p["vorname"] == request.url.params["vorname"]
            ]}
        elif path.startswith("passagiere/"):
            data = self.people[path.split("/")[1]]
        elif path == "fluege":
            assert request.url.params["ziel"] == self.person["ziel"]
            data = {"fluege": self.flights}
        elif path == "fluege/F-23":
            data = {**self.flight, "verspaetungMin": 15 if self.flight["stat"] == "DLY" else 0}
        elif path == "regeln":
            data = self.rules
        elif path == "lage":
            data = {"meldungen": [{"zeit": "2026-12-16 16:30:40", "text": "Testmeldung"}]}
        else:
            raise AssertionError(path)
        return httpx.Response(200, json=data, headers=self.headers)


class TestPartner(IsolatedAsyncioTestCase, MockAirline):
    async def asyncSetUp(self):
        self.reset_airline()
        self.api = self.make_api(allow_writes=True)

    def make_api(self, *, handler=None, **kwargs):
        api = Partner(
            "test-placeholder", transport=httpx.MockTransport(handler or self.airline),
            today=kwargs.pop("today", date(2026, 12, 16)), **kwargs,
        )
        self.addAsyncCleanup(api.aclose)
        return api

    async def verify(self, api=None):
        api = api or self.api
        assert (await api.suche("Mueller", "Klara"))["status"] == "geburtsjahr_noetig"
        result = await api.verifiziere(1971)
        assert result["status"] == "ok"
        return result["passagier"]

    async def offer(self, action="umbuchung", **args):
        if action == "umbuchung":
            args.setdefault("flug_id", "F-23")
        result = await self.api.vorbereiten(action, **args)
        assert result["status"] == "bestaetigung_noetig", result
        assert result["frage"].endswith("?")
        return result["vorschlag_id"]

    async def test_no_personal_data_before_unambiguous_identity(self):
        self.people["P-2"] = {**self.person, "id": "P-2", "wohnort": "Bremen"}
        assert (await self.api.suche("Müller"))["status"] == "name_noetig"
        assert (await self.api.suche("Meier", "Klara"))["status"] == "name_pruefen"
        result = await self.api.suche("Müller", "Klara")
        assert "Leipzig" not in str(result) and "P-1" not in str(result)
        assert (await self.api.verifiziere(1900))["status"] == "fehler"
        result = await self.api.verifiziere(1971)
        assert result["status"] == "wohnort_noetig" and "Bremen" not in str(result)
        assert (await self.api.fluege())["status"] == "fehler"
        assert (await self.api.vorbereiten("hotel"))["status"] == "fehler"
        verified = await self.api.verifiziere(1971, "Leipzig")
        assert verified["passagier"]["ziel"] == "MUC"
        assert "geburtsjahr" not in str(verified) and "wohnort" not in str(verified)

    async def test_rules_situation_and_flight_details(self):
        assert (await self.api.regeln())["version"] == "v1"
        assert (await self.api.lage())["meldungen"][0]["text"] == "Testmeldung"
        trip = await self.verify()
        assert trip["anschlussInfo"] and trip["sonderstatus"]
        self.flight["stat"] = "DLY"
        for changes in ({"ziel": "LIS"}, {"stat": "CNL"}, {"freiePlaetze": 0}, {"datum": "2026-12-18"}):
            self.flights.append({**self.flight, **changes})
        assert len((await self.api.fluege())["fluege"]) == 1
        assert (await self.api.flug("F-23"))["flug"]["verspaetungMin"] == 15
        assert "15" in (await self.api.vorbereiten("umbuchung", "F-23"))["frage"]

    async def test_read_only_default(self):
        api = self.make_api()
        await self.verify(api)
        assert (await api.vorbereiten("umbuchung", "F-23"))["status"] == "nur_lesen"
        assert (await api.bestaetigen("made-up", True))["status"] == "fehler"
        assert not self.posts

    async def test_declined_superseded_or_unverified_cannot_submit(self):
        await self.verify()
        first = await self.offer()
        second = await self.offer()
        assert (await self.api.bestaetigen(first, True))["status"] == "fehler"
        assert (await self.api.bestaetigen(second, False))["status"] == "abgebrochen"
        assert (await self.api.bestaetigen(second, True))["status"] == "fehler"
        third = await self.offer()
        assert (await self.api.bestaetigen(third, "true"))["status"] == "abgebrochen"
        fourth = await self.offer()
        await self.api.suche("Meier", "Klara")
        assert (await self.api.bestaetigen(fourth, True))["status"] == "fehler"
        assert not self.posts

    async def test_concurrent_confirmation_and_repeated_travel(self):
        await self.verify()
        token = await self.offer()
        results = await asyncio.gather(*(self.api.bestaetigen(token, True) for _ in range(2)))
        assert sorted(r["status"] for r in results) == ["erfolg", "fehler"]
        assert next(r["beleg"] for r in results if "beleg" in r)["vorgangId"] == "V-1"
        assert self.posts == [("umbuchung", {"passagierId": "P-1", "flugId": "F-23"})]
        assert (await self.api.vorbereiten("bahn-gutschein"))["status"] == "fehler"

    async def test_changed_offer_or_rules_requires_new_confirmation(self):
        await self.verify()
        for key, value in (("stat", "CNL"), ("freiePlaetze", 0), ("abflug", "22:15"),
                           ("datum", "2026-12-18"), ("ziel", "HAM")):
            token = await self.offer()
            old, self.flight[key] = self.flight[key], value
            assert (await self.api.bestaetigen(token, True))["status"] == "fehler"
            self.flight[key] = old
        token = await self.offer()
        self.rules["version"] = "v2"
        assert (await self.api.bestaetigen(token, True))["status"] == "fehler"
        assert not self.posts

    async def test_hotel_needs_no_current_seat_and_only_one_voucher(self):
        await self.verify()
        assert (await self.api.vorbereiten("hotel"))["status"] == "fehler"
        self.flight["datum"] = "2026-12-17"
        token = await self.offer("hotel")
        self.flight["datum"] = "2026-12-16"
        assert (await self.api.bestaetigen(token, True))["status"] == "fehler"
        self.flight["stat"] = "CNL"
        result = await self.api.bestaetigen(await self.offer("hotel"), True)
        assert result["beleg"]["hotel"] == "Test Hotel"
        await self.verify()
        assert (await self.api.vorbereiten("hotel"))["status"] == "fehler"
        assert self.posts == [("hotel", {"passagierId": "P-1"})]

    async def test_domestic_rail_only(self):
        self.person["ziel"] = "ZRH"
        await self.verify()
        assert (await self.api.vorbereiten("bahn-gutschein"))["status"] == "fehler"
        self.person["ziel"] = "MUC"
        await self.verify()
        result = await self.api.bestaetigen(await self.offer("bahn-gutschein"), True)
        assert result["beleg"]["gutscheinId"] == "B-2"
        assert self.posts == [("bahn-gutschein", {"passagierId": "P-1"})]

    async def test_timeout_with_changed_record_still_needs_desk_review(self):
        await self.verify()
        self.timeout = True
        result = await self.api.bestaetigen(await self.offer(), True)
        assert result["status"] == "unklar" and "beleg" not in result
        assert (await self.api.passagier())["passagier"]["aktuellerFlug"] == "SPR 23"
        assert (await self.api.vorbereiten("umbuchung", "F-23"))["status"] == "fehler"
        assert len(self.posts) == 1

    async def test_legacy_ok_without_readback_holds_until_handoff(self):
        await self.verify()
        self.update_passenger = False
        result = await self.api.bestaetigen(await self.offer(), True)
        assert result["status"] == "unklar"
        await self.verify()
        assert (await self.api.vorbereiten("bahn-gutschein"))["status"] == "fehler"
        assert (await self.api.vorbereiten("rueckruf", grund="Test", zusammenfassung="Kurz"))["status"] == "fehler"
        args = {"grund": "Klärung", "zusammenfassung": "Umbuchung auf SPR 23 nicht bestätigt."}
        result = await self.api.bestaetigen(await self.offer("rueckruf", **args), True)
        assert result["beleg"] == {"rueckrufId": "R-2"}
        assert self.posts[-1] == ("rueckruf", {
            "passagierId": "P-1", "grund": args["grund"],
            "zusammenfassung": args["zusammenfassung"] + " Buchungsstand vor erneutem Versuch prüfen.",
        })
        assert (await self.api.vorbereiten("rueckruf", **args))["status"] == "fehler"

    async def test_unknown_rules_block_travel_but_not_callback(self):
        await self.verify()
        self.rules["version"] = "v2"
        result = await self.api.vorbereiten("umbuchung", "F-23")
        assert result["status"] == "fehler" and "Rückruf" in result["hinweis"]
        args = {"grund": "Regeln geändert", "zusammenfassung": "Umbuchung nach München gewünscht."}
        token = await self.offer("rueckruf", **args)
        self.rules["version"] = "v9"
        result = await self.api.bestaetigen(token, True)
        assert result["status"] == "erfolg"
        assert self.posts == [("rueckruf", {"passagierId": "P-1", **args})]

    async def test_rail_receipt_blocks_flight_offers_even_before_the_record_catches_up(self):
        await self.verify()
        receipt = await self.api.bestaetigen(await self.offer("bahn-gutschein"), True)
        assert receipt["status"] == "erfolg" and self.person["status"] == "GESTRANDET"
        for api in (self.api, self.make_api(allow_writes=True, coordinator=self.api._bookings)):
            await self.verify(api)
            assert not (await api.fluege())["fluege"]
            assert not (await api.flug("F-23"))["verfuegbar"]
            assert (await api.vorbereiten("umbuchung", "F-23"))["status"] == "fehler"
        assert len(self.posts) == 1

    async def test_existing_rail_passenger_gets_review_instead_of_another_offer(self):
        self.person["status"] = "BAHN"
        await self.verify()
        assert "Bahn-Gutschein" in (await self.api.passagier())["hinweis"]
        assert (await self.api.fluege())["fluege"] == []
        assert not (await self.api.flug("F-23"))["verfuegbar"]
        assert "Rückruf" in (await self.api.vorbereiten("umbuchung", "F-23"))["hinweis"]
        assert await self.offer("rueckruf", grund="Prüfung", zusammenfassung="Gast wünscht Prüfung der Bahnreise.")
        assert not self.posts

    async def test_unconfirmed_voucher_blocks_duplicate_even_after_search(self):
        await self.verify()
        self.responses["bahn-gutschein"] = {"status": "OK"}
        token = await self.offer("bahn-gutschein")
        assert (await self.api.bestaetigen(token, True))["status"] == "unklar"
        await self.verify()
        assert (await self.api.vorbereiten("bahn-gutschein"))["status"] == "fehler"
        assert len(self.posts) == 1

    async def test_created_voucher_and_callback_require_real_receipts(self):
        await self.verify()
        self.post_code = 201
        token = await self.offer("bahn-gutschein")
        assert (await self.api.bestaetigen(token, True))["beleg"] == {"gutscheinId": "B-2"}
        token = await self.offer("rueckruf", grund="Frage", zusammenfassung="Ersatzverbindung telefonisch klären.")
        assert (await self.api.bestaetigen(token, True))["beleg"] == {"rueckrufId": "R-2"}
        assert len(self.posts) == 2

    async def test_created_without_voucher_receipt_is_unresolved(self):
        await self.verify()
        self.post_code = 201
        self.responses["bahn-gutschein"] = {"status": "OK"}
        result = await self.api.bestaetigen(await self.offer("bahn-gutschein"), True)
        assert result["status"] == "unklar" and "beleg" not in result

    async def test_access_error_does_not_remove_flight_for_other_calls(self):
        self.update_passenger = False
        for code in (401, 403):
            self.post_code = code
            (first, a), (second, _) = await self.parallel_offers(action="umbuchung")
            result = await first.bestaetigen(a, True)
            assert result["status"] == "fehler" and result["http_status"] == code
            assert (await first.bestaetigen(a, True))["status"] == "fehler"
            assert (await second.flug("F-23"))["verfuegbar"]
        assert len(self.posts) == 2

    async def test_conflict_requires_another_offer(self):
        await self.verify()
        self.post_code = 409
        self.update_passenger = False
        token = await self.offer()
        result = await self.api.bestaetigen(token, True)
        assert result["status"] == "fehler" and result["http_status"] == 409
        assert (await self.api.bestaetigen(token, True))["status"] == "fehler"
        assert (await self.api.vorbereiten("umbuchung", "F-23"))["status"] == "fehler"
        assert not (await self.api.fluege())["fluege"]
        assert not (await self.api.flug("F-23"))["verfuegbar"]
        assert await self.offer("bahn-gutschein")
        assert len(self.posts) == 1

    async def test_last_seat_booked_today_precludes_hotel_even_when_full(self):
        await self.verify()
        token = await self.offer()
        self.flight["freiePlaetze"] = 1
        assert (await self.api.bestaetigen(token, True))["status"] == "erfolg"
        self.flight["freiePlaetze"] = 0
        assert (await self.api.vorbereiten("hotel"))["status"] == "fehler"
        assert len(self.posts) == 1

    async def test_hotel_and_tomorrow_flight_have_separate_consent(self):
        await self.verify()
        self.flight["datum"] = "2026-12-17"
        assert (await self.api.bestaetigen(await self.offer(), True))["status"] == "erfolg"
        hotel = await self.offer("hotel")
        assert len(self.posts) == 1
        assert (await self.api.bestaetigen(hotel, True))["status"] == "erfolg"

    async def test_mismatched_receipt_is_not_success(self):
        await self.verify()
        self.responses["bahn-gutschein"]["passagierId"] = "P-2"
        result = await self.api.bestaetigen(await self.offer("bahn-gutschein"), True)
        assert result["status"] == "unklar" and "beleg" not in result
        assert (await self.api.passagier())["offen"] == ["bahn-gutschein"]

    async def test_unknown_timeout_remains_blocked(self):
        await self.verify()
        self.update_passenger = False
        self.timeout = True
        token = await self.offer()
        assert (await self.api.bestaetigen(token, True))["status"] == "unklar"
        assert (await self.api.vorbereiten("umbuchung", "F-23"))["status"] == "fehler"
        assert (await self.api.passagier())["offen"] == ["umbuchung"]
        assert len(self.posts) == 1

    async def test_exact_lookup_and_transliteration_still_require_verification(self):
        await self.api.suche("Mu\u0308ller", "Klara")
        assert self.searches == ["Müller", "Mueller"]
        self.searches.clear()
        await self.api.suche("Mueller", "Klara")
        assert self.searches == ["Mueller", "Müller"]
        assert (await self.api.verifiziere(1980))["status"] == "fehler"
        assert (await self.api.passagier())["status"] == "fehler"
        self.person["nachname"] = "Weiss"
        self.searches.clear()
        assert (await self.api.suche("Weiß", "Klara"))["status"] == "geburtsjahr_noetig"
        assert self.searches == ["Weiß", "Weiss"]
        assert (await self.api.verifiziere(1971))["status"] == "ok"

    async def test_response_clock_prevents_past_flight_even_after_consent(self):
        await self.verify()
        self.headers["Date"] = "Wed, 16 Dec 2026 18:29:59 GMT"  # 19:29:59 at BER
        token = await self.offer()
        self.headers["Date"] = "Wed, 16 Dec 2026 18:30:00 GMT"
        assert (await self.api.bestaetigen(token, True))["status"] == "fehler"
        assert not (await self.api.fluege())["fluege"]
        assert not (await self.api.flug("F-23"))["verfuegbar"]
        assert await self.offer("hotel")
        assert not self.posts

    async def test_delay_detail_extends_departure_cutoff_and_blocks_hotel(self):
        await self.verify()
        self.flight["stat"] = "DLY"
        self.headers["Date"] = "Wed, 16 Dec 2026 18:40:00 GMT"
        assert (await self.api.fluege())["fluege"][0]["verspaetungMin"] == 15
        assert (await self.api.vorbereiten("hotel"))["status"] == "fehler"
        assert await self.offer()
        self.headers["Date"] = "Wed, 16 Dec 2026 18:46:00 GMT"
        assert not (await self.api.fluege())["fluege"]
        assert await self.offer("hotel")

    async def test_no_invented_clock_from_bulletin_or_ambiguous_dates(self):
        await self.verify()
        self.flight["abflug"] = "16:00"
        await self.api.lage()
        for stamp in ("", "not a date", "Wed, 16 Dec 2026 22:00:00", "Thu, 17 Dec 2026 18:30:00 GMT"):
            self.headers["Date"] = stamp
            assert len((await self.api.fluege())["fluege"]) == 1

    async def test_hotel_needs_new_consent_when_berlin_day_changes(self):
        class BerlinClock(datetime):
            @classmethod
            def now(cls, tz):
                return cls(2026, 12, 16, 23, 59, 58, tzinfo=tz)

        self.enterContext(patch("spreeair.partner.datetime", BerlinClock))
        api = self.make_api(today=None, allow_writes=True)
        await self.verify(api)
        self.flights.clear()
        self.headers["Date"] = "Wed, 16 Dec 2026 22:59:59 GMT"
        proposal = await api.vorbereiten("hotel")
        assert "16.12.2026" in proposal["frage"]
        self.headers["Date"] = "Wed, 16 Dec 2026 23:00:00 GMT"
        assert (await api.bestaetigen(proposal["vorschlag_id"], True))["status"] == "fehler"
        assert "17.12.2026" in (await api.vorbereiten("hotel"))["frage"]
        assert not self.posts

    async def test_truthy_non_boolean_cannot_enable_writes(self):
        api = self.make_api(allow_writes="false")
        await self.verify(api)
        assert (await api.vorbereiten("bahn-gutschein"))["status"] == "nur_lesen"
        assert not self.posts

    async def test_revocation_during_final_flight_check_consumes_consent_without_post(self):
        consent = asyncio.Event()
        checking = asyncio.Event()
        release = asyncio.Event()

        async def slow_flight(request):
            if consent.is_set() and request.url.path.endswith("/fluege/F-23"):
                checking.set()
                await release.wait()
            return self.airline(request)

        self.api = self.make_api(handler=slow_flight, allow_writes=True)
        await self.verify()
        token = await self.offer()
        consent.set()
        task = asyncio.create_task(self.api.bestaetigen(token, True, still_confirmed=consent.is_set))
        await asyncio.wait_for(checking.wait(), timeout=1)
        consent.clear()
        release.set()
        result = await task
        assert result["status"] == "fehler" and "erneut Zustimmung" in result["hinweis"]
        assert (await self.api.bestaetigen(token, True))["status"] == "fehler"
        assert not self.posts
        new_token = await self.offer()
        consent.set()
        result = await self.api.bestaetigen(new_token, True, still_confirmed=consent.is_set)
        assert result["status"] == "erfolg" and len(self.posts) == 1

    async def test_broken_consent_callback_and_non_boolean_fail_closed(self):
        def broken():
            raise RuntimeError("private error")

        await self.verify()
        for callback in (broken, lambda: "yes"):
            token = await self.offer("bahn-gutschein")
            result = await self.api.bestaetigen(token, True, still_confirmed=callback)
            assert result["status"] == "fehler" and "erneut Zustimmung" in result["hinweis"]
            assert "private error" not in str(result)
        assert not self.posts

    async def test_cancellation_after_dispatch_keeps_hold_and_prevents_replay(self):
        sent = asyncio.Event()

        async def slow_response(request):
            response = self.airline(request)
            if request.method == "POST":
                sent.set()
                await asyncio.Event().wait()
            return response

        self.api = self.make_api(handler=slow_response, allow_writes=True)
        await self.verify()
        token = await self.offer("bahn-gutschein")
        task = asyncio.create_task(self.api.bestaetigen(token, True, still_confirmed=lambda: True))
        await asyncio.wait_for(sent.wait(), timeout=1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        assert (await self.api.passagier())["offen"] == ["bahn-gutschein"]
        assert (await self.api.bestaetigen(token, True))["status"] == "fehler"
        assert (await self.api.vorbereiten("bahn-gutschein"))["status"] == "fehler"
        assert len(self.posts) == 1

    async def parallel_offers(self, *, second_year=1971, action="bahn-gutschein", handler=None):
        coordinator = BookingCoordinator()
        if second_year != 1971:
            self.people["P-2"] = {**self.person, "id": "P-2", "geburtsjahr": second_year}
        calls = []
        for year in (1971, second_year):
            api = self.make_api(handler=handler, allow_writes=True, coordinator=coordinator)
            await api.suche("Müller", "Klara")
            assert (await api.verifiziere(year))["status"] == "ok"
            result = await api.vorbereiten(action, flug_id="F-23" if action == "umbuchung" else "")
            assert result["status"] == "bestaetigung_noetig"
            calls.append((api, result["vorschlag_id"]))
        return calls

    async def test_same_passenger_submits_once_across_calls(self):
        for timeout in (False, True):
            with self.subTest(timeout=timeout):
                self.posts.clear()
                self.timeout = timeout
                calls = await self.parallel_offers()
                results = await asyncio.gather(*(api.bestaetigen(token, True) for api, token in calls))
                expected = "unklar" if timeout else "erfolg"
                assert sorted(r["status"] for r in results) == sorted(["fehler", expected])
                assert len(self.posts) == 1
                for api, token in calls:
                    assert (await api.vorbereiten("bahn-gutschein"))["status"] == "fehler"
                    if timeout:
                        assert (await api.passagier())["status"] == "unklar"

    async def test_namesakes_can_receive_separate_vouchers_in_parallel(self):
        both = asyncio.Event()
        arrived = set()

        async def handler(request):
            if request.method != "POST":
                return self.airline(request)
            pid = json.loads(request.content)["passagierId"]
            arrived.add(pid)
            if len(arrived) == 2:
                both.set()
            await asyncio.wait_for(both.wait(), 1)
            return httpx.Response(200, json={"passagierId": pid, "gutscheinId": "B-" + pid})

        calls = await self.parallel_offers(second_year=1988, handler=handler)
        results = await asyncio.gather(*(api.bestaetigen(token, True) for api, token in calls))
        assert [r["beleg"]["gutscheinId"] for r in results] == ["B-P-1", "B-P-2"]

    async def test_same_flight_checks_remaining_seat_after_competing_submission(self):
        self.flight["freiePlaetze"] = 1
        started = asyncio.Event()
        release = asyncio.Event()

        async def handler(request):
            if request.method == "POST":
                started.set()
                await asyncio.wait_for(release.wait(), 1)
                self.flight["freiePlaetze"] -= 1
            return self.airline(request)

        (first, a), (second, b) = await self.parallel_offers(
            second_year=1988, action="umbuchung", handler=handler,
        )
        booking = asyncio.create_task(first.bestaetigen(a, True))
        await asyncio.wait_for(started.wait(), 1)
        competing = asyncio.create_task(second.bestaetigen(b, True))
        await asyncio.sleep(0)
        release.set()
        assert (await booking)["status"] == "erfolg"
        result = await competing
        assert result["status"] == "fehler" and "verfügbar" in result["hinweis"]
        assert len(self.posts) == 1 and self.flight["freiePlaetze"] == 0
        assert (await second.bestaetigen(b, True))["status"] == "fehler"

    async def test_hangup_during_submission_keeps_other_call_from_retrying(self):
        sent = asyncio.Event()

        async def handler(request):
            response = self.airline(request)
            if request.method == "POST":
                sent.set()
                await asyncio.Event().wait()
            return response

        (first, a), (second, b) = await self.parallel_offers(handler=handler)
        booking = asyncio.create_task(first.bestaetigen(a, True))
        await asyncio.wait_for(sent.wait(), 1)
        booking.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await booking
        assert (await second.bestaetigen(b, True))["status"] == "fehler"
        assert (await second.passagier())["offen"] == ["bahn-gutschein"]
        assert len(self.posts) == 1

    async def test_no_missing_or_stale_header_can_restore_a_departed_flight(self):
        class BerlinClock(datetime):
            @classmethod
            def now(cls, tz):
                return cls(2026, 12, 16, 20, 6, tzinfo=tz)

        with patch("spreeair.partner.datetime", BerlinClock):
            api = self.make_api(today=None, allow_writes=True)
            await self.verify(api)
            for stamp in ("", "bad", "Wed, 16 Dec 2026 18:00:00 GMT"):
                self.headers["Date"] = stamp
                assert not (await api.fluege())["fluege"]
                assert not (await api.flug("F-23"))["verfuegbar"]
                assert (await api.vorbereiten("umbuchung", "F-23"))["status"] == "fehler"
        assert not self.posts

    async def test_even_matching_record_cannot_override_missing_ok_or_refusal(self):
        for code, response in (
            (200, {"status": "OK", "neuerFlug": "SPR 23", "error": "failed"}),
            (200, {"status": "OK", "neuerFlug": "SPR 24"}),
            (200, {"status": "ABGELEHNT"}), (200, {}), (201, self.responses["umbuchung"]),
            (202, self.responses["umbuchung"]),
            (503, {}),
        ):
            self.person.update(status="GESTRANDET", aktuellerFlug=None)
            self.api = self.make_api(allow_writes=True)
            self.post_code, self.responses["umbuchung"] = code, response
            await self.verify()
            result = await self.api.bestaetigen(await self.offer(), True)
            assert result["status"] == "unklar" and "beleg" not in result
            assert (await self.api.vorbereiten("umbuchung", "F-23"))["status"] == "fehler"
        assert len(self.posts) == 7

    async def test_rail_refreshes_inventory_rules_and_notices_and_reasks_after_seat_loss(self):
        reads = []

        def observe(request):
            reads.append(request.url.path.split("/")[-1])
            return self.airline(request)

        self.api = self.make_api(allow_writes=True, handler=observe)
        await self.verify()
        token = await self.offer("bahn-gutschein")
        reads.clear()
        self.flight["freiePlaetze"] = 0
        result = await self.api.bestaetigen(token, True)
        assert {"P-1", "regeln", "lage", "fluege"} <= set(reads)
        assert result["status"] == "fehler" and "erneut" in result["hinweis"]
        assert (await self.api.bestaetigen(token, True))["status"] == "fehler"
        assert not self.posts
        new = await self.offer("bahn-gutschein")
        assert (await self.api.bestaetigen(new, True))["status"] == "erfolg"
        assert len(self.posts) == 1

    def pending_airline(self, read, *, action="umbuchung", status=202, ack=None, headers=None, shared=None):
        self.now, self.polls, self.notices = 0, [], []
        self.enterContext(patch("spreeair.partner.monotonic", lambda: self.now))
        self.person.update(status="GESTRANDET", aktuellerFlug=None)
        self.update_passenger = False
        submitted = False

        def handle(request):
            nonlocal submitted
            if request.method == "POST":
                assert not submitted and request.url.path.endswith("/" + action)
                submitted = True
                self.airline(request)
                response = {"status": "PENDING", "vorgangId": "V-9", **(ack or {})}
                return httpx.Response(status, json=response, headers=headers)
            if not submitted:
                return self.airline(request)
            assert request.method == "GET" and request.url.raw_path == b"/api/v1/passagiere/P-1"
            self.polls.append(self.now)
            result = read(self.now)
            if isinstance(result, httpx.Response):
                return result
            return httpx.Response(200, json={**self.person, **result})

        async def wait(seconds):
            assert seconds > 0
            self.now += seconds
            await asyncio.sleep(0)

        async def notify():
            self.notices.append((self.now, len(self.polls)))

        self.api = self.make_api(handler=handle, coordinator=shared, allow_writes=True)
        self.api._wait = wait
        self.api.on_processing = notify

    async def test_delayed_or_immediate_matching_flight_confirms_once(self):
        for status in (200, 201, 202):
            for delay in (0, 11):
                with self.subTest(status=status, delay=delay):
                    self.pending_airline(lambda t: {} if t < delay else {
                        "status": "UMGEBUCHT", "aktuellerFlug": "F-23" if delay else "SPR 23",
                        "vorgangId": "V-9", "vorgangStatus": "OK",
                    }, status=status)
                    await self.verify()
                    token = await self.offer()
                    result = await self.api.bestaetigen(token, True)
                    assert self.notices == [(0, 0)]
                    assert self.polls == ([0, 3, 6, 9, 12] if delay else [0])
                    assert result["status"] == "erfolg" and result["beleg"]["flugNr"] == "SPR 23"
                    assert "V-9" not in str(result) and "P-1" not in str(result)
                    assert (await self.api.bestaetigen(token, True))["status"] == "fehler"
                    assert self.api._bookings.hold["P-1"] == set()
                    assert self.api._bookings.done["P-1"] == {"umbuchung"}
        assert len(self.posts) == 6

    async def test_pending_timeout_or_call_deadline_keeps_hold_across_reconnect(self):
        for deadline in (40, 7):
            shared = BookingCoordinator()
            self.pending_airline(lambda t: {}, shared=shared)
            self.api.deadline = deadline
            await self.verify()
            result = await self.api.bestaetigen(await self.offer(), True)
            assert self.now == min(deadline, 25)
            assert self.polls == list(range(0, self.now, 3)) and self.notices == [(0, 0)]
            assert result["status"] == "unklar" and result["in_bearbeitung"]
            assert "Rückruf" in result["hinweis"] and "beleg" not in result
            self.api.disconnect()
            other = self.make_api(allow_writes=True, coordinator=shared)
            await self.verify(other)
            assert (await other.passagier())["offen"] == ["umbuchung"]
            for action in ("umbuchung", "bahn-gutschein"):
                assert (await other.vorbereiten(action, "F-23"))["status"] == "fehler"
        assert len(self.posts) == 2

    async def test_retry_after_limits_only_passenger_polls(self):
        def read(t):
            if t == 4:
                return httpx.Response(429, headers={"Retry-After": "8"})
            if t == 12:
                raise httpx.ReadTimeout("Temporary read failure")
            return {"status": "UMGEBUCHT", "aktuellerFlug": "SPR 23"}

        self.pending_airline(read, headers={"Retry-After": "4"})
        await self.verify()
        assert (await self.api.bestaetigen(await self.offer(), True))["status"] == "erfolg"
        assert self.polls == [4, 12, 15] and len(self.posts) == 1
        self.pending_airline(lambda _: httpx.Response(429, headers={"Retry-After": "100"}))
        await self.verify()
        assert (await self.api.bestaetigen(await self.offer(), True))["in_bearbeitung"]
        assert self.polls == [0] and self.now == 25 and len(self.posts) == 2

    async def test_pending_rejects_unrelated_or_unproven_record(self):
        for mismatch in ({"id": "P-2"}, {"wohnort": "Berlin"}, {"vorgangId": "other"},
                         {"aktuellerFlug": "SPR 99"}, {"status": "BAHN"}, {"vorgangStatus": "ERROR"},
                         {"vorgangStatus": "PENDING"}, {"success": False}, {"error": "failed"}):
            with self.subTest(mismatch=mismatch):
                self.pending_airline(lambda _: {
                    "status": "UMGEBUCHT", "aktuellerFlug": "SPR 23", **mismatch,
                })
                await self.verify()
                result = await self.api.bestaetigen(await self.offer(), True)
                assert result["status"] == "unklar" and "beleg" not in result
                assert self.api._bookings.hold["P-1"] == {"umbuchung"}

    async def test_pending_rail_needs_final_state_destination_and_genuine_code(self):
        for fields, ack, success in (
            ({"status": "BAHN", "gutscheinId": "B-21"}, {"ziel": "München"}, True),
            ({"status": "BAHN"}, {"gutscheinId": "B-21"}, True),
            ({"status": "BAHN"}, {}, False),
            ({"status": "BAHN", "gutscheinId": "V-9"}, {}, False),
            ({"status": "BAHN", "gutscheinId": "B-21", "ziel": "FRA"}, {}, False),
            ({"status": "BAHN", "gutscheinId": "B-21"}, {"gutscheinId": "B-32"}, False),
            ({"status": "GESTRANDET", "gutscheinId": "B-21"}, {}, False),
        ):
            with self.subTest(fields=fields, ack=ack):
                self.pending_airline(lambda t: fields if t >= 3 else {}, action="bahn-gutschein", ack=ack)
                await self.verify()
                result = await self.api.bestaetigen(await self.offer("bahn-gutschein"), True)
                if success:
                    assert result["status"] == "erfolg" and result["beleg"] == {"gutscheinId": "B-21"}
                    assert self.polls == [0, 3]
                else:
                    assert result["status"] == "unklar" and "beleg" not in result
                assert self.notices == [(0, 0)] and "V-9" not in str(result)
        assert len(self.posts) == 7

    async def test_pending_callback_cannot_be_proved_by_an_itinerary_change(self):
        self.pending_airline(lambda _: {"status": "UMGEBUCHT"}, action="rueckruf")
        await self.verify()
        token = await self.offer("rueckruf", grund="Hilfe", zusammenfassung="Gast braucht weitere Hilfe.")
        result = await self.api.bestaetigen(token, True)
        assert result["status"] == "unklar" and "beleg" not in result
        assert not self.polls and len(self.posts) == 1
        assert self.api._bookings.hold["P-1"] == {"rueckruf"}

    async def test_hangup_during_pending_stops_checks_and_blocks_concurrent_confirmation(self):
        shared = BookingCoordinator()
        self.pending_airline(lambda _: {}, shared=shared)
        other = self.make_api(allow_writes=True, coordinator=shared)
        await self.verify()
        await self.verify(other)
        token = await self.offer()
        token2 = (await other.vorbereiten("umbuchung", "F-23"))["vorschlag_id"]
        waiting = asyncio.Event()
        real_wait = Partner._wait

        async def wait(seconds):
            waiting.set()
            await real_wait(self.api, seconds)

        self.api._wait = wait
        async with asyncio.timeout(1):
            first = asyncio.create_task(self.api.bestaetigen(token, True))
            await waiting.wait()
            second = asyncio.create_task(other.bestaetigen(token2, True))
            await asyncio.sleep(0)
            assert not second.done()
            self.api.disconnect()
            assert (await first)["status"] == "unklar"
            assert (await second)["status"] == "fehler"
        assert self.polls == [0] and len(self.posts) == 1

    async def test_disconnect_cancels_an_inflight_read_and_preserves_hold(self):
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def handler(request):
            if self.posts:
                assert request.method == "GET" and request.url.path.endswith("/passagiere/P-1")
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()
            return self.airline(request)

        self.post_code = 202
        self.responses["umbuchung"] = {"status": "PENDING", "vorgangId": "V-9"}
        self.api = self.make_api(handler=handler, allow_writes=True)
        await self.verify()
        token = await self.offer()
        async with asyncio.timeout(1):
            task = asyncio.create_task(self.api.bestaetigen(token, True))
            await started.wait()
            self.api.disconnect()
            assert (await task)["status"] == "unklar"
        assert cancelled.is_set() and len(self.posts) == 1
        assert self.api._bookings.hold["P-1"] == {"umbuchung"}

    async def test_missing_operation_id_cannot_turn_a_matching_record_into_proof(self):
        self.post_code = 202
        self.responses["umbuchung"] = {"status": "PENDING"}
        await self.verify()
        result = await self.api.bestaetigen(await self.offer(), True)
        assert result["status"] == "unklar" and "in_bearbeitung" not in result
        assert "beleg" not in result and len(self.posts) == 1

    async def test_conflicting_pending_reply_cannot_acknowledge_this_submission(self):
        for mismatch in ({"passagierId": "P-2"}, {"neuerFlug": "SPR 99"}, {"fehler": "rejected"},
                         {"flugId": "F-99"}, {"ziel": "FRA"}, {"vorgangId": "  "}, {"vorgangId": None},
                         {"ok": False}, {"success": False}, {"erfolg": False}, {"error": "no"},
                         {"vorgangStatus": "ERROR"}):
            with self.subTest(mismatch=mismatch):
                self.pending_airline(lambda _: {
                    "status": "UMGEBUCHT", "aktuellerFlug": "SPR 23",
                }, ack=mismatch)
                await self.verify()
                result = await self.api.bestaetigen(await self.offer(), True)
                assert result["status"] == "unklar" and "in_bearbeitung" not in result
                assert "beleg" not in result and not self.notices

    async def test_voucher_accepts_city_or_code_only_for_the_confirmed_destination(self):
        for reported, valid in (("Frankfurt", True), ("FRA", True), ("Frankfurt ", True),
                                ("München", False), ("Frankfurt (Oder)", False), (None, False)):
            with self.subTest(reported=reported):
                self.person.update(ziel="FRA", status="GESTRANDET")
                self.flight.update(ziel="FRA", stat="CNL")
                self.responses["bahn-gutschein"]["ziel"] = reported
                self.api = self.make_api(allow_writes=True)
                await self.verify()
                token = await self.offer("bahn-gutschein")
                result = await self.api.bestaetigen(token, True)
                assert result["status"] == ("erfolg" if valid else "unklar")
                if valid:
                    assert result["beleg"] == {"gutscheinId": "B-2"}
                else:
                    assert "beleg" not in result
                assert (await self.api.vorbereiten("bahn-gutschein"))["status"] == "fehler"
        assert len(self.posts) == 6
