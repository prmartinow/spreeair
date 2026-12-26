"""One call against the SpreeAir partner API. Writes require a one-use proposal."""

import asyncio
from collections import defaultdict
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from functools import wraps
from math import ceil
import os
import re
import secrets
from time import monotonic, time
from unicodedata import normalize
from zoneinfo import ZoneInfo

import httpx

from .strike import Conditions


BERLIN = ZoneInfo("Europe/Berlin")
BASE_URL = "https://spreeair-production.up.railway.app/api/v1/"
DESTINATIONS = {
    "CGN": "Köln/Bonn", "DUS": "Düsseldorf", "FRA": "Frankfurt",
    "AMS": "Amsterdam", "CPH": "Kopenhagen", "LIS": "Lissabon",
    "HAM": "Hamburg", "MUC": "München", "STR": "Stuttgart",
}
ENGLISH_CITIES = {
    "CGN": "Cologne/Bonn", "CPH": "Copenhagen", "LIS": "Lisbon", "MUC": "Munich",
}
DOMESTIC = frozenset(
    "AGB BER BRE BWE CGN DRS DTM DUS ERF FDH FKB FMM FMO FRA GWT HAJ HAM HDF "
    "HHN KSF LBC LEJ MUC NRN NUE PAD RLG SCN STR ZQW".split()
)
ACTIONS = ("umbuchung", "hotel", "bahn-gutschein", "rueckruf", "lounge")
TRAVEL = {"umbuchung", "bahn-gutschein"}
RAIL_FINAL = (
    "Der Bahn-Gutschein ersetzt den Flug. Keine weiteren Flüge suchen oder anbieten. "
    "Bei Änderungswunsch Klärung per Rückruf anbieten."
)


def _reply(hinweis: str, status: str = "ok", **fields) -> dict:
    return {"status": status, "hinweis": hinweis, **fields}


class _Stop(Exception):
    """Only raise with a safe message for the caller."""


class _Busy(_Stop):
    """An incomplete read is not a negative match."""


def _tool(method):
    @wraps(method)
    async def run(self, *args, **kwargs):
        # Serialize turns, including two confirmations racing for the same offer.
        async with self._lock:
            try:
                return await method(self, *args, **kwargs)
            except _Busy as exc:
                status = "pruefung_pausiert" if method.__name__ == "verifiziere" else "fehler"
                return _reply(str(exc), status)
            except _Stop as exc:
                return _reply(str(exc), "fehler")
            except httpx.HTTPError:
                return _reply("SpreeAir ist gerade nicht erreichbar. Keine Zusage. Rückruf anbieten.", "fehler")
            except (KeyError, ValueError, TypeError, OverflowError):
                return _reply("Unvollständige Angaben. Bitte erneut prüfen.", "fehler")

    return run


def _name(value: str, *, transliterate: bool = False) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _Stop("Namens- oder Ortsangabe fehlt. Keine Passagierdaten nennen.")
    # Keep ß distinct from ss when binding a passenger ID to its recorded name.
    value = " ".join(normalize("NFC", value).lower().split())
    if transliterate:
        return value.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    return value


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


@dataclass
class _Search:
    key: tuple[str, str]
    stage: int = 0
    checked: set[tuple[str, str]] = field(default_factory=set)
    matches: dict[str, tuple[str, str]] = field(default_factory=dict)


def _restore_umlaut(value: str) -> str:
    # Do not generate combinations of guessed vowels in longer names.
    if _alternate_spelling(value) != value or len(re.findall("[aou]", value, re.I)) != 1:
        return value
    return value.translate(str.maketrans("aouAOU", "äöüÄÖÜ"))


def _spellings(surname: str, given: str):
    """Check all exact/transliterated IDs before trying a missing umlaut on a miss."""
    def variants(value):
        return dict.fromkeys((value, _alternate_spelling(value)))

    def group(last, first):
        return [(s, f) for s in variants(last) for f in variants(first)]

    original = group(surname, given)
    yield original
    # Only after a complete miss. Either field can keep its literal spelling.
    # At most three spellings per field, including the original supplied name.
    last, first = _restore_umlaut(surname), _restore_umlaut(given)
    alternatives = dict.fromkeys(group(last, first) + group(last, given) + group(surname, first))
    if other := [pair for pair in alternatives if pair not in original]:
        yield other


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
    destination: str


class BookingCoordinator:
    """One per airline account in the single live worker. No caller or offer data."""

    def __init__(self):
        self.done: dict[str, set[str]] = {}
        self.hold: dict[str, set[str]] = {}
        self.rejected: set[tuple[str, str, str]] = set()
        self._passengers = defaultdict(asyncio.Lock)
        self._flights = defaultdict(asyncio.Lock)

    @asynccontextmanager
    async def change(self, proposal: _Proposal):
        # Only IDs from validated airline responses. Always take locks in this order.
        async with self._passengers[proposal.body["passagierId"]]:
            if proposal.flight:
                async with self._flights[proposal.flight["id"]]:
                    yield
            else:
                yield


