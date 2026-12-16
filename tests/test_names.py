"""Only a unique match to facts supplied by the caller may reveal a trip."""

from unittest import IsolatedAsyncioTestCase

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
        self.api = Partner("test-only", allow_writes=True, transport=httpx.MockTransport(self.airline))
        self.addAsyncCleanup(self.api.aclose)

    def airline(self, request):
        assert request.method == "GET"
        path = request.url.path.removeprefix("/api/v1/")
        if path == "passagiere":
            if request.url.params["nachname"] == self.fail_search:
                return httpx.Response(503)
            rows = [
                {field: p[field] for field in ("id", "vorname", "nachname")}
                for p in self.people if all(
                    p[key] == request.url.params[key] for key in ("nachname", "vorname")
                )
            ]
            return httpx.Response(200, json={"treffer": rows})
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
