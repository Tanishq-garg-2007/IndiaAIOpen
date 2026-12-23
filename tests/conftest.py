"""Keep seeded catalog hours stable across test runs."""

from datetime import datetime, timezone

import pytest

from app.commerce import helpers


@pytest.fixture(autouse=True)
def catalog_clock(monkeypatch):
    instant = datetime(2026, 1, 1, 13, 30, tzinfo=timezone.utc)
    monkeypatch.setattr(helpers, "_current_time", lambda: instant)
