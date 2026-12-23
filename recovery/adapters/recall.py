"""Synthetic comparison only. No Hindsight client, credentials or configured banks."""

import hashlib
from dataclasses import dataclass
from time import time


@dataclass(frozen=True)
class Scope:
    passenger: str
    case: str
    expires: float


class MemoryDouble:
    def __init__(self):
        self.items = {}
        self.online = True

    @staticmethod
    def key(scope):
        if (
            not scope
            or not scope.passenger
            or not scope.case
            or scope.expires <= time()
        ):
            raise PermissionError()
        bank = hashlib.sha256(scope.passenger.encode()).hexdigest()
        return (bank, scope.case)

    def update(self, scope, fact, revision):
        key = self.key(scope)
        if (
            fact not in ("rail", "flight")
            or revision <= self.items.get(key, (-1, None))[0]
        ):
            raise ValueError()
        self.items[key] = (revision, fact)

    def delete(self, scope):
        self.items.pop(self.key(scope), None)

    def recall(self, scope, baseline, *, bank=None, tags=None):
        key = self.key(scope)
        if bank is not None or tags is not None:
            raise PermissionError()
        if not self.online:
            return baseline
        # The baseline controls freshness. Even an unexpected response cannot substitute another fact.
        result = self.items.get(key)
        return result if result and result == baseline else baseline
