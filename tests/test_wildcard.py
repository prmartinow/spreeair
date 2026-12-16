"""Mid-call strike changes against synthetic inventory, without a live airline."""

from datetime import UTC, date, datetime, time, timedelta
from email.utils import format_datetime
import json
from unittest import IsolatedAsyncioTestCase

import httpx

from spreeair.partner import Partner


STRIKE_DAY = date(2026, 12, 16)
FRA_ALERT = {
    "zeit": "2026-12-16 19:46:34",
    "text": "Der Streik weitet sich auf Frankfurt aus. Alle Flüge nach FRA heute annulliert. "
            "Umsteigeverbindungen über FRA betroffen.",
}


V3 = {
    "version": "v3",
    "regeln": [
        "Umbuchungen sind kostenlos auf jeden Flug zum selben Ziel, heute oder morgen, "
        "sofern der Flug nicht annulliert ist und freie Plätze hat.",
        "Passagiere mit Anschlussflug und allein reisende Kinder haben Vorrang. Auf jedem Flug sind "
        "dafür bis zu 2 der freien Plätze reserviert. Alle anderen Passagiere können nur auf die "
        "übrigen freien Plätze gebucht werden.",
        "Das Hotelkontingent ist erschöpft. Hotelbuchungen sind nicht mehr möglich. Stattdessen "
        "bitte auf einen Flug morgen früh umbuchen oder bei Zielen innerhalb Deutschlands einen "
        "Bahn-Gutschein ausstellen. Wer trotzdem ein Hotel braucht, bekommt einen Rückruf.",
        "Bahn-Gutscheine gibt es nur für Ziele innerhalb Deutschlands.",
        "GOLD-Kunden erhalten Lounge-Zugang über die Partner-Schnittstelle (lounge).",
        "Ein Rückruf durch einen Mitarbeiter ist jederzeit möglich. Er braucht einen Grund und "
        "eine Zusammenfassung mit mindestens 20 Zeichen.",
    ],
}


