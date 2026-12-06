"""Offline tests for deterministic cross-source reconciliation and adjustment."""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from trading_system.de.market_feed.reconciler import (
    ReconciliationPolicy,
    compute_adjusted_series,
    reconcile_daily_bars,
    validate_bar_sanity,
)
from trading_system.de.market_feed_contracts import (
    ExchangeCode,
    FeedAdjustFactor,
    FeedDailyBar,
    InstrumentType,
    ProviderId,
    QualityFlag,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
FETCHED_AT = datetime(2025, 1, 3, 8, 0, tzinfo=UTC)
DETECTED_AT = datetime(2025, 1, 3, 18, 0, tzinfo=SHANGHAI)
TRADE_DATE = date(2025, 1, 2)
SYMBOL = "002594.SZ"


def _market_at(trade_date: date) -> datetime:
    return datetime.combine(trade_date, time(15, 0), tzinfo=SHANGHAI)


def _traded(
    provider: ProviderId,
    *,
    trade_date: date = TRADE_DATE,
    symbol: str = SYMBOL,
    exchange: ExchangeCode = "SZ",
    open_: str = "283.0000",
    high: str = "286.0000",
    low: str = "281.0000",
    close: str = "284.0000",
    pre_close: str | None = "282.0000",
    volume: str = "1234567",
    amount: str | None = "345678901.23",
    instrument_type: InstrumentType = "STOCK",
    quality_flag: QualityFlag = "SINGLE_SOURCE",
    quality_note: str | None = None,
) -> FeedDailyBar:
    return FeedDailyBar(
        symbol=symbol,
        exchange=exchange,
        instrument_type=instrument_type,
        trade_date=trade_date,
        market_at=_market_at(trade_date),
        status="TRADED",
        open=Decimal(open_),
        high=Decimal(high),
        low=Decimal(low),
        close=Decimal(close),
        pre_close=None if pre_close is None else Decimal(pre_close),
        volume=Decimal(volume),
        amount=None if amount is None else Decimal(amount),
        provider=provider,
        source_locator=f"{provider}:daily:{trade_date.isoformat()}",
        fetched_at=FETCHED_AT,
        quality_flag=quality_flag,
        quality_note=quality_note,
    )


def _suspended(
    provider: ProviderId,
    *,
    trade_date: date = TRADE_DATE,
    reason: str = "SUSPENDED_BY_EXCHANGE",
) -> FeedDailyBar:
    return FeedDailyBar(
        symbol=SYMBOL,
        exchange="SZ",
        instrument_type="STOCK",
        trade_date=trade_date,
        market_at=_market_at(trade_date),
        status="SUSPENDED",
        status_reason=reason,
        provider=provider,
        source_locator=f"{provider}:daily:{trade_date.isoformat()}",
        fetched_at=FETCHED_AT,
        quality_flag="SUSPENDED",
    )


def _factor(ex_date: date, fore: str, back: str) -> FeedAdjustFactor:
    return FeedAdjustFactor(
        symbol=SYMBOL,
        ex_dividend_date=ex_date,
        fore_adjust_factor=Decimal(fore),
        back_adjust_factor=Decimal(back),
        adjust_factor=Decimal(fore),
        provider="baostock",
        source_locator=f"baostock:adjust:{ex_date.isoformat()}",
        fetched_at=FETCHED_AT,
    )


def test_policy_defaults_pin_documented_tolerances() -> None:
    policy = ReconciliationPolicy()
    assert policy.ohlc_abs_tolerance == Decimal("0")
    assert policy.index_ohlc_abs_tolerance == Decimal("0.001")
    assert policy.volume_abs_tolerance_default == Decimal("0")
    assert policy.volume_abs_tolerance_tdx == Decimal("2")
    assert policy.volume_abs_tolerance_lot_source == Decimal("100")
    assert policy.amount_abs_tolerance_exact == Decimal("1.00")
    assert policy.amount_rel_tolerance_tdx == Decimal("0.0001")


def test_exact_baostock_vs_sina_bar_is_verified() -> None:
    primary = _traded("baostock")
    secondary = _traded("akshare_sina")

    outcome = reconcile_daily_bars(SYMBOL, (primary,), (secondary,), detected_at=DETECTED_AT)

    assert outcome.conflicts == ()
    assert outcome.isolated_bars == ()
    assert outcome.compared_days == 1
    assert outcome.verified_days == 1
    assert len(outcome.accepted_bars) == 1
    accepted = outcome.accepted_bars[0]
    assert accepted.quality_flag == "VERIFIED"
    assert accepted.price_basis == "UNADJUSTED"
    assert accepted.close == Decimal("284.0000")
    # The authoritative raw input is never mutated.
    assert primary.quality_flag == "SINGLE_SOURCE"


def test_tdx_share_and_float32_amount_drift_only_warns() -> None:
    primary = _traded("baostock", volume="1234567", amount="345678901.23")
    secondary = _traded("tdx_local", volume="1234568", amount="345678880.00")

    outcome = reconcile_daily_bars(SYMBOL, (primary,), (secondary,), detected_at=DETECTED_AT)

    assert outcome.isolated_bars == ()
    assert len(outcome.accepted_bars) == 1
    accepted = outcome.accepted_bars[0]
    assert accepted.quality_flag == "VERIFIED"
    assert accepted.volume == Decimal("1234567")
    assert outcome.conflicts != ()
    assert all(conflict.severity == "WARNING" for conflict in outcome.conflicts)
    assert {conflict.field_name for conflict in outcome.conflicts} == {"volume", "amount"}


def test_tdx_volume_beyond_tolerance_conflicts() -> None:
    primary = _traded("baostock", volume="1234567")
    secondary = _traded("tdx_local", volume="1234570")

    outcome = reconcile_daily_bars(SYMBOL, (primary,), (secondary,), detected_at=DETECTED_AT)

    assert outcome.accepted_bars == ()
    assert len(outcome.isolated_bars) == 1
    assert outcome.isolated_bars[0].quality_flag == "CONFLICT_ISOLATED"
    assert any(
        conflict.field_name == "volume" and conflict.severity == "CONFLICT"
        for conflict in outcome.conflicts
    )


def test_ohlc_mismatch_quarantines_primary_bar() -> None:
    primary = _traded("baostock", close="284.0000")
    secondary = _traded("akshare_sina", close="284.0100")

    outcome = reconcile_daily_bars(SYMBOL, (primary,), (secondary,), detected_at=DETECTED_AT)

    assert outcome.accepted_bars == ()
    assert len(outcome.isolated_bars) == 1
    assert outcome.isolated_bars[0].quality_flag == "CONFLICT_ISOLATED"
    assert any(
        conflict.reason == "OHLC_MISMATCH_CLOSE" and conflict.severity == "CONFLICT"
        for conflict in outcome.conflicts
    )


def test_lot_volume_unit_mismatch_is_caught_by_vwap_sanity() -> None:
    # 12,345 "hands" instead of 1,234,500 shares: implied VWAP is ~100x too high.
    bar = _traded("baostock", volume="12345", amount="345678901.23")

    sanity = validate_bar_sanity(bar, detected_at=DETECTED_AT)
    assert any(
        conflict.reason == "IMPLIED_VWAP_OUT_OF_RANGE_UNIT_MISMATCH"
        and conflict.severity == "CONFLICT"
        for conflict in sanity
    )

    outcome = reconcile_daily_bars(SYMBOL, (bar,), detected_at=DETECTED_AT)
    assert outcome.accepted_bars == ()
    assert len(outcome.isolated_bars) == 1
    assert outcome.isolated_bars[0].quality_flag == "CONFLICT_ISOLATED"


def test_future_trade_date_is_quarantined() -> None:
    bar = _traded("baostock", trade_date=date(2025, 1, 6))

    outcome = reconcile_daily_bars(SYMBOL, (bar,), detected_at=DETECTED_AT, today=date(2025, 1, 3))

    assert outcome.accepted_bars == ()
    assert len(outcome.isolated_bars) == 1
    assert any(
        conflict.reason == "FUTURE_TRADE_DATE" and conflict.severity == "CONFLICT"
        for conflict in outcome.conflicts
    )


def test_suspended_vs_traded_disagreement_is_quarantined() -> None:
    primary = _traded("baostock")
    secondary = _suspended("akshare_sina")

    outcome = reconcile_daily_bars(SYMBOL, (primary,), (secondary,), detected_at=DETECTED_AT)

    assert outcome.accepted_bars == ()
    assert len(outcome.isolated_bars) == 1
    assert any(
        conflict.reason == "STATUS_DISAGREEMENT" and conflict.severity == "CONFLICT"
        for conflict in outcome.conflicts
    )


def test_null_secondary_amount_is_not_treated_as_zero() -> None:
    primary = _traded("baostock", amount="345678901.23")
    secondary = _traded("akshare_sina", amount=None)

    outcome = reconcile_daily_bars(SYMBOL, (primary,), (secondary,), detected_at=DETECTED_AT)

    assert outcome.conflicts == ()
    assert len(outcome.accepted_bars) == 1
    assert outcome.accepted_bars[0].quality_flag == "VERIFIED"


def test_degraded_amount_precision_note_survives_verification() -> None:
    primary = _traded(
        "baostock",
        quality_flag="DEGRADED_AMOUNT_PRECISION",
        quality_note="amount_rounded_by_provider",
    )
    secondary = _traded("akshare_sina")

    outcome = reconcile_daily_bars(SYMBOL, (primary,), (secondary,), detected_at=DETECTED_AT)

    accepted = outcome.accepted_bars[0]
    assert accepted.quality_flag == "VERIFIED"
    assert accepted.quality_note == "amount_rounded_by_provider;DEGRADED_AMOUNT_PRECISION"


def test_adjusted_series_matches_verified_byd_values() -> None:
    bar = _traded(
        "baostock",
        open_="283.0000",
        high="285.0000",
        low="271.0000",
        close="284.0000",
        pre_close="271.1000",
    )
    factors = (
        _factor(date(2024, 7, 29), "0.328174", "1.037805"),
        _factor(date(2026, 7, 31), "1.000000", "3.162363"),
    )

    qfq = compute_adjusted_series((bar,), factors, mode="QFQ")
    hfq = compute_adjusted_series((bar,), factors, mode="HFQ")

    assert qfq[0].open == Decimal("92.8732")
    assert qfq[0].pre_close == Decimal("88.9680")
    assert qfq[0].close == Decimal("93.2014")
    assert qfq[0].price_basis == "ADJUSTED_DERIVED"
    assert qfq[0].quality_note == "derived_qfq_factor=0.328174"
    assert qfq[0].volume == bar.volume
    assert qfq[0].amount == bar.amount

    assert hfq[0].open == Decimal("293.6988")
    assert hfq[0].pre_close == Decimal("281.3489")
    assert hfq[0].price_basis == "ADJUSTED_DERIVED"
    assert hfq[0].quality_note == "derived_hfq_factor=1.037805"

    # The stored raw bars remain untouched.
    assert bar.price_basis == "UNADJUSTED"
    assert bar.open == Decimal("283.0000")
    assert bar.pre_close == Decimal("271.1000")


def test_adjusted_series_before_first_factor_uses_fallbacks() -> None:
    early = _traded("baostock", trade_date=date(2024, 1, 2))
    factors = (
        _factor(date(2024, 7, 29), "0.328174", "1.037805"),
        _factor(date(2026, 7, 31), "1.000000", "3.162363"),
    )

    qfq = compute_adjusted_series((early,), factors, mode="QFQ")
    hfq = compute_adjusted_series((early,), factors, mode="HFQ")

    qfq_factor = Decimal("1") / Decimal("3.162363")
    expected_qfq_open = (Decimal("283.0000") * qfq_factor).quantize(Decimal("0.0001"))
    assert qfq[0].open == expected_qfq_open
    assert hfq[0].open == Decimal("283.0000")


def test_suspended_bar_stays_null_when_adjusted() -> None:
    suspended = _suspended("baostock")
    factors = (_factor(date(2024, 7, 29), "0.328174", "1.037805"),)

    adjusted = compute_adjusted_series((suspended,), factors, mode="QFQ")

    assert adjusted[0].status == "SUSPENDED"
    assert adjusted[0].open is None
    assert adjusted[0].high is None
    assert adjusted[0].low is None
    assert adjusted[0].close is None
    assert adjusted[0].price_basis == "UNADJUSTED"


def test_reconcile_preserves_untouched_symbols_and_order() -> None:
    first = _traded("baostock", trade_date=date(2025, 1, 2))
    second = _traded("baostock", trade_date=date(2025, 1, 3))

    outcome = reconcile_daily_bars(SYMBOL, (first, second), detected_at=DETECTED_AT)

    assert tuple(bar.trade_date for bar in outcome.accepted_bars) == (
        date(2025, 1, 2),
        date(2025, 1, 3),
    )
    assert outcome.conflicts == ()


def test_exchange_symbol_mismatch_is_rejected() -> None:
    other = _traded("baostock", symbol="600519.SH", exchange="SH")
    with pytest.raises(ValueError, match="does not match"):
        reconcile_daily_bars(SYMBOL, (other,), detected_at=DETECTED_AT)


def test_index_fourth_decimal_rounding_warns_while_stock_stays_strict() -> None:
    idx_bs = _traded(
        "baostock",
        symbol="000300.SH",
        exchange="SH",
        instrument_type="INDEX",
        open_="4085.9684",
        high="4085.9684",
        low="3992.6874",
        close="4005.7912",
        volume="20337275900",
        amount="300000000000.00",
    )
    idx_sina = _traded(
        "akshare_sina",
        symbol="000300.SH",
        exchange="SH",
        instrument_type="INDEX",
        open_="4085.968",
        high="4085.968",
        low="3992.687",
        close="4005.791",
        volume="20337275900",
        amount=None,
    )
    idx_outcome = reconcile_daily_bars("000300.SH", (idx_bs,), (idx_sina,), detected_at=DETECTED_AT)
    assert len(idx_outcome.accepted_bars) == 1
    assert idx_outcome.accepted_bars[0].quality_flag == "VERIFIED"
    assert idx_outcome.isolated_bars == ()
    assert all(c.severity == "WARNING" for c in idx_outcome.conflicts)

    # Same 0.0002 delta on a STOCK must still be isolated as CONFLICT.
    stk_bs = _traded("baostock", close="284.0002")
    stk_sina = _traded("akshare_sina", close="284.0000", amount=None)
    stk_outcome = reconcile_daily_bars(SYMBOL, (stk_bs,), (stk_sina,), detected_at=DETECTED_AT)
    assert stk_outcome.accepted_bars == ()
    assert len(stk_outcome.isolated_bars) == 1
    assert any(c.severity == "CONFLICT" and c.field_name == "close" for c in stk_outcome.conflicts)


def test_p3_4_compute_adjusted_series_rejects_already_adjusted_and_preserves_note() -> None:
    bar = _traded(
        "tdx_local",
        trade_date=date(2025, 7, 29),
        open_="100.0000",
        high="105.0000",
        low="99.0000",
        close="102.0000",
        pre_close="300.0000",
        quality_note="DEGRADED_AMOUNT_PRECISION",
    )
    factors = (
        _factor(date(2024, 7, 29), "0.333333", "1.000000"),
        _factor(date(2025, 7, 29), "1.000000", "3.000000"),
    )
    adjusted = compute_adjusted_series((bar,), factors, mode="QFQ")
    assert adjusted[0].quality_note is not None
    assert "DEGRADED_AMOUNT_PRECISION" in adjusted[0].quality_note
    assert "derived_qfq_factor=" in adjusted[0].quality_note
    # On ex-dividend day 2025-07-29, pre_close is scaled with prior factor (0.333333 -> ~100.0000).
    assert adjusted[0].pre_close == Decimal("99.9999")
    assert adjusted[0].close == Decimal("102.0000")

    with pytest.raises(ValueError, match="UNADJUSTED"):
        compute_adjusted_series(adjusted, factors, mode="QFQ")
