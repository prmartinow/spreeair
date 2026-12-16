"""One call against the SpreeAir partner API. Writes require a one-use proposal."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from functools import wraps
import re
import secrets
from unicodedata import normalize
from zoneinfo import ZoneInfo

import httpx


BERLIN = ZoneInfo("Europe/Berlin")
BASE_URL = "https://spreeair-production.up.railway.app/api/v1/"
DESTINATIONS = {
    "CGN": "Köln/Bonn", "DUS": "Düsseldorf", "FRA": "Frankfurt",
    "HAM": "Hamburg", "MUC": "München", "STR": "Stuttgart",
}
DOMESTIC = frozenset(
    "AGB BER BRE BWE CGN DRS DTM DUS ERF FDH FKB FMM FMO FRA GWT HAJ HAM HDF "
    "HHN KSF LBC LEJ MUC NRN NUE PAD RLG SCN STR ZQW".split()
)
ACTIONS = ("umbuchung", "hotel", "bahn-gutschein", "rueckruf")
TRAVEL = {"umbuchung", "bahn-gutschein"}


def _reply(hinweis: str, status: str = "ok", **fields) -> dict:
    return {"status": status, "hinweis": hinweis, **fields}


class _Stop(Exception):
    """Only raise with a safe message for the caller."""


def _tool(method):
    @wraps(method)
    async def run(self, *args, **kwargs):
        # Serialize turns, including two confirmations racing for the same offer.
        async with self._lock:
            try:
                return await method(self, *args, **kwargs)
            except _Stop as exc:
                return _reply(str(exc), "fehler")
            except httpx.HTTPError:
                return _reply("SpreeAir ist gerade nicht erreichbar. Erneut abfragen.", "fehler")
            except (KeyError, ValueError, TypeError):
                return _reply("Unvollständige Angaben. Bitte erneut prüfen.", "fehler")

    return run


def _name(value: str) -> str:
    value = value.strip().casefold().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
    return " ".join(value.split())


def _alternate_spelling(value: str) -> str:
    """One German transliteration fallback for exact-match surname searches."""
    pairs = {"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"}
    if not any(char in value.lower() for char in pairs):
        pairs = {ascii_form: original for original, ascii_form in pairs.items()}

    def replace(match):
        source = match[0]
        target = pairs[source.lower()]
        return target.capitalize() if source[0].isupper() else target

    return re.sub("|".join(pairs), replace, value, flags=re.IGNORECASE)


def _identifier(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", value):
        raise _Stop("Ungültige Kennung. Bitte neu suchen.")
    return value


def _json(response: httpx.Response) -> dict:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _items(data: dict, key: str) -> list:
    rows = data.get(key)
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise _Stop("SpreeAir liefert keine verlässlichen Daten. Bitte erneut abfragen.")
    return rows


@dataclass(frozen=True)
class _Proposal:
    action: str
    body: dict
    question: str
    passenger_state: tuple
    rules: dict
    flight: dict | None


class Partner:
    """Create one instance per conversation and close it when the call ends."""

    def __init__(
        self,
        api_key: str,
        *,
        allow_writes: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
        today: date | None = None,
    ):
        if not api_key.strip():
            raise ValueError("SpreeAir Team-Key fehlt.")
        self._client = httpx.AsyncClient(
            base_url=BASE_URL,
            headers={"X-SpreeAir-Key": api_key.strip()},
            transport=transport,
            timeout=5.0,
            trust_env=False,
        )
        self._writes = allow_writes is True
        self._today = today
        self._lock = asyncio.Lock()
        self._candidates: dict[str, tuple[str, str]] = {}
        self._person: dict | None = None
        self._pending: tuple[str, _Proposal] | None = None
        self._done: dict[str, set[str]] = {}
        self._hold: dict[str, set[str]] = {}

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _fetch(self, path: str, **params) -> tuple[dict, httpx.Headers]:
        response = await self._client.get(path, params=params)
        if response.status_code == 404:
            raise _Stop("Kein passender Eintrag. Bitte Angaben prüfen und neu suchen.")
        data = _json(response)
        if response.status_code != 200 or not data or data.get("fehler") or data.get("error"):
            raise _Stop("Abfrage bei SpreeAir fehlgeschlagen. Keine Bestätigung möglich.")
        return data, response.headers

    async def _get(self, path: str, **params) -> dict:
        data, _ = await self._fetch(path, **params)
        return data

    async def _detail(self, pid: str) -> dict:
        person = await self._get("passagiere/" + _identifier(pid))
        if person.get("id") != pid or not person.get("ziel") or not person.get("status"):
            raise _Stop("Passagierdaten nicht eindeutig. Bitte erneut suchen.")
        return person

    async def _current(self) -> dict:
        if not self._person:
            raise _Stop("Zuerst Namen suchen und die Identität mit dem Geburtsjahr prüfen.")
        current = await self._detail(self._person["id"])
        for key in ("nachname", "vorname", "wohnort", "geburtsjahr", "ziel"):
            if current.get(key) != self._person.get(key):
                self._person = self._pending = None
                raise _Stop("Passagierdaten geändert. Bitte Identität erneut prüfen.")
        return current

    @staticmethod
    def _trip(person: dict) -> dict:
        fields = (
            "ziel", "ursprungsflug", "aktuellerFlug", "status",
            "vielflieger", "sonderstatus", "anschlussInfo",
        )
        return {key: person[key] for key in fields if key in person}

    @_tool
    async def suche(self, nachname: str, vorname: str = "") -> dict:
        self._person = self._pending = None
        self._candidates.clear()
        if not nachname.strip() or not vorname.strip():
            return _reply("Bitte Vor- und Nachnamen erfragen und erneut suchen.", "name_noetig")
        surname = normalize("NFC", nachname.strip())
        given_name = normalize("NFC", vorname.strip())
        requested = (_name(surname), _name(given_name))
        for spelling in dict.fromkeys((surname, _alternate_spelling(surname))):
            data = await self._get("passagiere", nachname=spelling, vorname=given_name)
            self._candidates = {
                _identifier(row["id"]): requested for row in _items(data, "treffer")
                if (_name(row["nachname"]), _name(row["vorname"])) == requested
            }
            if self._candidates:
                break
        if not self._candidates:
            raise _Stop("Kein eindeutiger Namensfund. Bitte Schreibweise erfragen.")
        return _reply("Bitte das Geburtsjahr erfragen und verifizieren.", "geburtsjahr_noetig")

    @_tool
    async def verifiziere(self, geburtsjahr: int, wohnort: str = "") -> dict:
        self._person = self._pending = None
        if not self._candidates:
            raise _Stop("Bitte zuerst nach Vor- und Nachnamen suchen.")
        people = await asyncio.gather(*(self._detail(pid) for pid in self._candidates))
        matches = [
            p for p in people
            if (_name(p["nachname"]), _name(p["vorname"])) == self._candidates[p["id"]]
            and str(p["geburtsjahr"]) == str(geburtsjahr)
            and (not wohnort.strip() or _name(p["wohnort"]) == _name(wohnort))
        ]
        if len(matches) > 1 and not wohnort.strip():
            return _reply("Bitte zusätzlich den Wohnort erfragen.", "wohnort_noetig")
        if len(matches) != 1:
            raise _Stop("Identität nicht eindeutig. Angaben prüfen, keine Passagierdaten nennen.")
        self._person = matches[0]
        return _reply("Identität bestätigt.", passagier=self._trip(self._person))

    @_tool
    async def passagier(self) -> dict:
        person = await self._current()
        outstanding = self._hold.get(person["id"])
        if outstanding:
            return _reply(
                "Vorgang ungeklärt. Nicht erneut absenden. Klärung durch SpreeAir anbieten.",
                "unklar", passagier=self._trip(person), offen=sorted(outstanding),
            )
        return _reply("Aktueller Buchungsstand.", passagier=self._trip(person))

    @_tool
    async def regeln(self) -> dict:
        rules = await self._get("regeln")
        return _reply("Aktuelle Streikregeln.", version=rules["version"], regeln=rules["regeln"])

    @_tool
    async def lage(self) -> dict:
        rows = _items(await self._get("lage"), "meldungen")
        return _reply("Aktuelle Meldungen.", meldungen=sorted(rows, key=lambda x: x["zeit"])[-4:])

    def _clock(self, headers: httpx.Headers) -> datetime | None:
        # Bulletin timestamps describe past events. Only the flight response
        # itself can supply a timezone-aware reference for a departure cutoff.
        try:
            stamp = parsedate_to_datetime(headers.get("date", ""))
        except (ValueError, OverflowError):
            return None
        if not stamp.tzinfo or headers.get("age", "0") != "0":
            return None
        local = stamp.astimezone(BERLIN)
        return None if self._today and local.date() != self._today else local

    def _day(self, clock: datetime | None) -> date:
        return self._today or (clock or datetime.now(BERLIN)).date()

    @staticmethod
    def _flight(row: dict) -> dict:
        keys = ("id", "flugNr", "ziel", "datum", "abflug", "stat", "freiePlaetze")
        flight = {key: row[key] for key in keys}
        _identifier(flight["id"])
        date.fromisoformat(flight["datum"])
        if flight["stat"] not in ("OK", "DLY", "CNL") or type(flight["freiePlaetze"]) is not int:
            raise _Stop("Flugstatus unklar. Verfügbarkeit erneut prüfen.")
        for key in ("zielName", "verspaetungMin", "prioPlaetze"):
            if key in row:
                flight[key] = row[key]
        return flight

    async def _flight_detail(self, fid: str, dest: str) -> tuple[dict, datetime | None]:
        row, headers = await self._fetch("fluege/" + _identifier(fid))
        flight = self._flight(row)
        if flight["id"] != fid or flight["ziel"] != dest:
            raise _Stop("Flug passt nicht zum Reiseziel. Bitte neu suchen.")
        return flight, self._clock(headers)

    @staticmethod
    def _scheduled(flight: dict) -> datetime:
        scheduled = datetime.fromisoformat(f"{flight['datum']}T{flight['abflug']}")
        return scheduled if scheduled.tzinfo else scheduled.replace(tzinfo=BERLIN)

    def _available(self, flight: dict, clock: datetime | None) -> bool:
        day = date.fromisoformat(flight["datum"])
        today = self._day(clock)
        if day not in (today, today + timedelta(days=1)):
            return False
        if flight["stat"] == "CNL" or flight["freiePlaetze"] <= 0:
            return False
        if clock is None or self._scheduled(flight) > clock:
            return True
        if flight["stat"] != "DLY":
            return False
        minutes = flight.get("verspaetungMin")
        if type(minutes) is not int or minutes < 0:
            raise _Stop("Verspätung ungeklärt. Flugdetails erneut prüfen.")
        return self._scheduled(flight) + timedelta(minutes=minutes) > clock

    async def _schedule(self, dest: str) -> tuple[list[dict], datetime | None]:
        data, headers = await self._fetch("fluege", ziel=dest)
        clock = self._clock(headers)
        flights = []
        for row in _items(data, "fluege"):
            flight = self._flight(row)
            if flight["ziel"] != dest:
                continue
            # The list may omit the delay. A late flight can still be boardable.
            if (clock and flight["stat"] == "DLY" and "verspaetungMin" not in flight
                    and flight["datum"] == clock.date().isoformat()
                    and self._scheduled(flight) <= clock and flight["freiePlaetze"] > 0):
                flight, timestamp = await self._flight_detail(flight["id"], dest)
                clock = timestamp or clock
            flights.append(flight)
        flights.sort(key=lambda f: (f["datum"], f["abflug"]))
        return flights, clock

    @_tool
    async def fluege(self) -> dict:
        person = await self._current()
        schedule, clock = await self._schedule(person["ziel"])
        options = [f for f in schedule if self._available(f, clock)]
        return _reply(
            "Freie Flüge, DLY bedeutet verspätet. Noch nichts reserviert."
            if options else "Derzeit kein freier Ersatzflug heute oder morgen.",
            ziel=person["ziel"], fluege=options, heute=self._day(clock).isoformat(),
        )

    @_tool
    async def flug(self, flug_id: str) -> dict:
        person = await self._current()
        flight, clock = await self._flight_detail(flug_id, person["ziel"])
        return _reply("Aktueller Flugstatus.", flug=flight, verfuegbar=self._available(flight, clock))

    def _guard(self, person: dict, action: str) -> None:
        pid = person["id"]
        pending = self._hold.get(pid, set())
        if pending and (action != "rueckruf" or action in pending):
            raise _Stop("Vorgang ungeklärt. Nicht wiederholen. Klärung durch Mitarbeiter anbieten.")
        done = self._done.get(pid, set())
        if action in done or (action in TRAVEL and done & TRAVEL):
            raise _Stop("Für diese Person wurde der Vorgang bereits abgeschlossen.")
        if action == "hotel" and (
            "bahn-gutschein" in done or person["status"] not in ("GESTRANDET", "UMGEBUCHT")
        ):
            raise _Stop("Hotelanspruch unklar. Buchungsstand prüfen.")
        if action in TRAVEL and person["status"] != "GESTRANDET":
            raise _Stop("Reise bereits geändert oder Status unklar. Buchungsstand prüfen.")

    async def _proposal(self, action: str, fid: str, reason: str, summary: str) -> _Proposal:
        if action not in ACTIONS:
            raise _Stop("Aktion unbekannt. Umbuchung, Hotel, Bahn-Gutschein oder Rückruf wählen.")
        person = await self._current()
        self._guard(person, action)
        rules = await self._get("regeln")
        if rules.get("version") != "v1" or not rules.get("regeln"):
            raise _Stop("Regeln geändert. Bitte aktuelle Regeln abfragen und manuell klären.")
        body = {"passagierId": person["id"]}
        dest = person["ziel"]
        flight = None
        if action == "umbuchung":
            flight, clock = await self._flight_detail(fid, dest)
            if not self._available(flight, clock) or person.get("aktuellerFlug") in (flight["flugNr"], fid):
                raise _Stop("Flug nicht mehr verfügbar. Alternativen neu suchen und bestätigen lassen.")
            # A different seat count alone does not change the offer if a seat remains.
            flight.pop("freiePlaetze")
            flight.pop("prioPlaetze", None)
            body["flugId"] = flight["id"]
            delay = ""
            if flight["stat"] == "DLY":
                minutes = flight.get("verspaetungMin")
                delay = f" mit {minutes} Minuten Verspätung" if minutes else " (verspätet)"
            day = date.fromisoformat(flight["datum"]).strftime("%d.%m.%Y")
            question = (
                f"Soll ich Sie kostenlos auf {flight['flugNr']} nach {flight.get('zielName', dest)} "
                f"am {day} um {flight['abflug']} Uhr{delay} umbuchen?"
            )
        elif action == "hotel":
            schedule, clock = await self._schedule(dest)
            today = self._day(clock)
            for option in schedule:
                if option["datum"] != today.isoformat() or option["stat"] == "CNL":
                    continue
                booked = person.get("aktuellerFlug") in (option["flugNr"], option["id"])
                if booked or self._available(option, clock):
                    raise _Stop("Heute ist noch ein Ersatzflug möglich. Kein Hotelanspruch.")
            question = f"Soll ich Ihnen für die Nacht ab dem {today:%d.%m.%Y} ein Hotel buchen?"
        elif action == "bahn-gutschein":
            if dest not in DOMESTIC:
                raise _Stop("Bahn-Gutscheine gibt es nur für Ziele innerhalb Deutschlands.")
            city = DESTINATIONS.get(dest, dest)
            question = f"Soll ich Ihnen statt eines Fluges einen Bahn-Gutschein nach {city} ausstellen?"
        else:
            if not reason.strip() or len(summary.strip()) < 20:
                raise _Stop("Für den Rückruf Grund und Zusammenfassung mit mindestens 20 Zeichen angeben.")
            body.update(grund=reason.strip(), zusammenfassung=summary.strip())
            question = f"Soll ich einen Rückruf durch SpreeAir zum Thema „{body['grund']}“ anfordern?"
        state = (
            person["status"], person.get("aktuellerFlug"),
            person.get("sonderstatus"), person.get("anschlussInfo"),
        )
        return _Proposal(action, body, question, state, rules, flight)

    @_tool
    async def vorbereiten(
        self, aktion: str, flug_id: str = "", grund: str = "", zusammenfassung: str = "",
    ) -> dict:
        self._pending = None
        proposal = await self._proposal(aktion, flug_id, grund, zusammenfassung)
        if not self._writes:
            return _reply("Nur Lesezugriff. Keine Änderung möglich.", "nur_lesen", aktion=aktion)
        token = secrets.token_hex(4)
        self._pending = (token, proposal)
        return _reply(
            "Frage stellen und auf ausdrückliche Zustimmung warten. Noch nichts ausgeführt.",
            "bestaetigung_noetig", aktion=aktion, vorschlag_id=token, frage=proposal.question,
        )

    @_tool
    async def bestaetigen(
        self, vorschlag_id: str, bestaetigt: bool, *,
        still_confirmed: Callable[[], bool] | None = None,
    ) -> dict:
        if not self._writes or not self._pending or self._pending[0] != vorschlag_id:
            raise _Stop("Kein passender offener Vorschlag. Nichts erneut absenden.")
        _, proposal = self._pending
        self._pending = None
        if bestaetigt is not True:
            return _reply("Vorschlag verworfen. Nichts geändert.", "abgebrochen")
        body = proposal.body
        current = await self._proposal(
            proposal.action, body.get("flugId", ""), body.get("grund", ""), body.get("zusammenfassung", "")
        )
        if current != proposal:
            raise _Stop("Angebot oder Regeln geändert. Neu vorbereiten und erneut Zustimmung einholen.")
        # A caller may have interrupted or corrected the request during preflight.
        if still_confirmed is not None:
            try:
                confirmed = still_confirmed() is True
            except Exception:
                confirmed = False
            if not confirmed:
                raise _Stop("Zustimmung nicht mehr sicher. Neu vorbereiten und erneut Zustimmung einholen.")
        return await self._submit(proposal)

    async def _submit(self, proposal: _Proposal) -> dict:
        # There is no documented idempotency key. A lost reply must never cause a retry.
        pid = proposal.body["passagierId"]
        action = proposal.action
        held = self._hold.setdefault(pid, set())
        held.add(action)
        data = {}
        try:
            response = await self._client.post(action, json=proposal.body)
            if 400 <= response.status_code < 500 and response.status_code != 408:
                held.remove(action)
                return _reply(
                    "SpreeAir hat die Anfrage abgelehnt. Buchung und Alternativen erneut prüfen.",
                    "fehler", aktion=action, http_status=response.status_code,
                )
            if 200 <= response.status_code < 300:
                data = _json(response)
        except httpx.HTTPError:
            pass

        # A booking can be verified independently even after a timeout.
        try:
            current = await self._current()
        except (httpx.HTTPError, _Stop, KeyError, ValueError, TypeError):
            current = {}
        receipt = self._receipt(proposal, data, current)
        if not receipt:
            return _reply(
                "Ergebnis ungeklärt. Keinen Erfolg zusagen und nicht erneut absenden. "
                "Klärung durch SpreeAir anbieten.",
                "unklar", aktion=action,
            )
        held.remove(action)
        self._done.setdefault(pid, set()).add(action)
        return _reply("Vorgang bestätigt. Nur die Belegdaten nennen.", "erfolg", aktion=action, beleg=receipt)

    @staticmethod
    def _receipt(proposal: _Proposal, data: dict, current: dict) -> dict:
        pid = proposal.body["passagierId"]
        action = proposal.action
        if data.get("passagierId", pid) != pid:
            return {}
        if proposal.flight:
            flight = proposal.flight
            if (current.get("aktuellerFlug") not in (flight["flugNr"], flight["id"])
                    or current.get("status") != "UMGEBUCHT"):
                return {}
            fields = ("flugNr", "ziel", "datum", "abflug", "stat", "verspaetungMin")
            result = {k: flight[k] for k in fields if k in flight}
            if data.get("status") == "OK" and data.get("neuerFlug") == flight["flugNr"]:
                if data.get("vorgangId"):
                    result["vorgangId"] = data["vorgangId"]
            return result
        if (
            data.get("fehler") or data.get("error") or data.get("erfolg") is False
            or data.get("ok") is False or data.get("success") is False
            or data.get("status", "OK") not in ("OK", "ERSTELLT", "GEBUCHT", "ANGELEGT")
        ):
            return {}
        if action == "hotel":
            keys = ("gutscheinId", "hotel")
        elif action == "bahn-gutschein":
            keys = ("gutscheinId",)
            if data.get("ziel") and data["ziel"] != current.get("ziel"):
                return {}
        else:
            keys = ("rueckrufId",)
        if all(isinstance(data.get(key), str) and data[key].strip() for key in keys):
            return {key: data[key] for key in keys}
        return {}