class Partner:
    """Create one instance per conversation and close it when the call ends."""

    def __init__(
        self,
        api_key: str,
        *,
        allow_writes: bool = False,
        coordinator: BookingCoordinator | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        today: date | None = None,
    ):
        if not api_key.strip():
            raise ValueError("SpreeAir Team-Key fehlt.")
        client = httpx.AsyncClient(
            base_url=BASE_URL,
            headers={"X-SpreeAir-Key": api_key.strip()},
            transport=transport,
            timeout=5.0,
            trust_env=False,
        )
        self._init_session(client, allow_writes, coordinator, today)

    @classmethod
    def read_only(cls):
        """Trusted local proxy supplies the credential. Never fall back to the network."""
        return cls._local("/competition/reads.sock", False)

    @classmethod
    def _local(cls, socket, writes):
        # The competition snapshot has its own date. Never change host time, lease
        # deadlines, or the ordinary (non-pilot) partner client's eligibility clock.
        scenario = os.getenv("SPREEAIR_SCENARIO_DATE")
        if scenario not in (None, "2026-12-16"):
            raise ValueError("Unsupported competition date")
        today = date.fromisoformat(scenario) if scenario else None
        partner = cls.__new__(cls)
        client = httpx.AsyncClient(
            base_url="http://localhost/api/v1/",
            headers={"Accept": "application/json", "Connection": "close"},
            transport=httpx.AsyncHTTPTransport(uds=socket, retries=0),
            trust_env=False, follow_redirects=False, timeout=3.0,
        )
        partner._init_session(client, writes, None, today)
        return partner

    def _init_session(self, client, allow_writes, coordinator, today):
        self._client = client
        self._writes = allow_writes is True
        self._today = today
        self._lock = asyncio.Lock()
        self._retry_after = 0.0
        self._paused_search: _Search | None = None
        self._needs_city = False
        self._candidates: dict[str, tuple[str, str]] = {}
        self._person: dict | None = None
        self._pending: tuple[str, _Proposal] | None = None
        self._bookings = coordinator or BookingCoordinator()
        self.on_pending: Callable[[str], None] | None = None
        self.on_processing: Callable[[], Awaitable[None]] | None = None
        self.deadline = float("inf")
        self._disconnected = False
        self._poll_window: asyncio.Timeout | None = None

    def disconnect(self) -> None:
        self._disconnected = True
        # Interrupt an in-flight read as well as a sleep, without cancelling the POST.
        if self._poll_window and not self._poll_window.expired():
            self._poll_window.reschedule(asyncio.get_running_loop().time())

    def _active(self) -> bool:
        return not self._disconnected and monotonic() < self.deadline

    async def aclose(self) -> None:
        self.disconnect()
        await self._client.aclose()

    def _backoff(self, response: httpx.Response) -> str:
        value = response.headers.get("Retry-After", "").strip()
        seconds = 5
        if value.isascii() and value.isdigit():
            # Bound malformed headers far beyond the lifetime of a call.
            seconds = max(1, int(value.lstrip("0")[:9] or "0"))
        elif value:
            try:
                retry = parsedate_to_datetime(value)
                if retry.tzinfo:
                    seconds = max(1, ceil(retry.timestamp() - time()))
            except (TypeError, ValueError, OverflowError, OSError):
                pass
        now = monotonic()
        self._retry_after = max(self._retry_after, now + seconds)
        seconds = ceil(self._retry_after - now)
        return f"SpreeAir ist ausgelastet. Mindestens {seconds} Sekunden warten. Nicht automatisch wiederholen."

    async def _fetch(self, path: str, **params) -> tuple[dict, httpx.Headers]:
        remaining = ceil(self._retry_after - monotonic())
        if remaining > 0:
            raise _Busy(f"SpreeAir ist ausgelastet. Noch {remaining} Sekunden warten. Nicht erneut senden.")
        response = await self._client.get(path, params=params)
        if response.status_code == 429 or (response.status_code == 503 and "Retry-After" in response.headers):
            raise _Busy(self._backoff(response))
        if "Retry-After" in response.headers and response.status_code == 200:
            self._backoff(response)
        if response.status_code == 404:
            raise _Stop("Kein passender Eintrag. Bitte Angaben prüfen und neu suchen.")
        data = _json(response)
        if response.status_code != 200 or not data or data.get("fehler") or data.get("error"):
            raise _Stop("Die Abfrage ist fehlgeschlagen. Keine Zusage. Rückruf anbieten.")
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
            raise _Stop("Zuerst Vor- und Nachnamen suchen und das Geburtsjahr prüfen.")
        current = await self._detail(self._person["id"])
        for key in ("nachname", "vorname", "wohnort", "geburtsjahr", "ziel", "ursprungsflug"):
            if current.get(key) != self._person.get(key):
                self._person = self._pending = None
                self._candidates.clear()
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
        self._needs_city = False
        previous, self._paused_search = self._paused_search, None
        surname, given = (" ".join(normalize("NFC", part).split()) for part in (nachname, vorname))
        if not surname or not given:
            return _reply("Bitte Vor- und Nachnamen getrennt erfragen.", "name_noetig")

        # A partial lookup may continue only for the same supplied names in this call.
        # It never authorizes verification, even if the exact spelling already matched.
        key = (surname, given)
        search = previous if previous and previous.key == key else _Search(key)
        try:
            for index, spellings in enumerate(_spellings(surname, given)):
                if index < search.stage:
                    continue
                search.stage = index
                allowed = {(_name(last), _name(first)) for last, first in spellings}
                for last, first in spellings:
                    if (last, first) in search.checked:
                        continue
                    data = await self._get("passagiere", vorname=first, nachname=last)
                    for row in _items(data, "treffer"):
                        recorded = (_name(row["nachname"]), _name(row["vorname"]))
                        if recorded not in allowed:
                            continue
                        pid = _identifier(row["id"])
                        if search.matches.setdefault(pid, recorded) != recorded:
                            raise _Stop("Widersprüchliche Passagierdaten. Bitte erneut suchen.")
                    search.checked.add((last, first))
                if search.matches:
                    self._candidates = search.matches
                    self._needs_city = index > 0
                    return _reply("Bitte das Geburtsjahr erfragen und verifizieren.", "geburtsjahr_noetig")
        except _Busy as exc:
            self._paused_search = search
            return _reply(str(exc) + " Suche nur auf Wunsch mit denselben Namen fortsetzen.",
                          "suche_pausiert")
        except (httpx.HTTPError, _Stop, KeyError, TypeError, ValueError):
            return _reply("Namenssuche derzeit nicht verfügbar. Kein Suchergebnis ableiten. "
                          "Keine Daten nennen. Service anbieten.", "fehler")
        return _reply(
            "Keine Übereinstimmung. Vor- und Nachnamen getrennt und in der Schreibweise der "
            "Buchung erfragen. Bei Umlauten geht auch ae, oe oder ue. Keine Namen vorschlagen.",
            "name_pruefen",
        )

    @_tool
    async def verifiziere(
        self, geburtsjahr: int, wohnort: str = "", ursprungsflug: str = "",
    ) -> dict:
        self._person = self._pending = None
        if self._paused_search:
            return _reply("Namenssuche noch nicht abgeschlossen. Nach der Wartezeit nur auf Wunsch "
                          "dieselbe Suche fortsetzen.", "suche_pausiert")
        if not self._candidates:
            raise _Stop("Bitte zuerst nach Vor- und Nachnamen suchen.")
        if not re.fullmatch(r"[0-9]{4}", str(geburtsjahr)):
            raise _Stop("Bitte das vierstellige Geburtsjahr erfragen.")
        people = await asyncio.gather(*(self._detail(pid) for pid in self._candidates))
        for person in people:
            recorded = (_name(person["nachname"]), _name(person["vorname"]))
            if not re.fullmatch(r"[0-9]{4}", str(person.get("geburtsjahr"))):
                raise _Stop("Passagierdaten unvollständig. Keine Passagierdaten nennen.")
            if recorded != self._candidates[person["id"]]:
                self._candidates.clear()
                raise _Stop("Passagierdaten geändert. Bitte erneut suchen.")

        matches = [p for p in people if str(p["geburtsjahr"]) == str(geburtsjahr)]
        if matches and (self._needs_city or len(matches) > 1) and not wohnort.strip():
            return _reply("Bitte zusätzlich den Wohnort erfragen.", "wohnort_noetig")
        if wohnort.strip():
            city = _name(wohnort, transliterate=True)
            matches = [p for p in matches if _name(p["wohnort"], transliterate=True) == city]
        if len(matches) > 1 and not ursprungsflug.strip():
            return _reply(
                "Bitte die ursprünglich gebuchte Flugnummer erfragen.", "ursprungsflug_noetig",
            )
        if ursprungsflug.strip():
            def flight_number(value: str) -> str:
                if not isinstance(value, str) or not re.search(r"[0-9]", value):
                    raise _Stop("Ursprüngliche Flugnummer unklar. Keine Passagierdaten nennen.")
                return re.sub(r"[\s-]", "", value).upper()

            original = flight_number(ursprungsflug)
            matches = [p for p in matches if flight_number(p["ursprungsflug"]) == original]
        if len(matches) > 1:
            raise _Stop("Keine eindeutige Zuordnung. Ohne Auskunft oder Änderung an den Service verweisen.")
        if not matches:
            raise _Stop("Identität nicht eindeutig. Angaben prüfen, keine Passagierdaten nennen.")
        self._person = matches[0]
        return _reply("Identität bestätigt.", passagier=self._trip(self._person))

    @_tool
    async def passagier(self) -> dict:
        person = await self._current()
        outstanding = self._bookings.hold.get(person["id"])
        if outstanding:
            return _reply(
                "Vorgang ungeklärt. Nicht erneut absenden. Klärung durch SpreeAir anbieten.",
                "unklar", passagier=self._trip(person), offen=sorted(outstanding),
            )
        if reason := self._travel_block(person):
            return _reply(reason, passagier=self._trip(person))
        conditions = await self._conditions()
        guidance = conditions.guidance(person, self._day(None))
        return _reply(("Aktueller Buchungsstand. " + guidance).strip(), passagier=self._trip(person),
                      regelversion=conditions.rules["version"])

    @_tool
    async def regeln(self) -> dict:
        rules = await self._get("regeln")
        return _reply("Aktuelle Streikregeln.", version=rules["version"], regeln=rules["regeln"])

    async def _notices(self) -> list[dict]:
        rows = _items(await self._get("lage"), "meldungen")
        if any(not isinstance(row.get(k), str) for row in rows for k in ("zeit", "text")):
            raise _Stop("Meldungen unvollständig. Keine Zusage machen.")
        return sorted(rows, key=lambda x: x["zeit"])

    async def _conditions(self) -> Conditions:
        rules, notices = await asyncio.gather(self._get("regeln"), self._notices())
        if rules.get("version") not in {"v1", "v3"} or not rules.get("regeln"):
            raise _Stop("Regeln geändert. Änderungen gesperrt, keine Zusage. Rückruf durch SpreeAir anbieten.")
        return Conditions(rules, notices)

    @_tool
    async def lage(self) -> dict:
        return _reply("Aktuelle Meldungen.", meldungen=(await self._notices())[-6:])

    def _clock(self, headers: httpx.Headers) -> datetime:
        # In production the service clock is a floor, even if a proxy omits,
        # caches or replays Date. A pinned simulation day starts at midnight.
        now = (datetime.combine(self._today, datetime.min.time(), BERLIN)
               if self._today else datetime.now(BERLIN))
        try:
            stamp = parsedate_to_datetime(headers.get("date", ""))
        except (ValueError, OverflowError):
            return now
        if not stamp.tzinfo or headers.get("age", "0") != "0":
            return now
        local = stamp.astimezone(BERLIN)
        if self._today and local.date() != self._today:
            return now
        return max(now, local)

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
        flight.setdefault("zielName", DESTINATIONS.get(flight["ziel"], flight["ziel"]))
        return flight

    async def _flight_detail(self, fid: str, dest: str) -> tuple[dict, datetime]:
        row, headers = await self._fetch("fluege/" + _identifier(fid))
        flight = self._flight(row)
        if flight["id"] != fid or flight["ziel"] != dest:
            raise _Stop("Flug passt nicht zum Reiseziel. Bitte neu suchen.")
        return flight, self._clock(headers)

    @staticmethod
    def _scheduled(flight: dict) -> datetime:
        scheduled = datetime.fromisoformat(f"{flight['datum']}T{flight['abflug']}")
        return scheduled if scheduled.tzinfo else scheduled.replace(tzinfo=BERLIN)

    @classmethod
    def _departure(cls, flight: dict) -> datetime:
        minutes = flight.get("verspaetungMin") if flight["stat"] == "DLY" else 0
        if type(minutes) is not int or minutes < 0:
            raise _Stop("Verspätung ungeklärt. Flugdetails erneut prüfen.")
        return (cls._scheduled(flight) + timedelta(minutes=minutes)).astimezone(BERLIN)

    def _available(self, flight: dict, clock: datetime) -> bool:
        if flight["stat"] == "CNL" or flight["freiePlaetze"] <= 0:
            return False
        departure = self._departure(flight)
        return (departure > clock and
                departure.date() in (self._day(clock), self._day(clock) + timedelta(days=1)))

    @classmethod
    def _display(cls, flight: dict) -> dict:
        if flight["stat"] == "CNL":
            return flight
        departure = cls._departure(flight)
        return {**flight, "voraussichtlich": departure.strftime("%d.%m.%Y %H:%M")}

    async def _schedule(self, person: dict, conditions: Conditions) -> tuple[list[dict], datetime]:
        dest = person["ziel"]
        data, headers = await self._fetch("fluege", ziel=dest)
        clock = self._clock(headers)
        flights = []
        checks = []
        for row in _items(data, "fluege"):
            flight = self._flight(row)
            if flight["ziel"] != dest:
                continue
            today = self._day(clock)
            if (flight["stat"] == "CNL" or date.fromisoformat(flight["datum"]) not in
                    (today, today + timedelta(days=1)) or conditions.route_closed(dest, flight["datum"])):
                continue
            # The list omits protected inventory and may omit the duration of a delay.
            needs_details = ((conditions.priority_seats and "prioPlaetze" not in flight)
                             or (flight["stat"] == "DLY" and "verspaetungMin" not in flight))
            if needs_details and flight["freiePlaetze"] > 0:
                if flight["stat"] == "OK" and not self._available(flight, clock):
                    continue
                checks.append(flight["id"])
            else:
                flights.append(conditions.for_passenger(flight, person))
        # Bound simultaneous requests while keeping short voice turns.
        for offset in range(0, len(checks), 3):
            details = await asyncio.gather(*(
                self._flight_detail(fid, dest) for fid in checks[offset:offset + 3]
            ))
            for flight, timestamp in details:
                if timestamp > clock:
                    clock = timestamp
                flights.append(conditions.for_passenger(flight, person))
        return flights, clock

    def _travel_block(self, person: dict) -> str:
        # Apply the same eligibility to recommendations and to submission.
        # The shared receipt covers stale reads, the record covers a new worker.
        pid = person["id"]
        done = self._bookings.done.get(pid, set())
        if self._bookings.hold.get(pid):
            return "Vorgang ungeklärt. Keine neue Reise anbieten. Klärung durch Mitarbeiter anbieten."
        if person["status"] == "BAHN" or "bahn-gutschein" in done:
            return RAIL_FINAL
        if person["status"] != "GESTRANDET" or "umbuchung" in done:
            return "Reise bereits geändert oder Status unklar. Keine neue Reise anbieten. Rückruf anbieten."
        return ""

    @_tool
    async def fluege(self) -> dict:
        person = await self._current()
        if reason := self._travel_block(person):
            return _reply(reason, ziel=person["ziel"], fluege=[])
        conditions = await self._conditions()
        schedule, clock = await self._schedule(person, conditions)
        options = sorted((
            f for f in schedule if self._available(f, clock)
            and (person["id"], "umbuchung", f["id"]) not in self._bookings.rejected
        ), key=self._departure)
        if not self._writes and self._trip(await self._current()) != self._trip(person):
            raise _Stop("Buchungsstand geändert. Bitte neu prüfen.")
        today = self._day(clock)
        fallback = conditions.fallback(
            person["ziel"], today_available=any(self._departure(f).date() == today for f in options),
            any_available=bool(options),
        )
        hint = ("Für diesen Gast buchbare Plätze, Vorrang bereits berücksichtigt. Noch nichts reserviert."
                if options else "Derzeit kein freier Ersatzflug heute oder morgen.")
        return _reply(
            " ".join(filter(None, (hint, conditions.guidance(person, today), fallback))),
            ziel=person["ziel"], fluege=[self._display(f) for f in options], heute=today.isoformat(),
            regelversion=conditions.rules["version"],
        )

    @_tool
    async def flug(self, flug_id: str) -> dict:
        person = await self._current()
        reason = self._travel_block(person)
        if reason and person["status"] != "UMGEBUCHT":
            return _reply(reason, verfuegbar=False)
        conditions = await self._conditions()
        raw, clock = await self._flight_detail(flug_id, person["ziel"])
        flight = conditions.for_passenger(raw, person)
        if reason:
            if person.get("aktuellerFlug") in (flight["id"], flight["flugNr"]):
                return _reply("Nur Status des gebuchten Fluges.", flug=self._display(flight), verfuegbar=False)
            return _reply(reason, verfuegbar=False)
        return _reply(
            ("Flugstatus für diesen Gast. " + conditions.guidance(person, self._day(clock))).strip(),
            flug=self._display(flight),
            verfuegbar=(self._available(flight, clock) and
                        (person["id"], "umbuchung", flight["id"]) not in self._bookings.rejected),
        )

    def _guard(self, person: dict, action: str) -> None:
        pid = person["id"]
        pending = self._bookings.hold.get(pid, set())
        if pending and (action != "rueckruf" or action in pending):
            raise _Stop("Vorgang ungeklärt. Nicht wiederholen. Klärung durch Mitarbeiter anbieten.")
        done = self._bookings.done.get(pid, set())
        if action in TRAVEL and (reason := self._travel_block(person)):
            raise _Stop(reason)
        if action in done:
            raise _Stop("Für diese Person wurde der Vorgang bereits abgeschlossen.")
        if action == "hotel" and (
            "bahn-gutschein" in done or person["status"] not in ("GESTRANDET", "UMGEBUCHT")
        ):
            raise _Stop("Hotelanspruch unklar. Buchungsstand prüfen.")

    async def _proposal(self, action: str, fid: str, reason: str, summary: str) -> _Proposal:
        if action not in ACTIONS:
            raise _Stop("Unbekannte Leistung. Bitte aktuelle Regeln abfragen.")
        person = await self._current()
        self._guard(person, action)
        if (person["id"], action, fid if action == "umbuchung" else "") in self._bookings.rejected:
            raise _Stop("Diese Anfrage wurde abgelehnt. Nicht wiederholen. "
                        "Andere Option oder Klärung durch Mitarbeiter anbieten.")
        # A verified, confirmed callback is the fallback when rules change. It never
        # depends on the rule version or bulletins. Travel rules exist only for known versions.
        conditions, rules = None, {}
        if action != "rueckruf":
            conditions = await self._conditions()
            rules = conditions.rules
        body = {"passagierId": person["id"]}
        dest = person["ziel"]
        flight = None
        alternatives = ()
        if action == "umbuchung":
            raw, clock = await self._flight_detail(fid, dest)
            flight = conditions.for_passenger(raw, person)
            if not self._available(flight, clock) or person.get("aktuellerFlug") in (flight["flugNr"], fid):
                if flight["stat"] == "CNL":
                    reason = "Der Flug wurde annulliert."
                elif flight["freiePlaetze"] <= 0:
                    reason = "Der Platz ist nicht mehr verfügbar."
                else:
                    reason = "Dieser Flug ist nicht mehr buchbar."
                raise _Stop(reason + " Alternativen neu suchen und erneut bestätigen lassen.")
            # A different seat count alone does not change the offer if a seat remains.
            flight.pop("freiePlaetze")
            flight.pop("prioPlaetze", None)
            body["flugId"] = flight["id"]
            delay = ""
            if flight["stat"] == "DLY":
                minutes = flight.get("verspaetungMin")
                delay = f" mit {minutes} Minuten Verspätung" if minutes else " (verspätet)"
            departure = self._departure(flight)
            question = (
                f"Soll ich Sie kostenlos auf Flug {flight['flugNr']} nach {flight['zielName']} "
                f"am {departure:%d.%m.%Y} um {departure:%H:%M} Uhr{delay} umbuchen?"
            )
        elif action == "hotel":
            if conditions.hotels_closed:
                rail = " oder Bahn-Gutschein" if dest in DOMESTIC else ""
                raise _Stop(f"Alle Hotels ausgebucht. Flug morgen früh{rail} anbieten. "
                            "Bei weiterem Hotelbedarf Rückruf anbieten.")
            schedule, clock = await self._schedule(person, conditions)
            today = self._day(clock)
            for option in schedule:
                if option["stat"] == "CNL":
                    continue
                booked = person.get("aktuellerFlug") in (option["flugNr"], option["id"])
                if not booked and not self._available(option, clock):
                    continue
                if self._departure(option).date() == today:
                    raise _Stop("Heute ist noch ein Ersatzflug möglich. Kein Hotelanspruch.")
            question = f"Soll ich Ihnen für die Nacht ab dem {today:%d.%m.%Y} ein Hotel buchen?"
        elif action == "lounge":
            if rules["version"] != "v3" or person.get("vielflieger") != "GOLD":
                raise _Stop("Kein bestätigter Anspruch auf Lounge-Zugang. GOLD-Status erforderlich.")
            question = "Soll ich Ihnen als GOLD-Gast einen Lounge-Zugang am BER ausstellen?"
        elif action == "bahn-gutschein":
            if dest not in DOMESTIC:
                raise _Stop("Bahn-Gutscheine gibt es nur für Ziele innerhalb Deutschlands.")
            # A voucher replaces the flight choice. Re-confirm if that choice changed.
            schedule, clock = await self._schedule(person, conditions)
            alternatives = tuple(sorted(
                (f["id"], f["stat"], self._departure(f))
                for f in schedule if self._available(f, clock)
            ))
            city = DESTINATIONS.get(dest, dest)
            question = f"Soll ich Ihnen statt eines Fluges einen Bahn-Gutschein nach {city} ausstellen?"
        else:
            if not reason.strip() or len(summary.strip()) < 20:
                raise _Stop("Für den Rückruf Grund und Zusammenfassung mit mindestens 20 Zeichen angeben.")
            if re.search(r"@|(?:\d[ ()+-]*){8,}|(?:^|\n)\s*(?:user|assistant|caller|gast|agent):",
                         reason + "\n" + summary, re.IGNORECASE):
                raise _Stop("Nur den Sachverhalt zusammenfassen. Keine Kontaktdaten oder Dialoge.")
            summary = " ".join(summary.split())
            warning = "Buchungsstand vor erneutem Versuch prüfen."
            if self._bookings.hold.get(person["id"], set()) & TRAVEL and warning not in summary:
                summary += " " + warning
            body.update(grund=" ".join(reason.split()), zusammenfassung=summary)
            question = "Soll ich für Sie einen Rückruf durch SpreeAir anfordern?"
        state = (
            person["status"], person.get("aktuellerFlug"),
            person.get("sonderstatus"), person.get("anschlussInfo"), person.get("vielflieger"),
            bool(conditions and conditions.connection_affected(person, self._day(None))), alternatives,
        )
        return _Proposal(action, body, question, state, rules, flight, dest)

    @classmethod
    def _english_question(cls, proposal: _Proposal) -> str:
        code = proposal.destination
        flight = proposal.flight
        if flight:
            city = ENGLISH_CITIES.get(code, flight["zielName"])
            departure = cls._departure(flight)
            delay = ""
            if flight["stat"] == "DLY":
                minutes = flight.get("verspaetungMin")
                delay = f", delayed by {minutes} minutes" if minutes else " (delayed)"
            return (
                f"Shall I rebook you free of charge on flight {flight['flugNr']} to {city} "
                f"on {departure.day} {departure:%B %Y} at {departure:%H:%M}{delay}?"
            )
        city = ENGLISH_CITIES.get(code, DESTINATIONS.get(code, code))
        return f"Shall I issue a train voucher to {city} instead of a flight?"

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
        questions = {"frage": proposal.question}
        if aktion in TRAVEL:
            questions["frage_en"] = self._english_question(proposal)
        elif aktion == "rueckruf":
            questions["frage_en"] = "Shall I request a callback from SpreeAir for you?"
        return _reply(
            "Nur die eine passende Frage wortgetreu stellen und auf Zustimmung warten. Noch nichts ausgeführt.",
            "bestaetigung_noetig", aktion=aktion, vorschlag_id=token, **questions,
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
        # Recheck inside the lock. A competing call may have taken the last seat.
        async with self._bookings.change(proposal):
            if not self._active():
                raise _Stop("Gespräch beendet. Nichts absenden.")
            return await self._commit(proposal, still_confirmed)

    async def _commit(self, proposal: _Proposal, still_confirmed: Callable[[], bool] | None) -> dict:
        body = proposal.body
        current = await self._proposal(
            proposal.action, body.get("flugId", ""), body.get("grund", ""), body.get("zusammenfassung", "")
        )
        if current != proposal:
            why = ("Die Streikregeln haben sich geändert." if current.rules != proposal.rules else
                   "Das Angebot oder die verfügbaren Flüge haben sich geändert.")
            raise _Stop(why + " Neu prüfen, vorbereiten und erneut Zustimmung einholen.")
        # A caller may have interrupted or corrected the request during preflight.
        if still_confirmed is not None:
            try:
                confirmed = still_confirmed() is True
            except Exception:
                confirmed = False
            if not confirmed:
                raise _Stop("Zustimmung nicht mehr sicher. Neu vorbereiten und erneut Zustimmung einholen.")
        if not self._active():
            raise _Stop("Gespräch beendet. Nichts absenden.")
        return await self._submit(proposal)

    async def _submit(self, proposal: _Proposal) -> dict:
        # There is no documented idempotency key. A lost reply must never cause a retry.
        pid = proposal.body["passagierId"]
        action = proposal.action
        held = self._bookings.hold.setdefault(pid, set())
        held.add(action)
        data = {}
        pending = False
        try:
            response = await self._client.post(action, json=proposal.body)
            if 400 <= response.status_code < 500 and response.status_code != 408:
                held.remove(action)
                # A conflict rejects this offer. Access and validation errors do
                # not establish that the choice is unavailable to other callers.
                if response.status_code == 409:
                    self._bookings.rejected.add((pid, action, proposal.body.get("flugId", "")))
                if action == "rueckruf":
                    delay = self._backoff(response) if response.status_code == 429 else ""
                    return _reply("Rückruf abgelehnt. Keine Zusage, nicht erneut senden. " + delay,
                                  "fehler", aktion=action, http_status=response.status_code)
                return _reply(
                    self._backoff(response) if response.status_code == 429 else
                    "SpreeAir hat die Anfrage abgelehnt. Buchungsstand prüfen. "
                    "Andere Option oder Rückruf anbieten, neu bestätigen lassen. Nicht wiederholen.",
                    "fehler", aktion=action, http_status=response.status_code,
                )
            if response.status_code in (200, 201, 202):
                ack = _json(response)
                if self._matches(proposal, ack):
                    if ack.get("status") == "PENDING" and self._reference(ack.get("vorgangId")):
                        if self.on_pending:
                            self.on_pending(ack["vorgangId"])
                        pending = True
                        data = ack
                        if "Retry-After" in response.headers:
                            self._backoff(response)
                    elif response.status_code == 200 or (not proposal.flight and response.status_code == 201):
                        data = ack
        except httpx.HTTPError:
            pass

        if pending:
            receipt = await self._resolve_pending(proposal, data)
            if not receipt and action != "rueckruf":
                return _reply(
                    "SpreeAir hat die Anfrage angenommen. Die Bestätigung steht noch aus. "
                    "Klärung durch Mitarbeiter per Rückruf anbieten. Nicht erneut bestätigen "
                    "lassen oder erneut senden.",
                    "unklar", aktion=action, in_bearbeitung=True,
                )
        else:
            # A lost or invalid acknowledgement cannot be proved by a changed itinerary alone.
            try:
                current = await self._current() if self._active() else {}
            except (httpx.HTTPError, _Stop, KeyError, ValueError, TypeError):
                current = {}
            receipt = self._receipt(proposal, data, current)
        if not receipt:
            if action == "rueckruf":
                return _reply("Rückruf nicht bestätigt. Keine Zusage, nicht erneut senden.",
                              "unklar", aktion=action, in_bearbeitung=pending)
            return _reply(
                "Ergebnis ungeklärt. Keinen Erfolg zusagen und nicht erneut absenden. "
                "Buchungsstand durch Mitarbeiter prüfen lassen. Rückruf anbieten.",
                "unklar", aktion=action,
            )
        held.remove(action)
        self._bookings.done.setdefault(pid, set()).add(action)
        hint = "Vorgang bestätigt. Nur die Belegdaten nennen."
        if action == "rueckruf":
            hint = "Rückruf angefordert. Keine Uhrzeit oder sofortige Verbindung versprechen."
        if action == "bahn-gutschein":
            hint += " " + RAIL_FINAL
        return _reply(hint, "erfolg", aktion=action, beleg=receipt)

    @staticmethod
    def _reference(value) -> bool:
        return isinstance(value, str) and bool(value.strip())

    @staticmethod
    def _matches(proposal: _Proposal, data: dict) -> bool:
        """A missing optional echo is allowed. A contradictory one invalidates the response."""
        if (data.get("fehler") or data.get("error")
                or any(data.get(key) is False for key in ("erfolg", "ok", "success"))
                or data.get("vorgangStatus") not in (None, "OK", "PENDING")
                or data.get("aktion", proposal.action) != proposal.action):
            return False
        for key in ("passagierId", "flugId"):
            if key in data and data[key] != proposal.body.get(key):
                return False
        if "neuerFlug" in data and (
            not proposal.flight or data["neuerFlug"] != proposal.flight["flugNr"]
        ):
            return False
        code = proposal.destination
        return "ziel" not in data or (
            isinstance(data["ziel"], str) and data["ziel"].strip().casefold() in
            {code.casefold(), DESTINATIONS.get(code, code).casefold()}
        )

    async def _wait(self, seconds: float) -> None:
        await asyncio.sleep(seconds)

    async def _resolve_pending(self, proposal: _Proposal, ack: dict) -> dict:
        # Keep the shared hold and passenger lock until proof or the end of this window.
        stop = min(self.deadline, monotonic() + 25)
        if not self._active():
            return {}
        try:
            async with asyncio.timeout(max(0, stop - monotonic())) as window:
                self._poll_window = window
                if self.on_processing is not None:
                    try:
                        async with asyncio.timeout(2):
                            await self.on_processing()
                    except Exception:
                        # Failure to play the notice must not change the transaction.
                        pass
                if proposal.action in TRAVEL:
                    return await self._poll_passenger(proposal, ack, stop)
                # No passenger field proves a callback or other ancillary service.
        except (TimeoutError, _Stop, KeyError, ValueError, TypeError):
            pass
        finally:
            self._poll_window = None
        return {}

    async def _poll_passenger(self, proposal: _Proposal, ack: dict, stop: float) -> dict:
        person = self._person
        if not person or person["id"] != proposal.body["passagierId"]:
            return {}
        next_read = monotonic()
        while self._active() and self._person is person:
            now = monotonic()
            if now >= stop:
                break
            due = min(stop, max(next_read, self._retry_after))
            if due > now:
                await self._wait(due - now)
                continue
            try:
                current = await self._current()
            except (_Busy, httpx.HTTPError):
                next_read = monotonic() + 3
                continue
            if not self._active() or self._person is not person or monotonic() >= stop:
                break
            if (not self._matches(proposal, current)
                    or current.get("vorgangId", ack["vorgangId"]) != ack["vorgangId"]):
                break
            next_read = monotonic() + 3
            if current.get("vorgangStatus") == "PENDING" or current["status"] in ("GESTRANDET", "PENDING"):
                continue
            if proposal.flight:
                return self._flight_receipt(proposal.flight, current)
            if current["status"] != "BAHN":
                break
            code = current.get("gutscheinId", ack.get("gutscheinId"))
            if self._reference(code):
                if ack.get("gutscheinId", code) != code or code in (ack["vorgangId"], person["id"]):
                    break
                return {"gutscheinId": code}
        return {}

    @staticmethod
    def _flight_receipt(flight: dict, current: dict) -> dict:
        if (current.get("status") != "UMGEBUCHT"
                or current.get("aktuellerFlug") not in (flight["flugNr"], flight["id"])):
            return {}
        fields = ("flugNr", "ziel", "zielName", "datum", "abflug", "stat", "verspaetungMin")
        return Partner._display({k: flight[k] for k in fields if k in flight})

    @staticmethod
    def _receipt(proposal: _Proposal, data: dict, current: dict) -> dict:
        pid = proposal.body["passagierId"]
        action = proposal.action
        if data.get("status", "OK") not in ("OK", "ERSTELLT", "GEBUCHT", "ANGELEGT"):
            return {}
        if proposal.flight:
            if (data.get("passagierId") != pid or data.get("status") != "OK"
                    or data.get("neuerFlug") != proposal.flight["flugNr"]
                    or current.get("vorgangStatus") == "PENDING"
                    or not Partner._matches(proposal, current)
                    or ("vorgangId" in data and current.get("vorgangId", data["vorgangId"]) != data["vorgangId"])):
                return {}
            result = Partner._flight_receipt(proposal.flight, current)
            if not result:
                return {}
            if data.get("vorgangId"):
                result["vorgangId"] = data["vorgangId"]
            return result
        if action == "lounge":
            # Observed live, undocumented: {"gutscheinId": "L-7", "lounge": "SpreeAir Lounge am BER",
            # "passagierId": ...}. The passenger record does not change, so the code is the only evidence.
            code = data.get("gutscheinId")
            if not (isinstance(code, str) and code.strip()):
                return {}
            receipt = {"gutscheinId": code}
            if isinstance(data.get("lounge"), str) and data["lounge"].strip():
                receipt["lounge"] = data["lounge"]
            return receipt
        if action == "hotel":
            keys = ("gutscheinId", "hotel")
        elif action == "bahn-gutschein":
            keys = ("gutscheinId",)
        else:
            keys = ("rueckrufId",)
        if all(isinstance(data.get(key), str) and data[key].strip() for key in keys):
            return {key: data[key] for key in keys}
        return {}
