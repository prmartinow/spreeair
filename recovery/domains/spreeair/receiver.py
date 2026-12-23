"""Private receiver logic behind an authenticated server. No HTTP listener or real key."""

import json
import re
import secrets
from datetime import datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from spreeair.strike import Conditions

from .competition import Unavailable

BERLIN = ZoneInfo("Europe/Berlin")
PREFIX = "/spreeair/v1/competition/"
FACTS = ("first", "last", "year", "city", "original_flight")
BOUND = (
    "id",
    "vorname",
    "nachname",
    "geburtsjahr",
    "wohnort",
    "ursprungsflug",
    "ziel",
    "aktuellerFlug",
    "status",
    "sonderstatus",
)


def require(ok):
    if not ok:
        raise Unavailable()


def unique(pairs):
    require(len(pairs) == len(dict(pairs)))
    return dict(pairs)


def parse(path, raw):
    require(type(raw) is bytes and 0 < len(raw) <= 1024)
    require(path in {PREFIX + x for x in ("verify", "rules", "alternatives")})
    data = json.loads(raw.decode("utf8"), object_pairs_hook=unique)
    verify = path == PREFIX + "verify"
    require(
        type(data) is dict
        and set(data)
        == {
            "request_id",
            "generation",
            *(("session", *FACTS) if verify else ("capability",)),
        }
    )
    require(all(type(v) is str for k, v in data.items() if k != "generation"))
    require(type(data["generation"]) is int and data["generation"] > 0)
    uid = UUID(data["request_id"])
    require(uid.version == 4 and str(uid) == data["request_id"])
    if verify:
        for field in ("first", "last", "city"):
            require(
                re.fullmatch(r"[^\W\d_]+(?:[ '\u2019-][^\W\d_]+)*", data[field])
                and len(data[field]) <= 60
            )
        require(re.fullmatch(r"(19|20)[0-9]{2}", data["year"]))
        require(re.fullmatch(r"[A-Z]{2,3} ?[0-9]{1,5}", data["original_flight"]))
    return data


def binding(person):
    require(
        person["status"] == "GESTRANDET" and re.fullmatch("[A-Z]{3}", person["ziel"])
    )
    return tuple(person.get(k) for k in BOUND)


class Receiver:
    """Single event loop. Caller supplies trusted admission, never derived from JSON."""

    def __init__(self, reads, now):
        self.reads = reads
        self.now = now
        self.claims = {}
        self.seen = {}

    def release(self, session, generation):
        for pid, (owner, *_) in list(self.claims.items()):
            if owner == (session, generation):
                del self.claims[pid]

    async def receive(self, path, raw, *, session, generation, cutoff, current):
        try:
            return await self._receive(
                path, raw, (session, generation), cutoff, current
            )
        except (
            Unavailable,
            KeyError,
            ValueError,
            TypeError,
            AttributeError,
            RecursionError,
            OverflowError,
        ):
            raise Unavailable() from None

    async def _receive(self, path, raw, owner, cutoff, current):
        data = parse(path, raw)
        clock = self.reads.clock
        now = clock()
        require(
            owner[0]
            and owner[1] == data["generation"]
            and now < cutoff <= now + 300
            and current()
        )
        self.seen = {rid: expiry for rid, expiry in self.seen.items() if expiry > now}
        self.claims = {k: v for k, v in self.claims.items() if v[1] > now}
        rid = data["request_id"]
        require(rid not in self.seen and len(self.seen) < 4096)
        self.seen[rid] = cutoff
        until = min(cutoff, now + 3)

        def valid():
            return current() and clock() < until

        if path == PREFIX + "verify":
            require(data["session"] == owner[0])
            p = await self.reads.match(*(data[k] for k in FACTS), valid)
            pid = p["id"]
            require(
                valid()
                and pid not in self.claims
                and not any(v[0] == owner for v in self.claims.values())
            )
            token = secrets.token_urlsafe(32)
            self.claims[pid] = (owner, cutoff, token, binding(p))
            return {"capability": token}
        matches = [
            pid
            for pid, v in self.claims.items()
            if v[0] == owner and secrets.compare_digest(v[2], data["capability"])
        ]
        require(len(matches) == 1)
        pid = matches[0]
        claim = self.claims[pid]

        def active():
            return valid() and clock() < claim[1] and self.claims.get(pid) is claim

        async def read(path, params=None):
            return await self.reads.get(path, until, active, params)

        async def recheck():
            person = await read("passagiere/" + pid)
            if binding(person) != claim[3]:
                self.release(*owner)
                raise Unavailable()
            return person

        p = await recheck()
        rules = await read("regeln")
        require(rules["version"] == "v3" and rules["regeln"])
        result = {"version": "v3", "hotels_closed": True, "protected_inventory": True}
        if path == PREFIX + "alternatives":
            notices = (await read("lage"))["meldungen"]
            require(isinstance(notices, list) and len(notices) <= 100)
            for notice in notices:
                datetime.fromisoformat(notice["zeit"])
                require(isinstance(notice["text"], str))
            conditions = Conditions(rules, notices)
            dest = p["ziel"]
            rows = (await read("fluege", {"ziel": dest}))["fluege"]
            require(isinstance(rows, list) and len(rows) <= 12)
            flights = {}
            for row in rows:
                fid = row["id"]
                require(
                    row["ziel"] == dest
                    and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", fid)
                    and fid not in flights
                )
                detail = await read("fluege/" + fid)
                require(detail["id"] == fid and detail["ziel"] == dest)
                flights[fid] = detail
            await recheck()
            when = self.now().astimezone(BERLIN)
            options = [project(f, p, conditions, when) for f in flights.values()]
            result["options"] = sorted(
                filter(None, options), key=lambda f: f["departure"]
            )
        require(active())
        return dict(result, checked_at=self.now().isoformat())


def project(f, p, policy, when):
    require(
        f["stat"] in ("CNL", "OK", "DLY")
        and type(f["freiePlaetze"]) is int
        and f["freiePlaetze"] >= 0
    )
    require(re.fullmatch("[A-Z]{2,3} ?[0-9]{1,5}", f["flugNr"]))
    require(re.fullmatch(r"[0-9]{2}:[0-9]{2}", f["abflug"]))
    departure = datetime.strptime(
        f["datum"] + " " + f["abflug"], "%Y-%m-%d %H:%M"
    ).replace(tzinfo=BERLIN)
    require(departure.replace(fold=1).utcoffset() == departure.utcoffset())
    if f["stat"] == "DLY":
        delay = f["verspaetungMin"]
        require(type(delay) is int and 0 <= delay <= 1440)
        departure += timedelta(minutes=delay)
    seats = policy.for_passenger(f, p)["freiePlaetze"]
    if (
        seats <= 0
        or departure <= when
        or (departure.date() - when.date()).days not in (0, 1)
        or policy.route_closed(f["ziel"], departure.date().isoformat())
        or f["flugNr"] in (p["ursprungsflug"], p.get("aktuellerFlug"))
    ):
        return None
    return {
        "id": f["id"],
        "number": f["flugNr"],
        "destination": f["ziel"],
        "departure": departure.isoformat(),
        "status": f["stat"],
        "available": seats,
    }
