"""Adopted TEST accounting/settlement vectors; pure functions, no database."""

from datetime import date, timedelta
from decimal import ROUND_UP, Decimal, localcontext
from typing import Any

import pytest

from trading_system.portfolio.accounting import post_fill, settlement

REF = {"object_id": "SYNTHETIC:calendar:2024", "version": "1"}


def fill(
    direction: str = "BUY",
    shares: Any = 10,
    price: Any = "10.00",
    fee: Any = "0",
    tax: Any = "0",
    *,
    currency: Any = "CNY",
    cost_currency: Any = "CNY",
    cost_fact: Any = True,
    slippage_model: Any = "ZERO_V1",
    slippage_cost: Any = "0",
    rounding: Any = "EXACT_DECIMAL_NO_ROUNDING@1",
    notional: Any = None,
    total_cost: Any = None,
) -> dict[str, Any]:
    gross = Decimal(price) * shares
    if notional is None:
        notional = str(gross)
    if total_cost is None:
        total_cost = str(Decimal(fee) + Decimal(tax))
    return {
        "direction": direction,
        "shares": shares,
        "price": price,
        "currency": currency,
        "costs": {
            "is_fill_cost_fact": cost_fact,
            "currency": cost_currency,
            "notional": notional,
            "fee": fee,
            "tax": tax,
            "total_cost": total_cost,
            "slippage_model": slippage_model,
            "slippage_cost": slippage_cost,
            "rounding": rounding,
        },
    }


# --- Posting: adopted moving weighted cost and fee/tax capitalization ---


def test_buy_capitalizes_confirmed_fee_and_tax_exactly() -> None:
    first = post_fill(fill(shares=100, price="10.00", fee="5.00", tax="0.50"), 0, "0")
    assert first == {
        "shares_delta": 100,
        "cash_delta": "-1005.5",
        "cost_delta": "1005.5",
        "realized_pnl_delta": "0",
    }
    second = post_fill(fill(shares=50, price="12.25", fee="3.0625", tax="0.30625"), 100, "1005.5")
    assert second == {
        "shares_delta": 50,
        "cash_delta": "-615.86875",
        "cost_delta": "615.86875",
        "realized_pnl_delta": "0",
    }
    # Moving weighted total is the sum of capitalised buy costs.
    assert Decimal(first["cost_delta"]) + Decimal(second["cost_delta"]) == Decimal("1621.36875")


def test_partial_sell_allocates_proportional_cost_and_net_cash() -> None:
    result = post_fill(
        fill("SELL", shares=40, price="13.10", fee="2.62", tax="0.262"), 150, "1621.36875"
    )
    assert result == {
        "shares_delta": -40,
        "cash_delta": "521.118",
        "cost_delta": "-432.365",
        "realized_pnl_delta": "88.753",
    }


def test_final_clearance_allocates_entire_remaining_cost_without_rounding() -> None:
    result = post_fill(
        fill("SELL", shares=110, price="12", fee="6.6", tax="1.32"), 110, "1189.00375"
    )
    assert result == {
        "shares_delta": -110,
        "cash_delta": "1312.08",
        "cost_delta": "-1189.00375",
        "realized_pnl_delta": "123.07625",
    }


def test_clearance_keeps_cost_precision_beyond_twelve_places() -> None:
    result = post_fill(
        fill("SELL", shares=3, price="10", fee="0.5", tax="0.05"), 3, "10.123456789012345"
    )
    assert result == {
        "shares_delta": -3,
        "cash_delta": "29.45",
        "cost_delta": "-10.123456789012345",
        "realized_pnl_delta": "19.326543210987655",
    }


# --- Partial sale rounding: 12 decimal places, HALF_EVEN, clamp ---


def test_partial_sale_tie_rounds_down_to_even() -> None:
    # 1e-12 * 1/2 = 0.5e-12 -> 12dp tie between 0 and 1; zero is even.
    result = post_fill(fill("SELL", shares=1, price="1"), 2, "0.000000000001")
    assert result["cost_delta"] == "0"
    assert result["realized_pnl_delta"] == "1"


