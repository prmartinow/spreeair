"""One fictional disrupted booking per rehearsal. All times are local to Germany."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from threading import Lock
from zoneinfo import ZoneInfo


BERLIN = ZoneInfo("Europe/Berlin")


def berlin_now():
    return datetime.now(BERLIN)


@dataclass(frozen=True)
class Offer:
    id: str
    kind: str
    number: str
    departure: str
    arrival: str
    description: str
    service_date: date = date(2026, 12, 16)
    delay_minutes: int = 0
    status: str = "scheduled"
    actual_departure: datetime | None = None

    @property
    def departure_at(self):
        scheduled = datetime.combine(self.service_date, time.fromisoformat(self.departure), BERLIN)
        return scheduled + timedelta(minutes=self.delay_minutes)

    @property
    def arrival_at(self):
        arrival = datetime.combine(self.service_date, time.fromisoformat(self.arrival), BERLIN)
        if self.arrival < self.departure:
            arrival += timedelta(days=1)
        return arrival + timedelta(minutes=self.delay_minutes)

    def eligible(self, now):
        return self.kind == "rail" or (
            self.status in {"scheduled", "delayed"} and self.actual_departure is None
            and self.delay_minutes >= 0 and self.departure_at > now
        )


SCENARIOS = ("standard", "rail_only", "seat_lost", "reply_lost", "pending", "desk_busy")
FLIGHT_TERMS = "Both travellers fly at no extra cost. Checked bags transfer automatically."
FLIGHTS = (
    Offer("SP204", "flight", "SP 204", "18:30", "19:40", FLIGHT_TERMS),
    Offer("SP318", "flight", "SP 318", "20:10", "21:20", FLIGHT_TERMS),
)
RAIL = Offer(
    "RAIL", "rail", "Rail voucher", "", "",
    "Free for both travellers instead of a flight. Collect checked bags first. "
    "Show the voucher at the Berlin Hauptbahnhof ticket desk for tickets. "
    "No departure or seat is guaranteed.",
)
_RECEIPTS = {"SP204": "TK-204", "SP318": "TK-318", "RAIL": "RV-4826"}


class Airline:
    """Atomic booking operations. The caller must collect consent before commit."""

    def __init__(self, scenario: str = "standard", *, clock: Callable[[], datetime] | None = None):
        if scenario not in SCENARIOS:
            raise ValueError("Unknown airline scenario")
        self.scenario = scenario
        self.clock = clock or berlin_now
        self._lock = Lock()
        self._verified = False
        self._available = [RAIL] if scenario == "rail_only" else [*FLIGHTS, RAIL]
        self._operations: dict[str, tuple[str, str]] = {}
        self._selected = ""
        self._pending = False
        self._case_id = ""
        self._summary = ""

    def verify(self, code: str) -> bool:
        with self._lock:
            self._verified = code == "4826"
            return self._verified

    def _open(self) -> bool:
        return self._verified and not (self._pending or self._selected or self._case_id)

    def options(self) -> list[Offer]:
        with self._lock:
            now = self.clock()
            return [o for o in self._available if o.eligible(now)] if self._open() else []

    def commit(self, offer_id: str, operation_id: str, *, expected: Offer | None = None) -> str:
        """Bind each submitted key to one offer, even when inventory runs out."""
        with self._lock:
            if not self._verified or not isinstance(operation_id, str) or not operation_id.strip():
                return "rejected"
            if operation_id in self._operations:
                prior_id, outcome = self._operations[operation_id]
                return outcome if offer_id == prior_id else "rejected"

            offer = next((o for o in self._available if o.id == offer_id), None)
            if not self._open() or offer is None or not offer.eligible(self.clock()):
                return "rejected"
            if expected is not None and offer != expected:
                return "rejected"

            if self.scenario == "seat_lost" and offer.kind == "flight" and not self._operations:
                self._available.remove(offer)
                self._operations[operation_id] = (offer_id, "sold_out")
                return "sold_out"
            if self.scenario == "pending":
                self._pending = True
                self._operations[operation_id] = (offer_id, "unknown")
                return "unknown"

            self._selected = offer_id
            self._operations[operation_id] = (offer_id, "confirmed")
            # Losing a network response does not reverse an issued ticket.
            return "unknown" if self.scenario == "reply_lost" else "confirmed"

    def status(self, operation_id: str) -> str:
        with self._lock:
            record = self._operations.get(operation_id)
            if self._verified and record and record[1] == "confirmed":
                return "confirmed"
            return "unknown"

    def handoff(self, summary: str) -> str:
        """Open one desk case. A case number never implies a live connection."""
        with self._lock:
            if self.scenario == "desk_busy":
                return ""
            if not self._case_id:
                self._case_id = "CS-4826"
                self._summary = (
                    summary if self._verified else "Verify the caller before booking help."
                )
            return self._case_id

    def snapshot(self) -> dict:
        """Return the desk's independent record, without exposing an unverified trip."""
        with self._lock:
            record = {
                "status": "unverified",
                "receipt": "",
                "selected": "",
                "case_id": self._case_id,
                "summary": self._summary if self._verified else "",
                "writes": 0,
                "attempts": 0,
            }
            if self._verified:
                status = "confirmed" if self._selected else "cancelled"
                record.update(
                    status="pending" if self._pending else status,
                    writes=int(bool(self._selected)),
                    attempts=len(self._operations),
                    original="SP 112",
                    date="2026-12-16",
                    route="BER–MUC",
                    party=2,
                    selected=self._selected,
                    receipt=_RECEIPTS.get(self._selected, ""),
                )
            return record
