"""Checked fixture inputs for the connecting-passenger scenario."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Option:
    key: str
    destination: str
    arrival: int
    cost: int
    seats: int


OPTIONS = (
    Option("SPR204", "Hamburg", 1000, 15, 1),
    Option("direct-rail", "Hamburg", 950, 0, 1),
    Option("nearby", "Bremen", 930, 0, 1),
)
CONNECTION = 990


def shortlist(options, deadline, destination):
    eligible = [o for o in options if o.destination == destination and o.seats > 0]
    missed = [o.key for o in eligible if o.arrival >= deadline]
    feasible = [o for o in eligible if o.arrival < deadline]
    return (
        min(feasible, key=lambda o: (o.cost, o.arrival)).key if feasible else None,
        missed,
    )


def advice(target):
    if target != "Hamburg":
        return {"choice": target, "conflicts": []}
    choice, missed = shortlist(OPTIONS, CONNECTION, target)
    return {"choice": choice, "conflicts": missed}
