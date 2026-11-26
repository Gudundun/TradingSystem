"""Exact timestamp comparison for replay of persisted Owner results."""

from datetime import UTC, datetime

import pytest

from trading_system.platform.cas import IntegrityError
from trading_system.platform.clock import verified_timestamp


@pytest.mark.parametrize(
    ("stored", "actual"),
    [
        ("2026-11-25T09:24:15+08:00", "2026-11-25T01:24:15+00:00"),
        ("2026-11-25T01:24:15+00:00", "2026-11-25T09:24:15+08:00"),
    ],
)
def test_verified_timestamp_retains_published_spelling(stored: str, actual: str) -> None:
    assert verified_timestamp(stored, datetime.fromisoformat(actual)) == stored


@pytest.mark.parametrize(
    "stored",
    [None, "invalid", "2026-11-25T01:24:15", "2026-11-25T01:24:15.000001+00:00"],
)
def test_verified_timestamp_refuses_unproven_instant(stored: object) -> None:
    with pytest.raises(IntegrityError):
        verified_timestamp(stored, datetime(2026, 11, 25, 1, 24, 15, tzinfo=UTC))
