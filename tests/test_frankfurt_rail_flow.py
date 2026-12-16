"""End-to-end rehearsal of one judged call: Frankfurt is closed today, so the caller takes the train.

Renate Weber from Potsdam, born 1990, was booked to Frankfurt. The fixture copies the shape of the
live partner data under rule version v3. Every request goes to a synthetic transport.

    1. "Guten Abend, Renate Weber, ich wollte nach Frankfurt."
    2. "Neunzehnhundertneunzig."
    3. "Komme ich heute noch nach Frankfurt?"
    4. "Dann lieber den Zug." ... "Ja, bitte."

Expected result: exactly one rail voucher request for P-1005 and a passenger record that shows BAHN.
"""

import json
from datetime import date
from unittest import IsolatedAsyncioTestCase

import httpx

from spreeair.consent import asks_about, clear_consent
from spreeair.partner import Partner


def _flight(number: int, day: str, departure: str, state: str, seats: int) -> dict:
    return {
        "id": f"F-{number}", "flugNr": f"SPR {number}", "ziel": "FRA", "zielName": "Frankfurt",
        "datum": day, "abflug": departure, "stat": state, "freiePlaetze": seats,
    }


class TestFrankfurtRailFlow(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.person = {
            "id": "P-1005", "vorname": "Renate", "nachname": "Weber", "wohnort": "Potsdam",
            "geburtsjahr": 1990, "ziel": "FRA", "ursprungsflug": "SPR 31", "aktuellerFlug": None,
            "status": "GESTRANDET", "vielflieger": "KEIN", "sonderstatus": None,
            "anschlussInfo": None,
        }
        self.flights = [
            _flight(31, "2026-12-16", "06:30", "CNL", 0),
            _flight(33, "2026-12-16", "09:45", "CNL", 0),
            _flight(32, "2026-12-16", "13:55", "CNL", 0),
            _flight(34, "2026-12-16", "16:50", "CNL", 0),
            _flight(35, "2026-12-16", "19:20", "CNL", 0),
            _flight(36, "2026-12-17", "06:15", "OK", 5),
            _flight(37, "2026-12-17", "08:50", "OK", 11),
            _flight(38, "2026-12-17", "11:45", "OK", 8),
        ]
        self.rules = {"version": "v3", "regeln": [
            "Umbuchungen sind kostenlos auf jeden Flug zum selben Ziel, heute oder morgen.",
            "Das Hotelkontingent ist erschöpft.",
            "Bahn-Gutscheine gibt es nur für Ziele innerhalb Deutschlands.",
        ]}
        self.notices = [
            {"zeit": "2026-12-16 16:30:40", "text": "Warnstreik des Bodenpersonals am BER."},
            {"zeit": "2026-12-16 19:46:34", "text": "Der Streik weitet sich auf Frankfurt aus. "
             "Alle Flüge nach FRA heute annulliert. Umsteigeverbindungen über FRA betroffen."},
            {"zeit": "2026-12-16 19:46:52", "text": "Alle Partnerhotels am BER ausgebucht. "
             "Ab sofort keine Hotelbuchungen mehr. Neue Regeln beachten."},
        ]
        self.posts = []
        self.api = Partner(
            "test-placeholder", transport=httpx.MockTransport(self.airline),
            allow_writes=True, today=date(2026, 12, 16),
        )
        self.addAsyncCleanup(self.api.aclose)

    def airline(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["X-SpreeAir-Key"] == "test-placeholder"
        path = request.url.path.removeprefix("/api/v1/")
        if request.method == "POST":
            body = json.loads(request.content)
            self.posts.append((path, body))
            assert path == "bahn-gutschein" and body == {"passagierId": "P-1005"}
            self.person["status"] = "BAHN"
            return httpx.Response(
                200, json={"gutscheinId": "B-77", "passagierId": "P-1005", "ziel": "FRA"}
            )
        if path == "passagiere":
            summary = ("id", "vorname", "nachname", "wohnort", "ziel", "status")
            match = request.url.params["nachname"] == "Weber"
            data = {"treffer": [{k: self.person[k] for k in summary}] if match else []}
        elif path == "passagiere/P-1005":
            data = self.person
        elif path == "fluege":
            assert request.url.params["ziel"] == "FRA"
            data = {"fluege": self.flights}
        elif path.startswith("fluege/"):
            flight = next(f for f in self.flights if f["id"] == path.removeprefix("fluege/"))
            data = {**flight, "verspaetungMin": 0, "kapazitaet": 150, "prioPlaetze": 2}
        elif path == "regeln":
            data = self.rules
        elif path == "lage":
            data = {"meldungen": self.notices}
        else:
            return httpx.Response(404, json={"fehler": "NICHT_GEFUNDEN"})
        return httpx.Response(200, json=data, headers={"date": "Wed, 16 Dec 2026 19:10:00 GMT"})

    async def test_closed_route_becomes_one_rail_voucher(self):
        # 1. "Guten Abend, Renate Weber, ich wollte nach Frankfurt."
        found = await self.api.suche("Weber", "Renate")
        assert found["status"] == "geburtsjahr_noetig"
        assert "Potsdam" not in json.dumps(found, ensure_ascii=False)

        # 2. "Neunzehnhundertneunzig."
        verified = await self.api.verifiziere(1990)
        assert verified["status"] == "ok"
        assert verified["passagier"]["ziel"] == "FRA"
        assert verified["passagier"]["status"] == "GESTRANDET"

        # 3. "Komme ich heute noch nach Frankfurt?"
        options = await self.api.fluege()
        assert options["status"] == "ok"
        assert "Heute sind alle Flüge nach FRA annulliert" in options["hinweis"]
        assert "Bahn-Gutschein nach Frankfurt anbieten" in options["hinweis"]
        offered = options["fluege"]
        assert [f["flugNr"] for f in offered] == ["SPR 36", "SPR 37", "SPR 38"]
        assert {f["datum"] for f in offered} == {"2026-12-17"}
        # Two of the free seats on each flight are held for priority passengers.
        assert [f["freiePlaetze"] for f in offered] == [3, 9, 6]
        hotel = await self.api.vorbereiten("hotel")
        assert hotel["status"] == "fehler" and "ausgebucht" in hotel["hinweis"]

        # 4. "Dann lieber den Zug." states a preference. It is not yet consent.
        assert not clear_consent("Dann lieber den Zug.")
        proposal = await self.api.vorbereiten("bahn-gutschein")
        assert proposal["status"] == "bestaetigung_noetig"
        assert proposal["frage"] == (
            "Soll ich Ihnen statt eines Fluges einen Bahn-Gutschein nach Frankfurt ausstellen?"
        )
        assert asks_about("bahn-gutschein", proposal["frage"], proposal["frage"])
        assert not self.posts and self.person["status"] == "GESTRANDET"

        # "Ja, bitte."
        assert clear_consent("Ja, bitte.")
        result = await self.api.bestaetigen(proposal["vorschlag_id"], True)
        assert result["status"] == "erfolg"
        assert result["aktion"] == "bahn-gutschein"
        assert result["beleg"] == {"gutscheinId": "B-77"}

        # Check: the system holds exactly one voucher request and P-1005 shows BAHN.
        assert self.posts == [("bahn-gutschein", {"passagierId": "P-1005"})]
        assert self.person["status"] == "BAHN"
        assert (await self.api.passagier())["passagier"]["status"] == "BAHN"

        # A repeated request or a flight on top of the voucher sends nothing more.
        assert (await self.api.vorbereiten("bahn-gutschein"))["status"] == "fehler"
        assert (await self.api.vorbereiten("umbuchung", "F-36"))["status"] == "fehler"
        assert len(self.posts) == 1

    async def test_declined_voucher_changes_nothing(self):
        await self.api.suche("Weber", "Renate")
        await self.api.verifiziere(1990)
        proposal = await self.api.vorbereiten("bahn-gutschein")
        assert not clear_consent("Nein, lieber doch nicht.")
        result = await self.api.bestaetigen(proposal["vorschlag_id"], False)
        assert result["status"] == "abgebrochen"
        assert not self.posts and self.person["status"] == "GESTRANDET"
