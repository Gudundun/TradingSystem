"""Published D&E Owner output -> pure opening candidate; no Fill or permission."""

from datetime import datetime
from typing import Any

import pytest

from tests.test_market_integration import Harness
from tests.test_market_integration import h as h
from tests.test_market_integration import market_env as market_env
from tests.test_market_reference import values
from trading_system.execution.opening import OpeningUnavailable, opening_candidate

pytestmark = pytest.mark.integration


def test_actual_published_owner_snapshot_supplies_next_day_candidate(h: Harness) -> None:
    # Ordinary date boundaries, explicit weekend closures; no short-day calendar
    # is manufactured to make a five-minute authorization survive to Monday.
    rule = {**values()["RULE"], "price_tick": "0.001"}
    rule_ref = h.ingest(h.record("RULE", data=rule))
    instrument = {**values()["INSTRUMENT"], "rule_ref": rule_ref}
    instrument_ref = h.ingest(h.record("INSTRUMENT", data=instrument))
    calendar = {
        "kind": "CALENDAR",
        "venue": "SYNTHETIC",
        "timezone": "Asia/Shanghai",
        "start": "2024-01-05",
        "end": "2024-01-08",
        "sessions": [
            {"day": "2024-01-05", "status": "OPEN"},
            {"day": "2024-01-06", "status": "CLOSED"},
            {"day": "2024-01-07", "status": "CLOSED"},
            {"day": "2024-01-08", "status": "OPEN"},
        ],
    }
    calendar_ref = h.ingest(h.record("CALENDAR", data=calendar))
    bar = {
        **values()["DAILY_BAR"],
        "trade_date": "2024-01-08",
        "market_at": "2024-01-08T15:00:00+08:00",
    }
    bar_record = h.record("DAILY_BAR", data=bar)
    provenance = {
        **bar_record.provenance.model_dump(mode="json"),
        "published_at": "2024-01-08T15:00:00+08:00",
        "available_at": "2024-01-08T15:01:00+08:00",
        "first_observed_at": "2024-01-08T15:02:00+08:00",
    }
    bar_ref = h.ingest(h.record("DAILY_BAR", data=bar, provenance=provenance))
    now = h.now().isoformat()
    command: dict[str, Any] = {
        "action": "freeze",
        "instrument_ref": instrument_ref,
        "rule_ref": rule_ref,
        "calendar_ref": calendar_ref,
        "bar_ref": bar_ref,
        "trade_date": "2024-01-08",
        "requested_as_of": now,
        "cutoff_at": now,
        "pit_mode": "SYSTEM_AVAILABLE",
        "purpose": "TRADING_ACCOUNTING",
    }
    _, result = h.run(command)
    with h.engine.begin() as connection:
        actual = h.cap.read_snapshot(connection, result["snapshot_ref"])
    candidate = opening_candidate(actual, datetime.fromisoformat("2024-01-05T10:00:00+08:00"))
    assert candidate["market_snapshot_ref"] == result["snapshot_ref"]
    assert candidate["price_observation_ref"] == bar_ref
    assert candidate["calendar_ref"] == calendar_ref
    assert candidate["price"] == bar["open"]
    assert candidate["trade_date"] == "2024-01-08"
    assert candidate["applicability"] == "SYNTHETIC_TEST_ONLY"
    # The same snapshot cannot be relabelled as the next day of Monday itself.
    with pytest.raises(OpeningUnavailable):
        opening_candidate(actual, datetime.fromisoformat("2024-01-08T00:01:00+08:00"))
