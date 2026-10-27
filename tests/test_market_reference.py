"""T05 value/Port checks. All prices and rules here are fictional SYNTHETIC values."""

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from trading_system.de.market_adapter import SyntheticDailyMarketData
from trading_system.de.market_contracts import DailyBar, MarketRecord, TradingCalendar


def values() -> dict[str, dict[str, Any]]:
    return {
        "RULE": {
            "kind": "RULE",
            "venue": "SYNTHETIC",
            "price_tick": "0.007",
            "buy_lot_shares": 13,
            "settlement": "SYNTHETIC_ONLY",
            "daily_limit_fraction": None,
        },
        "INSTRUMENT": {
            "kind": "INSTRUMENT",
            "symbol": "002594.SZ",
            "name": "SYNTHETIC BYD",
            "venue": "SYNTHETIC",
            "currency": "CNY",
            "timezone": "Asia/Shanghai",
            "rule_ref": {"object_id": "SYNTHETIC:rule", "version": "1"},
        },
        "CALENDAR": {
            "kind": "CALENDAR",
            "venue": "SYNTHETIC",
            "timezone": "Asia/Shanghai",
            "start": "2024-01-06",
            "end": "2024-01-07",
            "sessions": [
                {"day": "2024-01-06", "status": "OPEN"},
                {"day": "2024-01-07", "status": "CLOSED"},
            ],
        },
        "DAILY_BAR": {
            "kind": "DAILY_BAR",
            "symbol": "002594.SZ",
            "trade_date": "2024-01-06",
            "market_at": "2024-01-06T15:00:00+08:00",
            "timezone": "Asia/Shanghai",
            "status": "TRADED",
            "price_basis": "UNADJUSTED",
            "derived_from": None,
            "method_version": None,
            "currency": "CNY",
            "price_unit": "CNY_PER_SHARE",
            "volume_unit": "SHARE",
            "amount_unit": "CNY",
            "open": "12.001",
            "high": "13.003",
            "low": "11.002",
            "close": "12.004",
            "volume": "26",
            "amount": "312.104",
        },
    }


def test_calendar_is_explicit_and_never_assumes_weekend() -> None:
    calendar = TradingCalendar.model_validate(values()["CALENDAR"])
    assert calendar.session(date(2024, 1, 6)).status == "OPEN"  # Deliberately Saturday.
    assert calendar.session(date(2024, 1, 7)).status == "CLOSED"
    with pytest.raises(ValueError, match="coverage"):
        calendar.session(date(2024, 1, 8))
    missing = values()["CALENDAR"]
    missing["sessions"] = missing["sessions"][:1]
    with pytest.raises(ValueError):
        TradingCalendar.model_validate(missing)


@pytest.mark.parametrize(
    "field,value",
    [
        ("open", None),
        ("close", "0"),
        ("volume", "-1"),
        ("amount", "NaN"),
        ("volume_unit", "LOT"),
        ("price_unit", "UNKNOWN"),
        ("currency", "USD"),
        ("market_at", "2024-01-06T15:00:00"),
        ("market_at", "2024-01-06T23:00:00Z"),
        ("high", "10"),
        ("price_basis", "ADJUSTED_DERIVED"),
    ],
)
def test_bar_rejects_ambiguous_values(field: str, value: Any) -> None:
    with pytest.raises(ValueError):
        DailyBar.model_validate({**values()["DAILY_BAR"], field: value})


def test_decimal_and_missing_are_distinct() -> None:
    bar = DailyBar.model_validate(values()["DAILY_BAR"])
    assert bar.close == Decimal("12.004")
    data = {**values()["DAILY_BAR"], "status": "NO_DATA"}
    for key in ("open", "high", "low", "close", "volume", "amount"):
        data[key] = None
    assert DailyBar.model_validate(data).volume is None
    data["status"] = "SUSPENDED"
    data["status_reason"] = "SYNTHETIC notice"
    assert DailyBar.model_validate(data).status == "SUSPENDED"
    data["volume"] = "0"
    with pytest.raises(ValueError):
        DailyBar.model_validate(data)


def test_adapter_absence_is_not_a_quote_or_suspension() -> None:
    adapter = SyntheticDailyMarketData(tuple[MarketRecord, ...]())
    with pytest.raises(ValueError):
        adapter.daily("002594.SZ", date(2024, 1, 6))
