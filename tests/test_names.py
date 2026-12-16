"""Only a unique match to facts supplied by the caller may reveal a trip."""

from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx

from spreeair.partner import Partner


class TestNames(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.first = {
            "id": "P-10", "vorname": "Jörg", "nachname": "Müller", "geburtsjahr": 1971,
            "wohnort": "Köln", "ziel": "MUC", "ursprungsflug": "SPR 10", "status": "GESTRANDET",
        }
        self.second = {
            **self.first, "id": "P-11", "ziel": "HAM", "ursprungsflug": "SPR 11",
        }
        self.people = [self.first, self.second]
        self.fail_search = ""
        self.queries = []
        self.busy_at = None
        self.retry_after = "12"
        self.api = Partner("test-only", allow_writes=True, transport=httpx.MockTransport(self.airline))
        self.addAsyncCleanup(self.api.aclose)

    def airline(self, request):
        assert request.method == "GET"
        path = request.url.path.removeprefix("/api/v1/")
        if path == "passagiere":
            self.queries.append((request.url.params["nachname"], request.url.params["vorname"]))
            if len(self.queries) == self.busy_at:
                return httpx.Response(429, headers={"Retry-After": self.retry_after})
            if request.url.params["nachname"] == self.fail_search:
                return httpx.Response(503)
            rows = [
                {field: p[field] for field in ("id", "vorname", "nachname")}
                for p in self.people if all(
                    p[key] == request.url.params[key] for key in ("nachname", "vorname")
                )
            ]
            return httpx.Response(200, json={"treffer": rows})
        if self.busy_at == "detail":
            return httpx.Response(429, headers={"Retry-After": "5"})
        for person in self.people:
            if path == "passagiere/" + person["id"]:
                return httpx.Response(200, json=person)
        raise AssertionError(path)

    async def assert_private(self, result, status):
        assert result["status"] == status
        assert set(result) == {"status", "hinweis"}
        for person in self.people:
            for field in ("id", "vorname", "nachname", "wohnort", "geburtsjahr", "ziel", "ursprungsflug"):
                assert str(person[field]) not in result["hinweis"]
        assert (await self.api.passagier())["status"] == "fehler"
        assert (await self.api.vorbereiten("hotel"))["status"] == "fehler"

    async def search(self):
        await self.assert_private(await self.api.suche("Müller", "Jörg"), "geburtsjahr_noetig")

    async def test_rate_limited_variants_resume_only_after_wait_and_keep_both_ids(self):
        self.second.update(nachname="Mueller", vorname="Joerg")
        self.busy_at = 2
        with patch("spreeair.partner.monotonic", return_value=100) as clock:
            result = await self.api.suche("Müller", "Jörg")
            await self.assert_private(result, "suche_pausiert")
            assert "12 Sekunden" in result["hinweis"]
            await self.assert_private(await self.api.verifiziere(1971), "suche_pausiert")
            clock.return_value += 11
            await self.assert_private(await self.api.suche("Müller", "Jörg"), "suche_pausiert")
            assert len(self.queries) == 2
            clock.return_value += 1
            await self.search()
        assert len(self.queries) == 5
        assert self.queries.count(("Müller", "Jörg")) == 1
        await self.assert_private(await self.api.verifiziere(1971), "wohnort_noetig")
        result = await self.api.verifiziere(1971, "Köln", "SPR 11")
        assert result["passagier"]["ziel"] == "HAM"

    async def test_retry_after_date_holds_for_full_interval_without_automatic_requests(self):
        self.busy_at = 2
        self.retry_after = "Thu, 01 Jan 1970 00:01:40 GMT"
        with patch("spreeair.partner.time", return_value=80), patch(
            "spreeair.partner.monotonic", return_value=400
        ) as clock:
            result = await self.api.suche("Müller", "Jörg")
            assert "20 Sekunden" in result["hinweis"]
            clock.return_value += 19.9
            await self.assert_private(await self.api.suche("Müller", "Jörg"), "suche_pausiert")
            clock.return_value = 420
            assert len(self.queries) == 2
            await self.search()
            assert self.queries.count(("Müller", "Jörg")) == 1

    async def test_rate_limited_verification_keeps_its_candidates_private(self):
        await self.search()
        with patch("spreeair.partner.monotonic", return_value=100) as clock:
            self.busy_at = "detail"
            await self.assert_private(await self.api.verifiziere(1971), "pruefung_pausiert")
            self.busy_at = None
            clock.return_value += 6
            await self.assert_private(await self.api.verifiziere(1971), "wohnort_noetig")

    async def test_switching_names_discards_incomplete_matches(self):
        self.busy_at = 2
        with patch("spreeair.partner.monotonic", return_value=100) as clock:
            await self.assert_private(await self.api.suche("Müller", "Jörg"), "suche_pausiert")
            clock.return_value += 13
            await self.assert_private(await self.api.suche("Test", "Kim"), "name_pruefen")
            await self.assert_private(await self.api.verifiziere(1971, "Köln", "SPR 10"), "fehler")
            await self.search()
        assert self.queries.count(("Müller", "Jörg")) == 2

    async def test_omitted_umlauts_need_own_city_even_for_unique_year(self):
        self.people = [self.first]
        await self.assert_private(await self.api.suche("Muller", "Jorg"), "geburtsjahr_noetig")
        assert len(self.queries) <= 9 and len(set(self.queries)) == len(self.queries)
        await self.assert_private(await self.api.verifiziere(1971), "wohnort_noetig")
        await self.assert_private(await self.api.verifiziere(1971, "Berlin"), "fehler")
        assert (await self.api.verifiziere(1971, "Koeln"))["status"] == "ok"

    async def test_resume_while_checking_restored_names_still_requires_city(self):
        self.people = [self.first]
        self.busy_at = 3
        with patch("spreeair.partner.monotonic", return_value=100) as clock:
            await self.assert_private(await self.api.suche("Muller", "Jorg"), "suche_pausiert")
            clock.return_value += 13
            await self.assert_private(await self.api.suche("Muller", "Jorg"), "geburtsjahr_noetig")
        await self.assert_private(await self.api.verifiziere(1971), "wohnort_noetig")
        assert ("Mueller", "Joerg") in self.queries
        assert self.queries.count(("Müller", "Jörg")) == 1

    async def test_missing_umlaut_in_only_one_field_keeps_other_field_literal(self):
        self.first["vorname"] = "Max"
        assert (await self.api.suche("Muller", "Max"))["status"] == "geburtsjahr_noetig"
        await self.assert_private(await self.api.verifiziere(1971), "wohnort_noetig")
        assert (await self.api.verifiziere(1971, "Köln"))["status"] == "ok"

    async def test_plain_spelling_found_without_guessing_other_vowels(self):
        self.first.update(vorname="Jorg", nachname="Muller")
        assert (await self.api.suche("Muller", "Jorg"))["status"] == "geburtsjahr_noetig"
        assert self.queries == [("Muller", "Jorg")]
        assert (await self.api.verifiziere(1971))["status"] == "ok"

    async def test_year_selects_second_identity_regardless_of_search_order(self):
        self.second["geburtsjahr"] = 1995
        for _ in range(2):
            await self.search()
            result = await self.api.verifiziere(1995)
            assert result["passagier"]["ziel"] == "HAM"
            self.people.reverse()

    async def test_city_disambiguates_only_after_year_and_accepts_transliteration(self):
        self.second["wohnort"] = "Düsseldorf"
        await self.search()
        await self.assert_private(await self.api.verifiziere(1971), "wohnort_noetig")
        await self.assert_private(await self.api.verifiziere(1971, "Berlin"), "fehler")
        result = await self.api.verifiziere(1971, "  DUeSSELDORF  ")
        assert result["passagier"]["ziel"] == "HAM"

    async def test_same_city_requires_original_flight_without_hints(self):
        self.second["wohnort"] = "Koeln"
        await self.search()
        await self.assert_private(await self.api.verifiziere(1971), "wohnort_noetig")
        await self.assert_private(await self.api.verifiziere(1971, "Köln"), "ursprungsflug_noetig")
        await self.assert_private(await self.api.verifiziere(1971, "Köln", "SPR 1"), "fehler")
        result = await self.api.verifiziere(1971, "Koeln", "spr-1 1")
        assert result["passagier"]["ziel"] == "HAM"
        self.second["ursprungsflug"] = "SPR 12"
        await self.assert_private(await self.api.passagier(), "fehler")

    async def test_identical_facts_remain_unverified_even_with_original_flight(self):
        self.second["ursprungsflug"] = self.first["ursprungsflug"]
        await self.search()
        await self.assert_private(await self.api.verifiziere(1971, "Köln", "SPR10"), "fehler")

    async def test_variant_spellings_are_distinct_ids_and_never_preferred_by_order(self):
        self.second.update(nachname="Mueller", vorname="Joerg")
        await self.search()
        await self.assert_private(await self.api.verifiziere(1971), "wohnort_noetig")
        result = await self.api.verifiziere(1971, "Koeln", "SPR11")
        assert result["passagier"]["ziel"] == "HAM"

    async def test_changed_legal_spelling_on_detail_invalidates_entire_search(self):
        self.first["nachname"] = "Weiß"
        self.second["nachname"] = "Weiss"
        await self.api.suche("Weiß", "Jörg")
        self.first["nachname"] = "Weiss"
        await self.assert_private(await self.api.verifiziere(1971, "Köln", "SPR11"), "fehler")

    async def test_partial_lookup_failure_cannot_restore_previous_identity(self):
        self.second["nachname"] = "Mueller"
        await self.search()
        assert (await self.api.verifiziere(1971, "Köln", "SPR10"))["status"] == "ok"
        self.fail_search = "Mueller"
        await self.assert_private(await self.api.suche("Müller", "Jörg"), "fehler")
        await self.assert_private(await self.api.verifiziere(1971), "fehler")

    async def test_contradictory_flight_is_rejected_even_when_year_is_unique(self):
        self.second["geburtsjahr"] = 1995
        await self.search()
        await self.assert_private(await self.api.verifiziere(1995, "Köln", "SPR10"), "fehler")

    async def test_incomplete_candidate_cannot_be_ignored_to_force_unique_match(self):
        self.second["geburtsjahr"] = None
        await self.search()
        await self.assert_private(await self.api.verifiziere(1971), "fehler")