def test_partial_sale_tie_rounds_up_to_even() -> None:
    # 3e-12 * 1/2 = 1.5e-12 -> 12dp tie between 1 and 2; 2 is even.
    result = post_fill(fill("SELL", shares=1, price="1"), 2, "0.000000000003")
    assert result["cost_delta"] == "-0.000000000002"
    assert result["realized_pnl_delta"] == "0.999999999998"


def test_partial_sale_cost_is_clamped_to_remaining_cost() -> None:
    # 9e-13 * 2/3 = 6e-13 rounds to 1e-12, which exceeds the held 9e-13.
    result = post_fill(fill("SELL", shares=2, price="1"), 3, "0.0000000000009")
    assert result["cost_delta"] == "-0.0000000000009"
    assert result["realized_pnl_delta"] == "1.9999999999991"


# --- Rejections: never default an unknown cost to zero ---


def test_explicit_zero_fee_and_tax_are_accepted() -> None:
    result = post_fill(fill(shares=10, price="1", fee="0", tax="0"), 0, "0")
    assert result["cost_delta"] == "10"
    assert result["cash_delta"] == "-10"


@pytest.mark.parametrize(
    "key", ["is_fill_cost_fact", "currency", "notional", "fee", "tax", "total_cost"]
)
def test_missing_cost_fact_field_is_rejected(key: str) -> None:
    record = fill()
    del record["costs"][key]
    with pytest.raises(ValueError):
        post_fill(record, 0, "0")


@pytest.mark.parametrize(
    ("change", "value"),
    [
        ("is_fill_cost_fact", False),
        ("is_fill_cost_fact", 1),
        ("is_fill_cost_fact", "true"),
        ("currency", "USD"),
        ("fee", None),
        ("fee", "NaN"),
        ("fee", "Infinity"),
        ("fee", 0.0),
        ("tax", True),
        ("tax", "-0.01"),
        ("total_cost", "-1"),
        ("notional", "999"),
        ("slippage_model", "ADVERSE_V1"),
        ("slippage_cost", "0.01"),
        ("slippage_cost", "NaN"),
        ("rounding", "ROUND_TO_CENT@1"),
    ],
)
def test_contradictory_or_unknown_costs_are_rejected(change: str, value: Any) -> None:
    record = fill(shares=1, price="10", fee="1", tax="2")
    record["costs"][change] = value
    with pytest.raises(ValueError):
        post_fill(record, 0, "0")


@pytest.mark.parametrize(
    ("change", "value"),
    [
        ("shares", 0),
        ("shares", -1),
        ("shares", True),
        ("shares", 1.0),
        ("price", "0"),
        ("price", "-1"),
        ("price", "NaN"),
        ("price", 1.0),
        ("currency", "USD"),
        ("direction", "HOLD"),
    ],
)
def test_invalid_fill_economics_are_rejected(change: str, value: Any) -> None:
    record = fill()
    record[change] = value
    with pytest.raises(ValueError):
        post_fill(record, 10, "10")


@pytest.mark.parametrize(
    ("direction", "quantity", "held_shares", "held_cost"),
    [
        ("SELL", 10, -1, "1"),  # current shares negative
        ("SELL", 10, 1.5, "1"),  # current shares not an integer
        ("SELL", 10, True, "0"),  # bool is not an integer here
        ("SELL", 10, 10, "-1"),  # current cost negative
        ("SELL", 10, 10, "NaN"),  # current cost not finite
        ("SELL", 10, 0, "0"),  # oversell from zero
        ("SELL", 11, 10, "10"),  # oversell
        ("BUY", 10, 0, "1"),  # zero shares require zero cost
    ],
)
def test_invalid_current_position_is_rejected(
    direction: str, quantity: int, held_shares: Any, held_cost: str
) -> None:
    record = fill(direction, shares=quantity, price="10")
    with pytest.raises(ValueError):
        post_fill(record, held_shares, held_cost)


