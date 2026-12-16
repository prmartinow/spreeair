from datetime import datetime

import pytest

from spreeair import airline


@pytest.fixture
def rehearsal_clock(monkeypatch):
    """Keep simulated inventory deterministic without freezing the live adapter."""
    clock = [datetime(2026, 12, 16, 17, tzinfo=airline.BERLIN)]
    monkeypatch.setattr(airline, "berlin_now", lambda: clock[0])
    return clock
