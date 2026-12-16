"""Local-only fixture for the synthetic browser speech check."""

from datetime import datetime

from spreeair.airline import BERLIN
from spreeair.app import create_app

app = create_app(clock=lambda: datetime(2026, 12, 16, 17, tzinfo=BERLIN))