def test_result_is_independent_of_ambient_decimal_context() -> None:
    buy = fill(shares=7, price="123.456789", fee="0.123456789", tax="0.000000001")
    sell = fill("SELL", shares=3, price="98.7654321", fee="0.5", tax="0.05")
    baseline_buy = post_fill(buy, 0, "0")
    with localcontext() as context:
        context.prec = 2
        context.rounding = ROUND_UP
        low_buy = post_fill(buy, 0, "0")
        low_sell = post_fill(sell, 7, "900")
    with localcontext() as context:
        context.prec = 80
        high_buy = post_fill(buy, 0, "0")
        high_sell = post_fill(sell, 7, "900")
    assert low_buy == high_buy == baseline_buy
    assert low_sell == high_sell
    assert high_buy["cost_delta"] == "864.32097979"
    assert high_sell["cost_delta"] == "-385.714285714286"


# --- Settlement: exact original calendar, T+1, no weekday inference ---


def calendar(
    start: str,
    statuses: list[str],
    *,
    available: str = "2024-01-05T06:00:00+00:00",
    ref: dict[str, Any] | None = None,
    timezone: str = "Asia/Shanghai",
    kind: str = "CALENDAR",
) -> dict[str, Any]:
    first = date.fromisoformat(start)
    last = first + timedelta(days=len(statuses) - 1)
    return {
        "calendar_ref": dict(ref or REF),
        "calendar": {
            "kind": kind,
            "venue": "SYNTHETIC",
            "timezone": timezone,
            "start": first.isoformat(),
            "end": last.isoformat(),
            "sessions": [
                {"day": (first + timedelta(days=index)).isoformat(), "status": status}
                for index, status in enumerate(statuses)
            ],
        },
        "system_available_at": available,
    }


