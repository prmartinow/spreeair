"""Apply the current strike policy to a verified passenger, not a cached offer."""
from dataclasses import dataclass
from datetime import date
import re


@dataclass(frozen=True)
class Conditions:
    rules: dict
    notices: list[dict]

    @property
    def priority_seats(self) -> bool:
        return self.rules["version"] == "v3"

    @property
    def hotels_closed(self) -> bool:
        return self.rules["version"] == "v3" or any(
            "keine hotelbuchungen mehr" in notice["text"].casefold()
            for notice in self.notices
        )

    def route_closed(self, destination: str, day: str) -> bool:
        # "Heute" refers to the Berlin date of the bulletin, even after midnight.
        for notice in self.notices:
            if notice["zeit"][:10] != day:
                continue
            cancelled = re.search(
                r"\bAlle Flüge nach ([A-Z]{3}) heute annulliert\b", notice["text"], re.I
            )
            if cancelled and cancelled[1].upper() == destination:
                return True
        return False

    def connection_affected(self, person: dict, today: date) -> bool:
        if not (person.get("anschlussInfo") or person.get("sonderstatus") == "ANSCHLUSS"):
            return False
        return self.route_closed("FRA", today.isoformat()) and (
            person["ziel"] == "FRA"
            or bool(re.search(r"\b(?:FRA|Frankfurt)\b", str(person.get("anschlussInfo")), re.I))
        )

    def for_passenger(self, flight: dict, person: dict) -> dict:
        """Expose only the seats this passenger can book. Never infer priority from GOLD."""
        row = flight.copy()
        reserved = row.pop("prioPlaetze", None)
        if row["stat"] == "CNL" or self.route_closed(row["ziel"], row["datum"]):
            row.update(stat="CNL", freiePlaetze=0)
        elif self.priority_seats and row["freiePlaetze"] > 0:
            if person.get("sonderstatus") not in {"ANSCHLUSS", "UMNR"}:
                if type(reserved) is not int or not 0 <= reserved <= 2:
                    raise ValueError("Missing or invalid reservation count")
                row["freiePlaetze"] = max(0, row["freiePlaetze"] - reserved)
        return row

    def fallback(self, destination: str, *, today_available: bool, any_available: bool) -> str:
        if destination == "FRA" and not today_available:
            return ("Zuerst Bahn-Gutschein nach Frankfurt anbieten. " +
                    ("Auf Wunsch den nächsten Flug prüfen." if any_available else
                     "Bei Bedarf Rückruf anbieten."))
        if destination in {"LIS", "CPH", "AMS"}:
            if today_available:
                return "Zuerst den nächsten freien Flug anbieten."
            flight = "Nächsten freien Flug anbieten. " if any_available else ""
            hotel = "" if self.hotels_closed else "Hotelanspruch prüfen. "
            return flight + hotel + "Bei Bedarf separat Rückruf anbieten."
        return ""

    def guidance(self, person: dict, today: date) -> str:
        notes = []
        if self.route_closed(person["ziel"], today.isoformat()):
            notes.append(f"Heute sind alle Flüge nach {person['ziel']} annulliert.")
        if self.connection_affected(person, today):
            notes.append("Anschluss über Frankfurt betroffen. Anschluss nicht zusagen, Rückruf anbieten.")
        if self.hotels_closed:
            notes.append("Keine Hotels verfügbar.")
        if self.priority_seats and person.get("vielflieger") == "GOLD":
            notes.append("GOLD: Lounge-Zugang bei Bedarf separat anbieten.")
        return " ".join(notes)
