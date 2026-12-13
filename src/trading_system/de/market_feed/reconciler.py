"""Deterministic cross-source reconciliation and adjusted-series projection.

Pure functions only: no IO, no clock reads, no network. All arithmetic uses
exact :class:`~decimal.Decimal` values, and stored ``UNADJUSTED`` bars are
never mutated -- adjusted series are returned as fresh models.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from trading_system.de.contracts import FrozenModel
from trading_system.de.market_feed_contracts import (
    ConflictSeverity,
    FeedAdjustFactor,
    FeedDailyBar,
    ReconciliationConflict,
    ReconciliationOutcome,
)

_ADJUSTED_QUANTUM = Decimal("0.0001")
_ZERO = Decimal("0")
_ONE = Decimal("1")
_VWAP_LOW_MULTIPLIER = Decimal("0.98")
_VWAP_HIGH_MULTIPLIER = Decimal("1.02")
_FIELD_NAME_LIMIT = 64
_REASON_LIMIT = 400


class ReconciliationPolicy(FrozenModel):
    """Explicit, auditable tolerances for cross-source daily-bar reconciliation.

    Prices must match exactly for a ``VERIFIED`` result. Volume/amount
    tolerances exist only for providers with known, bounded rounding behavior.
    """

    ohlc_abs_tolerance: Decimal = Decimal("0")
    index_ohlc_abs_tolerance: Decimal = Decimal("0.001")
    volume_abs_tolerance_default: Decimal = Decimal("0")
    volume_abs_tolerance_tdx: Decimal = Decimal("2")
    volume_abs_tolerance_lot_source: Decimal = Decimal("100")
    amount_abs_tolerance_exact: Decimal = Decimal("1.00")
    amount_rel_tolerance_tdx: Decimal = Decimal("0.0001")


def _cas_keys(bar: FeedDailyBar, secondary: FeedDailyBar | None = None) -> tuple[str, ...]:
    keys: list[str] = []
    if bar.raw_cas_key is not None:
        keys.append(bar.raw_cas_key)
    if secondary is not None and secondary.raw_cas_key is not None:
        keys.append(secondary.raw_cas_key)
    return tuple(keys)


def _conflict(
    bar: FeedDailyBar,
    *,
    field_name: str,
    primary_value: str | None,
    tolerance: str,
    severity: ConflictSeverity,
    reason: str,
    detected_at: datetime,
    secondary: FeedDailyBar | None = None,
    secondary_value: str | None = None,
) -> ReconciliationConflict:
    return ReconciliationConflict(
        symbol=bar.symbol,
        trade_date=bar.trade_date,
        field_name=field_name[:_FIELD_NAME_LIMIT],
        primary_provider=bar.provider,
        primary_value=primary_value,
        secondary_provider=None if secondary is None else secondary.provider,
        secondary_value=secondary_value,
        tolerance=tolerance[:64],
        severity=severity,
        reason=reason[:_REASON_LIMIT],
        detected_at=detected_at,
        raw_cas_keys=_cas_keys(bar, secondary),
    )


def validate_bar_sanity(
    bar: FeedDailyBar,
    *,
    today: date | None = None,
    detected_at: datetime | None = None,
) -> list[ReconciliationConflict]:
    """Check assumptions a Pydantic model cannot express about a real session.

    ``detected_at`` defaults to the bar's ``fetched_at`` so the function stays
    pure and deterministic; callers performing a reconciliation pass supply the
    run timestamp explicitly.
    """

    detected = bar.fetched_at if detected_at is None else detected_at
    conflicts: list[ReconciliationConflict] = []

    if today is not None and bar.trade_date > today:
        conflicts.append(
            _conflict(
                bar,
                field_name="trade_date",
                primary_value=bar.trade_date.isoformat(),
                tolerance="<=today",
                severity="CONFLICT",
                reason="FUTURE_TRADE_DATE",
                detected_at=detected,
            )
        )

    if bar.status != "TRADED":
        return conflicts

    volume = bar.volume
    if volume is None:
        conflicts.append(
            _conflict(
                bar,
                field_name="volume",
                primary_value=None,
                tolerance=">0",
                severity="CONFLICT",
                reason="TRADED_WITHOUT_VOLUME",
                detected_at=detected,
            )
        )
    elif volume == _ZERO and bar.instrument_type != "INDEX":
        conflicts.append(
            _conflict(
                bar,
                field_name="volume",
                primary_value=str(volume),
                tolerance=">0",
                severity="CONFLICT",
                reason="TRADED_ZERO_VOLUME",
                detected_at=detected,
            )
        )

    # Index points are not price-per-share, so amount/volume is meaningless there.
    if (
        bar.instrument_type != "INDEX"
        and bar.amount is not None
        and volume is not None
        and volume > _ZERO
        and bar.low is not None
        and bar.high is not None
    ):
        implied_vwap = bar.amount / volume
        lower = bar.low * _VWAP_LOW_MULTIPLIER
        upper = bar.high * _VWAP_HIGH_MULTIPLIER
        if not lower <= implied_vwap <= upper:
            conflicts.append(
                _conflict(
                    bar,
                    field_name="amount/volume",
                    primary_value=str(implied_vwap),
                    tolerance=f"{lower}..{upper}",
                    severity="CONFLICT",
                    reason="IMPLIED_VWAP_OUT_OF_RANGE_UNIT_MISMATCH",
                    detected_at=detected,
                )
            )

    return conflicts


def _compare_price(
    primary: FeedDailyBar,
    secondary: FeedDailyBar,
    *,
    field_name: str,
    primary_value: Decimal | None,
    secondary_value: Decimal | None,
    tolerance: Decimal,
    detected_at: datetime,
) -> ReconciliationConflict | None:
    if primary_value is None or secondary_value is None:
        return None
    if abs(primary_value - secondary_value) <= tolerance:
        return None
    return _conflict(
        primary,
        field_name=field_name,
        primary_value=str(primary_value),
        tolerance=f"abs<={tolerance}",
        severity="CONFLICT",
        reason=f"OHLC_MISMATCH_{field_name.upper()}",
        detected_at=detected_at,
        secondary=secondary,
        secondary_value=str(secondary_value),
    )


def _compare_pair(
    primary: FeedDailyBar,
    secondary: FeedDailyBar,
    policy: ReconciliationPolicy,
    detected_at: datetime,
) -> tuple[list[ReconciliationConflict], list[ReconciliationConflict]]:
    hard: list[ReconciliationConflict] = []
    soft: list[ReconciliationConflict] = []

    if primary.status != secondary.status:
        hard.append(
            _conflict(
                primary,
                field_name="status",
                primary_value=primary.status,
                tolerance="exact",
                severity="CONFLICT",
                reason="STATUS_DISAGREEMENT",
                detected_at=detected_at,
                secondary=secondary,
                secondary_value=secondary.status,
            )
        )
        return hard, soft
    if primary.status != "TRADED":
        return hard, soft

    price_tolerance = (
        policy.index_ohlc_abs_tolerance
        if primary.instrument_type == "INDEX"
        else policy.ohlc_abs_tolerance
    )
    for field_name, primary_value, secondary_value in (
        ("open", primary.open, secondary.open),
        ("high", primary.high, secondary.high),
        ("low", primary.low, secondary.low),
        ("close", primary.close, secondary.close),
    ):
        conflict = _compare_price(
            primary,
            secondary,
            field_name=field_name,
            primary_value=primary_value,
            secondary_value=secondary_value,
            tolerance=price_tolerance,
            detected_at=detected_at,
        )
        if conflict is not None:
            hard.append(conflict)
        elif (
            primary.instrument_type == "INDEX"
            and primary_value is not None
            and secondary_value is not None
            and primary_value != secondary_value
        ):
            soft.append(
                _conflict(
                    primary,
                    field_name=field_name,
                    primary_value=str(primary_value),
                    tolerance=f"abs<={price_tolerance}",
                    severity="WARNING",
                    reason=f"INDEX_OHLC_ROUNDING_WITHIN_TOLERANCE_{field_name.upper()}",
                    detected_at=detected_at,
                    secondary=secondary,
                    secondary_value=str(secondary_value),
                )
            )

    providers = {primary.provider, secondary.provider}
    if "tencent_kline" in providers:
        volume_tolerance = policy.volume_abs_tolerance_lot_source
        volume_label = "volume_abs_tolerance_lot_source"
    elif "tdx_local" in providers:
        volume_tolerance = policy.volume_abs_tolerance_tdx
        volume_label = "volume_abs_tolerance_tdx"
    else:
        volume_tolerance = policy.volume_abs_tolerance_default
        volume_label = "volume_abs_tolerance_default"

    if primary.volume is not None and secondary.volume is not None:
        volume_delta = abs(primary.volume - secondary.volume)
        if volume_delta > volume_tolerance:
            hard.append(
                _conflict(
                    primary,
                    field_name="volume",
                    primary_value=str(primary.volume),
                    tolerance=f"abs<={volume_tolerance}",
                    severity="CONFLICT",
                    reason="VOLUME_MISMATCH",
                    detected_at=detected_at,
                    secondary=secondary,
                    secondary_value=str(secondary.volume),
                )
            )
        elif volume_delta != _ZERO:
            soft.append(
                _conflict(
                    primary,
                    field_name="volume",
                    primary_value=str(primary.volume),
                    tolerance=f"abs<={volume_tolerance}",
                    severity="WARNING",
                    reason=f"VOLUME_DELTA_WITHIN_TOLERANCE({volume_label})",
                    detected_at=detected_at,
                    secondary=secondary,
                    secondary_value=str(secondary.volume),
                )
            )

    # A null amount means the provider omitted it; never treat it as zero.
    if primary.amount is not None and secondary.amount is not None:
        amount_delta = abs(primary.amount - secondary.amount)
        if "tdx_local" in providers:
            denominator = max(abs(primary.amount), abs(secondary.amount))
            relative_ok = (
                amount_delta == _ZERO
                if denominator == _ZERO
                else (amount_delta / denominator) <= policy.amount_rel_tolerance_tdx
            )
            amount_tolerance = f"rel<={policy.amount_rel_tolerance_tdx}"
            amount_label = "amount_rel_tolerance_tdx"
        else:
            relative_ok = amount_delta <= policy.amount_abs_tolerance_exact
            amount_tolerance = f"abs<={policy.amount_abs_tolerance_exact}"
            amount_label = "amount_abs_tolerance_exact"
        if not relative_ok:
            hard.append(
                _conflict(
                    primary,
                    field_name="amount",
                    primary_value=str(primary.amount),
                    tolerance=amount_tolerance,
                    severity="CONFLICT",
                    reason="AMOUNT_MISMATCH",
                    detected_at=detected_at,
                    secondary=secondary,
                    secondary_value=str(secondary.amount),
                )
            )
        elif amount_delta != _ZERO:
            soft.append(
                _conflict(
                    primary,
                    field_name="amount",
                    primary_value=str(primary.amount),
                    tolerance=amount_tolerance,
                    severity="WARNING",
                    reason=f"AMOUNT_DELTA_WITHIN_TOLERANCE({amount_label})",
                    detected_at=detected_at,
                    secondary=secondary,
                    secondary_value=str(secondary.amount),
                )
            )

    return hard, soft


def _verified_bar(bar: FeedDailyBar) -> FeedDailyBar:
    note = bar.quality_note
    if bar.quality_flag == "DEGRADED_AMOUNT_PRECISION":
        note = "DEGRADED_AMOUNT_PRECISION" if note is None else f"{note};DEGRADED_AMOUNT_PRECISION"
    return bar.model_copy(update={"quality_flag": "VERIFIED", "quality_note": note})


def reconcile_daily_bars(
    symbol: str,
    primary_bars: Sequence[FeedDailyBar],
    secondary_bars: Sequence[FeedDailyBar] = (),
    *,
    detected_at: datetime,
    today: date | None = None,
    policy: ReconciliationPolicy | None = None,
) -> ReconciliationOutcome:
    """Validate primary bars, quarantine conflicts, and cross-check overlaps.

    Primary bars are authoritative. Secondary bars only verify overlapping
    dates; a malformed secondary never corrupts a valid primary bar.
    """

    resolved_policy = ReconciliationPolicy() if policy is None else policy

    for bar in primary_bars:
        if bar.symbol != symbol:
            raise ValueError(f"Primary bar symbol {bar.symbol!r} does not match {symbol!r}")
    for bar in secondary_bars:
        if bar.symbol != symbol:
            raise ValueError(f"Secondary bar symbol {bar.symbol!r} does not match {symbol!r}")

    secondary_by_date: dict[date, FeedDailyBar] = {}
    for bar in secondary_bars:
        if bar.trade_date in secondary_by_date:
            raise ValueError(f"Duplicate secondary bar for {bar.trade_date.isoformat()}")
        secondary_by_date[bar.trade_date] = bar

    accepted: list[FeedDailyBar] = []
    isolated: list[FeedDailyBar] = []
    conflicts: list[ReconciliationConflict] = []
    compared_days = 0
    verified_days = 0

    for bar in primary_bars:
        sanity = validate_bar_sanity(bar, today=today, detected_at=detected_at)
        conflicts.extend(sanity)
        if any(issue.severity == "CONFLICT" for issue in sanity):
            isolated.append(bar.model_copy(update={"quality_flag": "CONFLICT_ISOLATED"}))
            continue

        secondary = secondary_by_date.get(bar.trade_date)
        if secondary is None:
            accepted.append(bar)
            continue

        secondary_sanity = validate_bar_sanity(secondary, today=today, detected_at=detected_at)
        if any(issue.severity == "CONFLICT" for issue in secondary_sanity):
            # The secondary is unusable, but the primary remains authoritative.
            for issue in secondary_sanity:
                conflicts.append(
                    ReconciliationConflict(
                        symbol=bar.symbol,
                        trade_date=bar.trade_date,
                        field_name=f"secondary:{issue.field_name}"[:_FIELD_NAME_LIMIT],
                        primary_provider=bar.provider,
                        primary_value=None,
                        secondary_provider=secondary.provider,
                        secondary_value=issue.primary_value,
                        tolerance=issue.tolerance,
                        severity="WARNING",
                        reason=f"SECONDARY_BAR_MALFORMED:{issue.reason}"[:_REASON_LIMIT],
                        detected_at=detected_at,
                        raw_cas_keys=issue.raw_cas_keys,
                    )
                )
            accepted.append(bar)
            continue

        compared_days += 1
        hard, soft = _compare_pair(bar, secondary, resolved_policy, detected_at)
        conflicts.extend(hard)
        conflicts.extend(soft)
        if hard:
            isolated.append(bar.model_copy(update={"quality_flag": "CONFLICT_ISOLATED"}))
        else:
            accepted.append(_verified_bar(bar))
            verified_days += 1

    return ReconciliationOutcome(
        symbol=symbol,
        accepted_bars=tuple(accepted),
        isolated_bars=tuple(isolated),
        conflicts=tuple(conflicts),
        compared_days=compared_days,
        verified_days=verified_days,
    )


def _scale_price(value: Decimal | None, factor: Decimal) -> Decimal | None:
    if value is None:
        return None
    return (value * factor).quantize(_ADJUSTED_QUANTUM)


def _select_factor(
    factors: Sequence[FeedAdjustFactor], trade_date: date
) -> FeedAdjustFactor | None:
    selected: FeedAdjustFactor | None = None
    for factor in factors:
        if factor.ex_dividend_date <= trade_date:
            selected = factor
        else:
            break
    return selected


def compute_adjusted_series(
    bars: Sequence[FeedDailyBar],
    factors: Sequence[FeedAdjustFactor],
    *,
    mode: Literal["QFQ", "HFQ"],
    as_of_date: date | None = None,
) -> tuple[FeedDailyBar, ...]:
    """Project an on-read, deterministic adjusted series from raw UNADJUSTED bars.

    Implements Baostock's multiplicative convention: for a trade date, the
    latest factor row with ``ex_dividend_date <= trade_date`` applies. ``HFQ``
    multiplies by that row's ``back_adjust_factor``. ``QFQ`` multiplies by
    ``fore_adjust_factor`` when ``as_of_date is None``, or computes a
    point-in-time forward factor ``back_factor(trade_date) / back_factor(as_of_date)``
    using only corporate actions with ``ex_dividend_date <= as_of_date`` to
    prevent look-ahead bias.
    """

    if mode not in ("QFQ", "HFQ"):
        raise ValueError(f"Unsupported adjustment mode {mode!r}")

    eligible = (
        [item for item in factors if item.ex_dividend_date <= as_of_date]
        if as_of_date is not None
        else list(factors)
    )
    ordered = sorted(eligible, key=lambda item: (item.ex_dividend_date, item.fetched_at))
    anchor_back = _ONE if not ordered else ordered[-1].back_adjust_factor
    qfq_fallback = _ONE / anchor_back

    def _factor_for_day(day: date) -> Decimal:
        selected = _select_factor(ordered, day)
        if mode == "HFQ":
            return _ONE if selected is None else selected.back_adjust_factor
        if as_of_date is not None:
            back_val = _ONE if selected is None else selected.back_adjust_factor
            return back_val / anchor_back
        return qfq_fallback if selected is None else selected.fore_adjust_factor

    adjusted: list[FeedDailyBar] = []
    for bar in bars:
        if bar.price_basis != "UNADJUSTED":
            raise ValueError("compute_adjusted_series requires UNADJUSTED input bars")
        if bar.status != "TRADED":
            adjusted.append(bar)
            continue

        factor = _factor_for_day(bar.trade_date)
        pre_close_factor = _factor_for_day(date.fromordinal(bar.trade_date.toordinal() - 1))
        derived_note = f"derived_{mode.lower()}_factor={factor}"
        merged_note = (
            derived_note if bar.quality_note is None else f"{bar.quality_note};{derived_note}"
        )

        adjusted.append(
            bar.model_copy(
                update={
                    "open": _scale_price(bar.open, factor),
                    "high": _scale_price(bar.high, factor),
                    "low": _scale_price(bar.low, factor),
                    "close": _scale_price(bar.close, factor),
                    "pre_close": _scale_price(bar.pre_close, pre_close_factor),
                    "price_basis": "ADJUSTED_DERIVED",
                    "quality_note": merged_note,
                }
            )
        )

    return tuple(adjusted)