def settle_fill(
    market_at: str = "2024-01-05T15:00:00+08:00",
    published_at: str = "2024-01-05T07:30:00+00:00",
    ref: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {"market_at": market_at, "published_at": published_at, "calendar_ref": dict(ref or REF)}


def test_settlement_skips_explicit_closed_days_to_next_open() -> None:
    # Fri OPEN, Sat/Sun CLOSED, Mon OPEN.
    result = settlement(settle_fill(), calendar("2024-01-05", ["OPEN", "CLOSED", "CLOSED", "OPEN"]))
    assert result == {
        "status": "KNOWN",
        "trade_date": "2024-01-05",
        "unlock_at": "2024-01-07T16:00:00+00:00",
        "calendar_ref": REF,
    }


def test_settlement_uses_explicit_weekend_session_not_weekday_rules() -> None:
    # Saturday is explicitly OPEN in the frozen calendar; it must be used.
    result = settlement(settle_fill(), calendar("2024-01-05", ["OPEN", "OPEN", "CLOSED"]))
    assert result["status"] == "KNOWN"
    assert result["unlock_at"] == "2024-01-05T16:00:00+00:00"


def test_settlement_derives_trade_date_in_shanghai_timezone() -> None:
    # 2024-01-05T16:30Z is 2024-01-06 00:30 in Asia/Shanghai.
    fill_record = settle_fill(
        market_at="2024-01-05T16:30:00+00:00", published_at="2024-01-05T17:00:00+00:00"
    )
    result = settlement(fill_record, calendar("2024-01-05", ["OPEN", "OPEN", "OPEN", "OPEN"]))
    assert result["trade_date"] == "2024-01-06"
    assert result["unlock_at"] == "2024-01-06T16:00:00+00:00"


def test_same_instant_with_different_offsets_settles_identically() -> None:
    frozen = calendar("2024-01-05", ["OPEN", "CLOSED", "CLOSED", "OPEN"])
    local = settlement(settle_fill("2024-01-05T15:00:00+08:00"), frozen)
    utc = settlement(settle_fill("2024-01-05T07:00:00+00:00"), frozen)
    assert local == utc
    assert local["trade_date"] == "2024-01-05"


def test_missing_calendar_envelope_is_unknown_but_keeps_reference() -> None:
    result = settlement(settle_fill(), None)
    assert result == {
        "status": "UNKNOWN",
        "trade_date": "2024-01-05",
        "unlock_at": None,
        "calendar_ref": REF,
    }


def test_trade_date_outside_calendar_coverage_is_unknown() -> None:
    result = settlement(
        settle_fill("2024-01-10T15:00:00+08:00", "2024-01-10T07:30:00+00:00"),
        calendar("2024-01-05", ["OPEN", "OPEN", "OPEN", "OPEN"]),
    )
    assert result["status"] == "UNKNOWN"
    assert result["unlock_at"] is None
    assert result["trade_date"] == "2024-01-10"


def test_no_later_open_day_is_unknown_not_inferred() -> None:
    result = settlement(settle_fill(), calendar("2024-01-05", ["OPEN", "CLOSED", "CLOSED"]))
    assert result["status"] == "UNKNOWN"
    assert result["unlock_at"] is None


def test_explicitly_closed_trade_date_is_rejected() -> None:
    fill_record = settle_fill("2024-01-06T15:00:00+08:00", "2024-01-06T07:30:00+00:00")
    with pytest.raises(ValueError):
        settlement(fill_record, calendar("2024-01-05", ["OPEN", "CLOSED", "OPEN"]))


def test_calendar_available_exactly_at_publication_is_accepted() -> None:
    frozen = calendar("2024-01-05", ["OPEN", "OPEN"], available="2024-01-05T07:30:00+00:00")
    assert settlement(settle_fill(), frozen)["status"] == "KNOWN"


def test_calendar_not_available_at_fill_publication_is_rejected() -> None:
    frozen = calendar("2024-01-05", ["OPEN", "OPEN"], available="2024-01-05T08:00:00+00:00")
    with pytest.raises(ValueError):
        settlement(settle_fill(), frozen)


def test_mismatched_calendar_reference_is_rejected() -> None:
    other = {"object_id": "SYNTHETIC:calendar:2024", "version": "2"}
    with pytest.raises(ValueError):
        settlement(settle_fill(), calendar("2024-01-05", ["OPEN", "OPEN"], ref=other))


@pytest.mark.parametrize(
    "record",
    [
        settle_fill(market_at="2024-01-05T15:00:00"),
        settle_fill(published_at="2024-01-05T07:30:00"),
        settle_fill(ref={"object_id": "SYNTHETIC:calendar:2024"}),
        settle_fill(ref={"object_id": "SYNTHETIC:calendar:2024", "version": 1}),
        settle_fill(ref={"object_id": "SYNTHETIC:calendar:2024", "version": "0"}),
    ],
)
def test_invalid_fill_settlement_fields_are_rejected(record: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        settlement(record, calendar("2024-01-05", ["OPEN", "OPEN"]))


@pytest.mark.parametrize(
    "envelope",
    [
        calendar("2024-01-05", ["OPEN", "OPEN"], timezone="UTC"),
        calendar("2024-01-05", ["OPEN", "OPEN"], kind="RULE"),
        calendar("2024-01-05", ["OPEN", "OPEN"], available="2024-01-05T06:00:00"),
        {
            "calendar_ref": dict(REF),
            "system_available_at": "2024-01-05T06:00:00+00:00",
            "calendar": {
                "kind": "CALENDAR",
                "venue": "SYNTHETIC",
                "timezone": "Asia/Shanghai",
                "start": "2024-01-05",
                "end": "2024-01-07",
                "sessions": [
                    {"day": "2024-01-05", "status": "OPEN"},
                    {"day": "2024-01-07", "status": "OPEN"},
                ],
            },
        },
        {"calendar_ref": dict(REF), "system_available_at": "2024-01-05T06:00:00+00:00"},
    ],
)
def test_invalid_calendar_envelopes_are_rejected(envelope: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        settlement(settle_fill(), envelope)