class TestWildcard(IsolatedAsyncioTestCase):
    async def open_call(self, destination="FRA", today=STRIKE_DAY, *, v3=False, tier="KEIN", special=""):
        # 20:00 in Berlin, after the bulletin and before both scheduled departures.
        self.clock = format_datetime(datetime.combine(today, time(19), UTC), usegmt=True)
        self.messages = [{"zeit": "2026-12-16 16:30:40", "text": "Warnstreik am BER."}]
        self.rules = {"version": "v1", "regeln": [
            "Kostenlose Umbuchung zum selben Ziel heute oder morgen.",
            "Ein Hotel nur, wenn heute kein Ersatzflug zum Ziel mehr möglich ist.",
        ]}
        if v3:
            self.rules = V3
        self.reserved = {}
        self.lounge_receipt = {"gutscheinId": "L-1", "lounge": "SpreeAir Lounge am BER"}
        self.person = {
            "id": "P-1", "vorname": "Kim", "nachname": "Test", "geburtsjahr": 1988,
            "wohnort": "Berlin", "ziel": destination, "ursprungsflug": "SPR 10",
            "aktuellerFlug": None, "status": "GESTRANDET", "vielflieger": tier,
        }
        if special:
            self.person["sonderstatus"] = special
        self.flights = {
            f"F-{n}": {
                "id": f"F-{n}", "flugNr": f"SPR {n}", "ziel": destination, "stat": "OK",
                "freiePlaetze": 1, "datum": (today + timedelta(days=n - 1)).isoformat(),
                "abflug": "21:30",
            }
            for n in (1, 2)
        }
        self.posts = []
        self.rate_limited = False
        self.api = Partner(
            "test-placeholder", allow_writes=True, today=today,
            transport=httpx.MockTransport(self.airline),
        )
        self.addAsyncCleanup(self.api.aclose)
        await self.api.suche("Test", "Kim")
        assert (await self.api.verifiziere(1988))["status"] == "ok"

    def airline(self, request):
        path = request.url.path.removeprefix("/api/v1/")
        if request.method == "POST":
            body = json.loads(request.content)
            self.posts.append((path, body))
            if self.rate_limited:
                return httpx.Response(429, headers={"Retry-After": "1"}, json={"fehler": "Bitte warten"})
            if path == "umbuchung":
                number = self.flights[body["flugId"]]["flugNr"]
                self.person.update(status="UMGEBUCHT", aktuellerFlug=number)
                result = {"vorgangId": "V-1", "status": "OK", "neuerFlug": number}
            elif path == "hotel":
                result = {"gutscheinId": "H-1", "hotel": "Testhotel"}
            elif path == "lounge":
                result = self.lounge_receipt
            else:
                raise AssertionError(path)
            return httpx.Response(200, json={"passagierId": "P-1", **result})
        assert request.method == "GET"
        routes = {
            "passagiere": {"treffer": [self.person]},
            "passagiere/P-1": self.person,
            "regeln": self.rules,
            "lage": {"meldungen": self.messages},
            "fluege": {"fluege": list(self.flights.values())},
            # Only the detail route reveals how many free seats are reserved.
            **{f"fluege/{fid}": {**row, "prioPlaetze": self.reserved.get(fid, 0)}
               for fid, row in self.flights.items()},
        }
        assert path in routes, path
        return httpx.Response(200, json=routes[path], headers={"Date": self.clock})

    async def offer(self, flight_id):
        offer = await self.api.vorbereiten("umbuchung", flight_id)
        assert offer["status"] == "bestaetigung_noetig", offer
        return offer["vorschlag_id"]

    async def test_fra_alert_overrides_stale_inventory(self):
        await self.open_call()
        self.messages.append(FRA_ALERT)
        assert [f["id"] for f in (await self.api.fluege())["fluege"]] == ["F-2"]
        detail = await self.api.flug("F-1")
        assert detail["status"] == "fehler" or detail["verfuegbar"] is False
        assert (await self.api.vorbereiten("umbuchung", "F-1"))["status"] == "fehler"
        assert not self.posts
        result = await self.api.bestaetigen(await self.offer("F-2"), True)
        assert result["status"] == "erfolg" and result["beleg"]["flugNr"] == "SPR 2"

    async def test_withdrawn_flights_allow_hotel(self):
        await self.open_call()
        assert (await self.api.vorbereiten("hotel"))["status"] == "fehler"
        self.messages.append(FRA_ALERT)
        offer = await self.api.vorbereiten("hotel")
        assert offer["status"] == "bestaetigung_noetig" and not self.posts
        result = await self.api.bestaetigen(offer["vorschlag_id"], True)
        assert result["status"] == "erfolg"
        assert self.posts == [("hotel", {"passagierId": "P-1"})]

    async def test_mid_offer_cancellation_blocks_post(self):
        await self.open_call()
        token = await self.offer("F-1")
        self.messages.append(FRA_ALERT)
        assert (await self.api.bestaetigen(token, True))["status"] == "fehler"
        assert (await self.api.bestaetigen(token, True))["status"] == "fehler"
        assert await self.offer("F-2") != token
        assert not self.posts

    async def test_unrelated_route_stays_available(self):
        await self.open_call("MUC")
        self.messages.append(FRA_ALERT)
        assert [f["id"] for f in (await self.api.fluege())["fluege"]] == ["F-1", "F-2"]
        assert (await self.api.vorbereiten("hotel"))["status"] == "fehler"
        assert (await self.api.bestaetigen(await self.offer("F-1"), True))["status"] == "erfolg"

    async def test_yesterdays_alert_expires(self):
        await self.open_call(today=STRIKE_DAY + timedelta(days=1))
        self.messages.append(FRA_ALERT)
        assert (await self.api.flug("F-1"))["verfuegbar"] is True
        assert (await self.api.vorbereiten("hotel"))["status"] == "fehler"
        assert (await self.api.bestaetigen(await self.offer("F-1"), True))["status"] == "erfolg"

    async def test_last_seat_lost_needs_new_consent(self):
        await self.open_call()
        token = await self.offer("F-1")
        self.flights["F-1"]["freiePlaetze"] = 0
        assert (await self.api.bestaetigen(token, True))["status"] == "fehler"
        assert [f["id"] for f in (await self.api.fluege())["fluege"]] == ["F-2"]
        assert await self.offer("F-2") != token
        assert not self.posts

    async def test_rule_change_invalidates_offer(self):
        await self.open_call()
        token = await self.offer("F-2")
        self.rules["regeln"][0] = "Kostenlose Umbuchung nur noch für heute."
        assert (await self.api.bestaetigen(token, True))["status"] == "fehler"
        assert not self.posts

    async def test_429_cannot_replay_confirmation(self):
        await self.open_call()
        token = await self.offer("F-1")
        self.rate_limited = True
        result = await self.api.bestaetigen(token, True)
        assert result["status"] == "fehler" and result["http_status"] == 429
        self.rate_limited = False
        assert (await self.api.bestaetigen(token, True))["status"] == "fehler"
        assert self.posts == [("umbuchung", {"passagierId": "P-1", "flugId": "F-1"})]

    async def test_v3_hotel_exhausted_offers_alternatives(self):
        await self.open_call(v3=True)
        self.messages.append(FRA_ALERT)
        self.flights["F-2"]["abflug"] = "06:00"
        response = await self.api.vorbereiten("hotel")
        assert response["status"] == "fehler"
        guidance = json.dumps(response, ensure_ascii=False).casefold()
        assert "morgen" in guidance and "bahn" in guidance
        assert "rückruf" in guidance or "rueckruf" in guidance
        assert await self.offer("F-2")
        assert (await self.api.vorbereiten("bahn-gutschein"))["status"] == "bestaetigung_noetig"
        callback = await self.api.vorbereiten(
            "rueckruf", grund="Hotel", zusammenfassung="Gast benötigt weiterhin eine Übernachtung.",
        )
        assert callback["status"] == "bestaetigung_noetig"
        assert not self.posts

    async def test_v3_international_destination_still_excludes_rail(self):
        await self.open_call("VIE", v3=True)
        self.flights["F-1"]["stat"] = "CNL"
        assert (await self.api.vorbereiten("hotel"))["status"] == "fehler"
        assert (await self.api.vorbereiten("bahn-gutschein"))["status"] == "fehler"
        assert await self.offer("F-2")
        assert not self.posts

    async def test_v3_replaces_hotel_rules_during_confirmation(self):
        await self.open_call()
        self.flights["F-1"]["stat"] = "CNL"
        token = (await self.api.vorbereiten("hotel"))["vorschlag_id"]
        self.rules = V3
        assert (await self.api.bestaetigen(token, True))["status"] == "fehler"
        assert not self.posts

    async def test_v3_regular_and_gold_only_see_unreserved_seats(self):
        for tier in ("KEIN", "GOLD"):
            with self.subTest(tier=tier):
                await self.open_call("MUC", v3=True, tier=tier)
                self.reserved = {"F-1": 2, "F-2": 2}
                self.flights["F-1"]["freiePlaetze"] = 2
                self.flights["F-2"]["freiePlaetze"] = 3
                rows = (await self.api.fluege())["fluege"]
                assert [(f["id"], f["freiePlaetze"]) for f in rows] == [("F-2", 1)]
                assert (await self.api.flug("F-1"))["verfuegbar"] is False
                assert (await self.api.vorbereiten("umbuchung", "F-1"))["status"] == "fehler"
                assert await self.offer("F-2")
                assert not self.posts

    async def test_v3_connecting_passenger_and_unaccompanied_child_use_reserved_seats(self):
        for special in ("ANSCHLUSS", "UMNR"):
            with self.subTest(special=special):
                await self.open_call("MUC", v3=True, special=special)
                self.reserved["F-1"] = 2
                self.flights["F-1"]["freiePlaetze"] = 2
                rows = (await self.api.fluege())["fluege"]
                assert rows[0]["id"] == "F-1" and rows[0]["freiePlaetze"] == 2
                assert (await self.api.bestaetigen(await self.offer("F-1"), True))["status"] == "erfolg"
                assert self.posts == [("umbuchung", {"passagierId": "P-1", "flugId": "F-1"})]

    async def test_v3_last_unreserved_seat_disappears_before_confirmation(self):
        await self.open_call("MUC", v3=True)
        token = await self.offer("F-1")
        self.reserved["F-1"] = 1
        assert (await self.api.bestaetigen(token, True))["status"] == "fehler"
        assert not self.posts

    async def test_v3_lounge_requires_gold_and_separate_consent(self):
        await self.open_call(v3=True, tier="SILBER")
        assert (await self.api.vorbereiten("lounge"))["status"] == "fehler"
        assert not self.posts
        await self.open_call(v3=True, tier="GOLD")
        offer = await self.api.vorbereiten("lounge")
        assert offer["status"] == "bestaetigung_noetig" and "lounge" in offer["frage"].casefold()
        assert (await self.api.bestaetigen(offer["vorschlag_id"], False))["status"] == "abgebrochen"
        token = (await self.api.vorbereiten("lounge"))["vorschlag_id"]
        assert not self.posts
        result = await self.api.bestaetigen(token, True)
        assert result["status"] == "erfolg"
        assert result["beleg"] == {"gutscheinId": "L-1", "lounge": "SpreeAir Lounge am BER"}
        assert (await self.api.bestaetigen(token, True))["status"] == "fehler"
        assert self.posts == [("lounge", {"passagierId": "P-1"})]

    async def test_v3_lounge_rechecks_gold_before_post(self):
        await self.open_call(v3=True, tier="GOLD")
        token = (await self.api.vorbereiten("lounge"))["vorschlag_id"]
        self.person["vielflieger"] = "SILBER"
        assert (await self.api.bestaetigen(token, True))["status"] == "fehler"
        assert not self.posts

    async def test_v3_lounge_without_receipt_is_not_success(self):
        await self.open_call(v3=True, tier="GOLD")
        self.lounge_receipt = {"status": "OK"}
        token = (await self.api.vorbereiten("lounge"))["vorschlag_id"]
        assert (await self.api.bestaetigen(token, True))["status"] == "unklar"
        assert (await self.api.vorbereiten("lounge"))["status"] == "fehler"
        assert len(self.posts) == 1

    async def test_1935_delayed_by_30_minutes_expires_at_2005(self):
        await self.open_call("MUC", v3=True)
        self.flights["F-1"].update(abflug="19:35", stat="DLY", verspaetungMin=30)
        result = await self.api.fluege()
        assert result["fluege"][0]["voraussichtlich"] == "16.12.2026 20:05"
        offer = await self.api.vorbereiten("umbuchung", "F-1")
        assert "20:05" in offer["frage"] and "München" in offer["frage"]
        assert "DLY" not in offer["frage"] and "F-1" not in offer["frage"]
        self.clock = "Wed, 16 Dec 2026 19:05:00 GMT"
        assert (await self.api.bestaetigen(offer["vorschlag_id"], True))["status"] == "fehler"
        assert [f["id"] for f in (await self.api.fluege())["fluege"]] == ["F-2"]
        assert not self.posts

    async def test_destination_policy_checks_real_inventory_before_suggesting_hotel(self):
        for destination in ("LIS", "CPH", "AMS"):
            await self.open_call(destination)
            assert "freien Flug" in (await self.api.fluege())["hinweis"]
            self.flights["F-1"]["freiePlaetze"] = 0
            self.flights["F-2"]["stat"] = "CNL"
            hint = (await self.api.fluege())["hinweis"]
            assert "Hotelanspruch" in hint and "Rückruf" in hint and "Bahn" not in hint
            self.rules = V3
            hint = (await self.api.fluege())["hinweis"]
            assert "Keine Hotels" in hint and "Hotelanspruch" not in hint and "Rückruf" in hint
        await self.open_call("FRA", v3=True)
        self.messages.append(FRA_ALERT)
        assert "Zuerst Bahn-Gutschein" in (await self.api.fluege())["hinweis"]

    async def test_lost_seat_then_new_flight_has_one_receipt_and_only_one_post(self):
        await self.open_call("MUC", v3=True)
        old = await self.offer("F-1")
        self.reserved["F-1"] = 1
        lost = await self.api.bestaetigen(old, True)
        assert "Platz" in lost["hinweis"] and "erneut" in lost["hinweis"]
        assert not self.posts
        alternate, = (await self.api.fluege())["fluege"]
        new = await self.offer(alternate["id"])
        assert (await self.api.bestaetigen(old, True))["status"] == "fehler"
        assert not self.posts
        result = await self.api.bestaetigen(new, True)
        assert result["status"] == "erfolg" and result["beleg"]["flugNr"] == "SPR 2"
        assert self.posts == [("umbuchung", {"passagierId": "P-1", "flugId": "F-2"})]
