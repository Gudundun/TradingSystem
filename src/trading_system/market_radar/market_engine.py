"""IDEA-007 deterministic core computation engine (PROPOSED).

Scope
-----
Pure, deterministic computation for the IDEA-007 minimal candidate algorithm
defined by ``07-IDEA-007``, ``13-统一指标及数据字典`` and
``sources/P0-实施细则与预登记模板.md``.  This module performs no I/O, no
network access, no database access and reads no wall clock.  Every economic
threshold is injected through :class:`Idea007Config`; none of them is
calibrated or approved here.

Numeric policy
--------------
All arithmetic uses IEEE-754 ``float`` (Python ``float``).  The engine is
deterministic for a given Python build and input; tests compare with an
absolute tolerance of ``1e-9``.  This is a *research prototype*: it does not
claim Decimal-exact financial arithmetic, and TDX ``amount`` input is itself a
lossy float32 field.  See ``13-统一指标及数据字典`` for the stated precision
rules.

Three-valued logic
------------------
Every condition is ``TRUE`` / ``FALSE`` / ``UNKNOWN``.  ``UNKNOWN`` is never
silently converted to ``FALSE``: an AND with a ``FALSE`` operand is ``FALSE``,
but an AND whose only non-``TRUE`` operand is ``UNKNOWN`` stays ``UNKNOWN``.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from enum import Enum
from typing import Any, cast

__all__ = [
    "ANCHOR_WINDOW",
    "ANNUALIZATION",
    "NUMERIC_TOLERANCE",
    "W_LONG",
    "W_MID",
    "W_SHORT",
    "BreadthContext",
    "BreadthSnapshot",
    "DailyBar",
    "Eligibility",
    "FutureLabel",
    "Idea007Config",
    "LayerDay",
    "Metric",
    "Pivot",
    "PriceSeries",
    "Tri",
    "TriValue",
    "amount_rel_5_20",
    "build_market_assessment",
    "compute_breadth",
    "dd_w",
    "future_label",
    "ma_gap_w",
    "relative_return",
    "retest_volume_shrinking",
    "ret_w",
    "rv20",
    "run_bottom_layer",
    "to_jsonable",
    "tri_and",
    "tri_false",
    "tri_not",
    "tri_or",
    "tri_true",
    "tri_unknown",
]

ANNUALIZATION = 252
W_SHORT = 5
W_MID = 20
W_LONG = 60
ANCHOR_WINDOW = 20
NUMERIC_TOLERANCE = 1e-9

_LAYER_ORDER = ("L1", "L2", "L3")


# ---------------------------------------------------------------------------
# Three-valued logic
# ---------------------------------------------------------------------------
class Tri(Enum):
    TRUE = "TRUE"
    FALSE = "FALSE"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class TriValue:
    value: Tri
    reason: str | None = None
    metric_id: str | None = None
    detail: Mapping[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"value": self.value.value}
        if self.reason is not None:
            out["reason"] = self.reason
        if self.metric_id is not None:
            out["metric_id"] = self.metric_id
        if self.detail:
            out["detail"] = dict(self.detail)
        return out


def tri_true(
    reason: str | None = None,
    metric_id: str | None = None,
    detail: Mapping[str, Any] | None = None,
) -> TriValue:
    return TriValue(Tri.TRUE, reason, metric_id, detail)


def tri_false(
    reason: str | None = None,
    metric_id: str | None = None,
    detail: Mapping[str, Any] | None = None,
) -> TriValue:
    return TriValue(Tri.FALSE, reason, metric_id, detail)


def tri_unknown(
    reason: str,
    metric_id: str | None = None,
    detail: Mapping[str, Any] | None = None,
) -> TriValue:
    return TriValue(Tri.UNKNOWN, reason, metric_id, detail)


def tri_and(*items: TriValue) -> TriValue:
    """Kleene AND.  FALSE dominates; UNKNOWN survives unless a FALSE exists."""
    if not items:
        raise ValueError("tri_and requires at least one operand")
    false_items = [item for item in items if item.value is Tri.FALSE]
    if false_items:
        reasons = "; ".join(
            f"{item.metric_id or 'operand'}={item.reason or 'FALSE'}" for item in false_items
        )
        return tri_false(f"AND FALSE: {reasons}")
    unknown_items = [item for item in items if item.value is Tri.UNKNOWN]
    if unknown_items:
        reasons = "; ".join(
            f"{item.metric_id or 'operand'}: {item.reason or 'UNKNOWN'}" for item in unknown_items
        )
        return tri_unknown(f"AND UNKNOWN: {reasons}")
    return tri_true("all operands TRUE")


def tri_or(*items: TriValue) -> TriValue:
    """Kleene OR.  TRUE dominates; UNKNOWN survives unless a TRUE exists."""
    if not items:
        raise ValueError("tri_or requires at least one operand")
    if any(item.value is Tri.TRUE for item in items):
        return tri_true("at least one operand TRUE")
    unknown_items = [item for item in items if item.value is Tri.UNKNOWN]
    if unknown_items:
        reasons = "; ".join(
            f"{item.metric_id or 'operand'}: {item.reason or 'UNKNOWN'}" for item in unknown_items
        )
        return tri_unknown(f"OR UNKNOWN: {reasons}")
    return tri_false("all operands FALSE")


def tri_not(item: TriValue) -> TriValue:
    if item.value is Tri.TRUE:
        return tri_false(f"NOT({item.reason or 'TRUE'})", item.metric_id)
    if item.value is Tri.FALSE:
        return tri_true(f"NOT({item.reason or 'FALSE'})", item.metric_id)
    return tri_unknown(f"NOT(UNKNOWN): {item.reason or 'UNKNOWN'}", item.metric_id)


# ---------------------------------------------------------------------------
# Metrics and configuration
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Metric:
    """A numeric indicator with an explicit status and optional coverage."""

    metric_id: str
    value: float | None
    status: str
    reason: str | None = None
    coverage: float | None = None
    detail: Mapping[str, Any] | None = None

    def is_computed(self) -> bool:
        return self.status == "COMPUTED" and self.value is not None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "metric_id": self.metric_id,
            "value": self.value if self.value is None or math.isfinite(self.value) else None,
            "status": self.status,
        }
        if self.reason is not None:
            out["reason"] = self.reason
        if self.coverage is not None:
            out["coverage"] = self.coverage
        if self.detail:
            out["detail"] = dict(self.detail)
        return out


def _metric_missing(metric_id: str, reason: str) -> Metric:
    return Metric(metric_id, None, "MISSING", reason)


def _metric_undefined(metric_id: str, reason: str) -> Metric:
    return Metric(metric_id, None, "UNDEFINED", reason)


@dataclass(frozen=True)
class Idea007Config:
    """All thresholds are injected; none has a calibrated default.

    ``theta_*`` are fractions/ratios, ``k_pivot``/``k_confirm`` are trading-day
    integers, ``min_coverage`` is in [0, 1].  The caller is responsible for
    labelling the values as uncalibrated research candidates.
    """

    theta_dd: float
    theta_r5: float
    theta_r20: float
    theta_b: float
    theta_db: float
    theta_v: float
    theta_pb: float
    delta_low: float
    k_pivot: int
    k_confirm: int
    min_coverage: float
    # Optional per-symbol drawdown threshold overrides.  ``theta_dd`` remains
    # the global fallback, so existing callers are unchanged.
    theta_dd_by_symbol: Mapping[str, float] | None = None

    def theta_dd_for(self, symbol: str | None) -> float:
        """Return the drawdown threshold for ``symbol`` or the global fallback."""
        if symbol and self.theta_dd_by_symbol:
            value = self.theta_dd_by_symbol.get(symbol)
            if value is not None:
                return value
        return self.theta_dd

    def __post_init__(self) -> None:
        if not (self.theta_dd > 0):
            raise ValueError("theta_dd must be > 0")
        if self.theta_dd_by_symbol:
            for symbol, value in self.theta_dd_by_symbol.items():
                if not isinstance(value, float | int) or not math.isfinite(value) or value <= 0:
                    raise ValueError(f"theta_dd_by_symbol[{symbol!r}] must be a finite value > 0")
        if not (self.theta_v > 0):
            raise ValueError("theta_v must be > 0")
        if not (self.theta_pb > 0):
            raise ValueError("theta_pb must be > 0")
        if not (0.0 <= self.theta_b <= 1.0):
            raise ValueError("theta_b must be in [0, 1]")
        if not (0.0 <= self.min_coverage <= 1.0):
            raise ValueError("min_coverage must be in [0, 1]")
        if self.delta_low < 0:
            raise ValueError("delta_low must be >= 0")
        if not isinstance(self.k_pivot, int) or self.k_pivot < 1:
            raise ValueError("k_pivot must be an integer >= 1")
        if not isinstance(self.k_confirm, int) or self.k_confirm < 1:
            raise ValueError("k_confirm must be an integer >= 1")
        for name in ("theta_r5", "theta_r20", "theta_db"):
            value = getattr(self, name)
            if not math.isfinite(value):
                raise ValueError(f"{name} must be finite")

    def to_dict(self) -> dict[str, Any]:
        return {
            "theta_dd": self.theta_dd,
            "theta_r5": self.theta_r5,
            "theta_r20": self.theta_r20,
            "theta_b": self.theta_b,
            "theta_db": self.theta_db,
            "theta_v": self.theta_v,
            "theta_pb": self.theta_pb,
            "delta_low": self.delta_low,
            "k_pivot": self.k_pivot,
            "k_confirm": self.k_confirm,
            "min_coverage": self.min_coverage,
            "theta_dd_by_symbol": (
                dict(self.theta_dd_by_symbol) if self.theta_dd_by_symbol else None
            ),
            "calibration_status": "UNCALIBRATED",
        }


# ---------------------------------------------------------------------------
# Bars and price series
# ---------------------------------------------------------------------------
_BAR_STATUSES = frozenset({"TRADED", "SUSPENDED", "NO_DATA"})


@dataclass(frozen=True)
class DailyBar:
    trade_date: date
    close: float | None
    amount: float | None = None
    status: str = "TRADED"
    pre_close: float | None = None

    def __post_init__(self) -> None:
        if self.status not in _BAR_STATUSES:
            raise ValueError(f"unknown bar status {self.status!r}")
        if self.status == "TRADED":
            if self.close is None or not math.isfinite(self.close) or self.close <= 0:
                raise ValueError("TRADED bar requires a finite positive close")
        elif self.close is not None and (not math.isfinite(self.close) or self.close <= 0):
            raise ValueError("non-TRADED bar close must be None or finite positive")
        if self.amount is not None and (not math.isfinite(self.amount) or self.amount < 0):
            raise ValueError("amount must be finite and >= 0")
        if self.pre_close is not None and (
            not math.isfinite(self.pre_close) or self.pre_close <= 0
        ):
            raise ValueError("pre_close must be finite and > 0")


@dataclass(frozen=True)
class PriceSeries:
    bars: tuple[DailyBar, ...]
    code: str | None = None
    _index: dict[date, int] = field(init=False, repr=False, compare=False, default_factory=dict)

    def __post_init__(self) -> None:
        dates = [bar.trade_date for bar in self.bars]
        if dates != sorted(dates):
            raise ValueError("PriceSeries bars must be sorted by trade_date")
        if len(set(dates)) != len(dates):
            raise ValueError("PriceSeries bars must have unique trade_date")
        object.__setattr__(self, "_index", {d: i for i, d in enumerate(dates)})

    @property
    def dates(self) -> tuple[date, ...]:
        return tuple(bar.trade_date for bar in self.bars)

    def index_of(self, t: date) -> int | None:
        return self._index.get(t)

    def bar_at(self, t: date) -> DailyBar | None:
        i = self._index.get(t)
        return None if i is None else self.bars[i]

    def close_at(self, t: date) -> float | None:
        bar = self.bar_at(t)
        return None if bar is None else bar.close


def _valid_close(bar: DailyBar | None) -> bool:
    return (
        bar is not None
        and bar.status == "TRADED"
        and bar.close is not None
        and math.isfinite(bar.close)
        and bar.close > 0
    )


def _valid_amount(bar: DailyBar | None) -> bool:
    return (
        bar is not None and bar.amount is not None and math.isfinite(bar.amount) and bar.amount >= 0
    )


# ---------------------------------------------------------------------------
# Index / price indicators (position based internally, date based publicly)
# ---------------------------------------------------------------------------
def _ret_w_at(series: PriceSeries, i: int, w: int) -> Metric:
    metric_id = f"RET{w}"
    if i < w:
        return Metric(metric_id, None, "NOT_YET_OBSERVED", f"need {w + 1} prices")
    p0_bar = series.bars[i - w]
    p1_bar = series.bars[i]
    if not _valid_close(p0_bar) or not _valid_close(p1_bar):
        return _metric_missing(metric_id, "price missing/invalid in RET window")
    assert p0_bar.close is not None and p1_bar.close is not None
    return Metric(
        metric_id,
        p1_bar.close / p0_bar.close - 1.0,
        "COMPUTED",
        detail={
            "start_date": p0_bar.trade_date.isoformat(),
            "end_date": p1_bar.trade_date.isoformat(),
        },
    )


def ret_w(series: PriceSeries, t: date, w: int = W_MID) -> Metric:
    i = series.index_of(t)
    if i is None:
        return _metric_missing(f"RET{w}", "date not present in series")
    return _ret_w_at(series, i, w)


def _ma_gap_w_at(series: PriceSeries, i: int, w: int) -> Metric:
    metric_id = f"MA_GAP{w}"
    if i < w - 1:
        return Metric(metric_id, None, "NOT_YET_OBSERVED", f"need {w} prices")
    window = series.bars[i - w + 1 : i + 1]
    if any(not _valid_close(bar) for bar in window):
        return _metric_missing(
            metric_id, f"incomplete {w}-day window; suspension is not compressed"
        )
    closes = [bar.close for bar in window if bar.close is not None]
    mean = sum(closes) / w
    if mean <= 0:
        return _metric_undefined(metric_id, "non-positive mean price")
    current = series.bars[i].close
    assert current is not None
    return Metric(metric_id, current / mean - 1.0, "COMPUTED")


def ma_gap_w(series: PriceSeries, t: date, w: int = W_MID) -> Metric:
    i = series.index_of(t)
    if i is None:
        return _metric_missing(f"MA_GAP{w}", "date not present in series")
    return _ma_gap_w_at(series, i, w)


def _dd_w_at(series: PriceSeries, i: int, w: int) -> Metric:
    metric_id = f"DD{w}"
    if i < w - 1:
        return Metric(metric_id, None, "NOT_YET_OBSERVED", f"need {w} prices")
    window = series.bars[i - w + 1 : i + 1]
    if any(not _valid_close(bar) for bar in window):
        return _metric_missing(metric_id, f"incomplete {w}-day window")
    closes = [bar.close for bar in window if bar.close is not None]
    peak = max(closes)
    current = series.bars[i].close
    assert current is not None
    if peak <= 0:
        return _metric_undefined(metric_id, "non-positive window peak")
    return Metric(metric_id, current / peak - 1.0, "COMPUTED")


def dd_w(series: PriceSeries, t: date, w: int = W_LONG) -> Metric:
    i = series.index_of(t)
    if i is None:
        return _metric_missing(f"DD{w}", "date not present in series")
    return _dd_w_at(series, i, w)


def _rv20_at(series: PriceSeries, i: int) -> Metric:
    metric_id = "RV20"
    if i < 20:
        return Metric(metric_id, None, "NOT_YET_OBSERVED", "need 21 prices for 20 returns")
    prices = series.bars[i - 20 : i + 1]
    if any(not _valid_close(bar) for bar in prices):
        return _metric_missing(metric_id, "price missing/invalid in RV20 window")
    closes = [bar.close for bar in prices if bar.close is not None]
    returns = [closes[k] / closes[k - 1] - 1.0 for k in range(1, 21)]
    mean = sum(returns) / len(returns)
    variance = sum((r - mean) ** 2 for r in returns) / (len(returns) - 1)
    return Metric(metric_id, math.sqrt(variance) * math.sqrt(ANNUALIZATION), "COMPUTED")


def rv20(series: PriceSeries, t: date) -> Metric:
    i = series.index_of(t)
    if i is None:
        return _metric_missing("RV20", "date not present in series")
    return _rv20_at(series, i)


def _amount_rel_at(series: PriceSeries, i: int) -> Metric:
    """mean(A[t-4..t]) / mean(A[t-24..t-5]).

    The current day enters the numerator only.  The denominator is strictly
    the 20 days ending five trading days before t, so it can never overlap the
    recent five-day window.
    """
    metric_id = "AMOUNT_REL_5_20"
    if i < 24:
        return Metric(metric_id, None, "NOT_YET_OBSERVED", "need 25 amount observations")
    recent = series.bars[i - 4 : i + 1]
    base = series.bars[i - 24 : i - 4]
    if len(recent) != 5 or len(base) != 20:
        return _metric_missing(metric_id, "unexpected window length")
    if any(not _valid_amount(bar) for bar in recent + base):
        return _metric_missing(metric_id, "amount missing in recent/base window")
    recent_values = [bar.amount for bar in recent if bar.amount is not None]
    base_values = [bar.amount for bar in base if bar.amount is not None]
    recent_mean = sum(recent_values) / 5
    base_mean = sum(base_values) / 20
    if base_mean <= 0:
        return _metric_undefined(metric_id, "base-window mean amount is zero")
    return Metric(
        metric_id,
        recent_mean / base_mean,
        "COMPUTED",
        detail={
            "recent_mean": recent_mean,
            "base_mean": base_mean,
            "recent_dates": [bar.trade_date.isoformat() for bar in recent],
            "base_dates": [bar.trade_date.isoformat() for bar in base],
        },
    )


def amount_rel_5_20(series: PriceSeries, t: date) -> Metric:
    i = series.index_of(t)
    if i is None:
        return _metric_missing("AMOUNT_REL_5_20", "date not present in series")
    return _amount_rel_at(series, i)


def relative_return(ret_a: Metric, ret_b: Metric, metric_id: str = "RELATIVE_RETURN") -> Metric:
    """(1 + RET_A) / (1 + RET_B) - 1.  Not a percentage-point subtraction."""
    if not ret_a.is_computed() or not ret_b.is_computed():
        return _metric_missing(metric_id, "component RET is not computed")
    assert ret_a.value is not None and ret_b.value is not None
    denominator = 1.0 + ret_b.value
    if denominator <= 0:
        return _metric_undefined(metric_id, "1 + RET_B is non-positive")
    return Metric(
        metric_id,
        (1.0 + ret_a.value) / denominator - 1.0,
        "COMPUTED",
        detail={"ret_a": ret_a.value, "ret_b": ret_b.value},
    )


def _compare(metric: Metric, op: str, threshold: float, metric_id: str | None = None) -> TriValue:
    mid = metric_id or metric.metric_id
    if not metric.is_computed():
        return tri_unknown(
            f"{metric.metric_id} is {metric.status}: {metric.reason or 'no value'}",
            mid,
        )
    assert metric.value is not None
    value = metric.value
    if op == ">=":
        ok = value >= threshold
    elif op == ">":
        ok = value > threshold
    elif op == "<=":
        ok = value <= threshold
    elif op == "<":
        ok = value < threshold
    else:  # pragma: no cover - programming error
        raise ValueError(f"unsupported operator {op!r}")
    return TriValue(
        Tri.TRUE if ok else Tri.FALSE,
        f"{metric.metric_id}={value:.10g} {op} {threshold:.10g}",
        mid,
        {"value": value, "operator": op, "threshold": threshold},
    )


# ---------------------------------------------------------------------------
# Breadth
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Eligibility:
    """Listing window as known to the caller.

    ``last_listed=None`` means "still listed within the study window".  The
    engine never infers a last-listed date from future bars, so passing a
    survivorship-biased universe is the caller's explicit responsibility.
    """

    first_listed: date
    last_listed: date | None = None

    def is_eligible(self, t: date) -> bool:
        return self.first_listed <= t and (self.last_listed is None or t <= self.last_listed)


@dataclass(frozen=True)
class BreadthContext:
    calendar: tuple[date, ...]
    stock_bars: Mapping[str, Mapping[date, DailyBar]]
    eligibility: Mapping[str, Eligibility]

    def __post_init__(self) -> None:
        if list(self.calendar) != sorted(self.calendar):
            raise ValueError("calendar must be sorted")
        if len(set(self.calendar)) != len(self.calendar):
            raise ValueError("calendar must be unique")
        object.__setattr__(self, "_calendar_index", {d: i for i, d in enumerate(self.calendar)})

    _calendar_index: dict[date, int] = field(
        init=False, repr=False, compare=False, default_factory=dict
    )

    def calendar_index(self, t: date) -> int | None:
        return self._calendar_index.get(t)


@dataclass(frozen=True)
class BreadthSnapshot:
    as_of: date
    status: str
    n_listed: int
    n_traded: int
    n_suspended: int
    n_no_data: int
    n_valid_return: int
    n_return_eligible: int
    n_valid_ma20: int
    n_ma20_eligible: int
    coverage_return: float | None
    coverage_ma20: float | None
    adv_share: Metric
    above_ma20: Metric
    down_breadth: Metric
    reason: str | None = None
    n_resume_without_pre_close: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "as_of": self.as_of.isoformat(),
            "status": self.status,
            "n_listed": self.n_listed,
            "n_traded": self.n_traded,
            "n_suspended": self.n_suspended,
            "n_no_data": self.n_no_data,
            "n_resume_without_pre_close": self.n_resume_without_pre_close,
            "n_valid_return": self.n_valid_return,
            "n_return_eligible": self.n_return_eligible,
            "n_valid_ma20": self.n_valid_ma20,
            "n_ma20_eligible": self.n_ma20_eligible,
            "coverage_return": self.coverage_return,
            "coverage_ma20": self.coverage_ma20,
            "ADV_SHARE": self.adv_share.to_dict(),
            "ABOVE_MA20": self.above_ma20.to_dict(),
            "DOWN_BREADTH": self.down_breadth.to_dict(),
            "reason": self.reason,
        }


def _unknown_breadth(t: date, reason: str) -> BreadthSnapshot:
    return BreadthSnapshot(
        as_of=t,
        status="UNKNOWN",
        n_listed=0,
        n_traded=0,
        n_suspended=0,
        n_no_data=0,
        n_valid_return=0,
        n_return_eligible=0,
        n_valid_ma20=0,
        n_ma20_eligible=0,
        coverage_return=None,
        coverage_ma20=None,
        adv_share=Metric("ADV_SHARE", None, "UNKNOWN", reason),
        above_ma20=Metric("ABOVE_MA20", None, "UNKNOWN", reason),
        down_breadth=Metric("DOWN_BREADTH", None, "UNKNOWN", reason),
        reason=reason,
    )


def compute_breadth(
    ctx: BreadthContext,
    t: date,
    config: Idea007Config,
    *,
    assume_adjusted_series: bool = False,
) -> BreadthSnapshot:
    """Compute breadth at ``t`` using only bars dated <= ``t``.

    Denominator rules (from ``13-统一指标及数据字典`` and P0 vector 2):

    * ``N_listed`` = all eligible symbols at t.
    * Known suspensions leave the *return/MA20 eligibility* denominator but
      stay in ``N_listed``.
    * A symbol with no bar at t is NO_DATA and stays in the denominator.
    * Flat returns stay in the ADV_SHARE denominator.

    ``assume_adjusted_series`` gates the only unsafe case: a TRADED bar whose
    immediately previous trading day is SUSPENDED/missing and whose
    ``pre_close`` is absent.  Without an explicit adjusted-series declaration,
    the engine refuses to walk back to an older raw close (a corporate action
    across the suspension would otherwise look like a fake crash) and records
    the symbol in ``n_resume_without_pre_close``.  The symbol stays in the
    return-eligibility denominator, so the coverage loss is visible.
    """
    i = ctx.calendar_index(t)
    if i is None:
        return _unknown_breadth(t, "date not present in breadth calendar")

    eligible = [sym for sym, elig in ctx.eligibility.items() if elig.is_eligible(t)]
    n_listed = len(eligible)
    n_traded = 0
    n_suspended = 0
    n_no_data = 0
    n_resume_without_pre_close = 0
    valid_returns: list[float] = []
    n_valid_ma20 = 0
    above_ma20 = 0

    for sym in eligible:
        bars = ctx.stock_bars.get(sym, {})
        bar = bars.get(t)
        if bar is None:
            n_no_data += 1
            continue
        if bar.status == "SUSPENDED":
            n_suspended += 1
            continue
        if bar.status != "TRADED" or not _valid_close(bar):
            n_no_data += 1
            continue
        n_traded += 1

        # Valid return: explicit pre_close first; otherwise only the
        # immediately previous trading day is safe.  Walking back across a
        # suspension can turn a corporate action into a fake crash unless the
        # caller explicitly declares an adjusted series.
        pre_close = bar.pre_close
        resume_without_pre_close = False
        if pre_close is None:
            prev_bar = bars.get(ctx.calendar[i - 1]) if i > 0 else None
            if prev_bar is not None and prev_bar.status == "TRADED" and _valid_close(prev_bar):
                pre_close = prev_bar.close
            elif i > 0:
                if assume_adjusted_series:
                    j = i - 2
                    while j >= 0:
                        earlier = bars.get(ctx.calendar[j])
                        if (
                            earlier is not None
                            and earlier.status == "TRADED"
                            and _valid_close(earlier)
                        ):
                            pre_close = earlier.close
                            break
                        j -= 1
                else:
                    resume_without_pre_close = True
                    n_resume_without_pre_close += 1
        if (
            pre_close is not None
            and pre_close > 0
            and bar.close is not None
            and not resume_without_pre_close
        ):
            valid_returns.append(bar.close / pre_close - 1.0)

        # MA20: exactly the 20 calendar trading days ending at t, all TRADED.
        if i >= W_MID - 1:
            window = [bars.get(ctx.calendar[j]) for j in range(i - W_MID + 1, i + 1)]
            if all(_valid_close(w) for w in window):
                n_valid_ma20 += 1
                closes = [w.close for w in window if w is not None and w.close is not None]
                mean = sum(closes) / W_MID
                if bar.close is not None and bar.close > mean:
                    above_ma20 += 1

    n_return_eligible = n_listed - n_suspended
    n_ma20_eligible = n_listed - n_suspended
    coverage_return = len(valid_returns) / n_return_eligible if n_return_eligible > 0 else None
    coverage_ma20 = n_valid_ma20 / n_ma20_eligible if n_ma20_eligible > 0 else None

    def _coverage_gate(coverage: float | None) -> tuple[bool, str | None]:
        if coverage is None:
            return False, "eligibility denominator is zero"
        if coverage < config.min_coverage:
            return False, (f"coverage {coverage:.4f} < min_coverage {config.min_coverage:.4f}")
        return True, None

    return_ok, return_gate_reason = _coverage_gate(coverage_return)
    ma_ok, ma_gate_reason = _coverage_gate(coverage_ma20)

    if n_return_eligible == 0:
        adv_share = _metric_undefined("ADV_SHARE", "no return-eligible stocks")
        down_breadth = _metric_undefined("DOWN_BREADTH", "no return-eligible stocks")
    elif not return_ok:
        adv_share = Metric("ADV_SHARE", None, "UNKNOWN", return_gate_reason, coverage_return)
        down_breadth = Metric("DOWN_BREADTH", None, "UNKNOWN", return_gate_reason, coverage_return)
    else:
        denominator = len(valid_returns)
        up = sum(1 for r in valid_returns if r > 0)
        down = sum(1 for r in valid_returns if r < 0)
        if denominator == 0:
            adv_share = _metric_undefined("ADV_SHARE", "zero valid returns")
            down_breadth = _metric_undefined("DOWN_BREADTH", "zero valid returns")
        else:
            adv_share = Metric(
                "ADV_SHARE",
                up / denominator,
                "COMPUTED",
                coverage=coverage_return,
                detail={"up": up, "flat": denominator - up - down, "down": down},
            )
            down_breadth = Metric(
                "DOWN_BREADTH",
                down / denominator,
                "COMPUTED",
                coverage=coverage_return,
                detail={"up": up, "flat": denominator - up - down, "down": down},
            )

    if n_ma20_eligible == 0:
        above_metric = _metric_undefined("ABOVE_MA20", "no MA20-eligible stocks")
    elif not ma_ok:
        above_metric = Metric("ABOVE_MA20", None, "UNKNOWN", ma_gate_reason, coverage_ma20)
    elif n_valid_ma20 == 0:
        above_metric = _metric_undefined("ABOVE_MA20", "zero valid MA20 observations")
    else:
        above_metric = Metric(
            "ABOVE_MA20",
            above_ma20 / n_valid_ma20,
            "COMPUTED",
            coverage=coverage_ma20,
            detail={"above": above_ma20, "valid_ma20": n_valid_ma20},
        )

    statuses = {adv_share.status, above_metric.status}
    if statuses <= {"COMPUTED"}:
        status = "OK"
    elif "COMPUTED" in statuses:
        status = "PARTIAL"
    else:
        status = "UNKNOWN"

    return BreadthSnapshot(
        as_of=t,
        status=status,
        n_listed=n_listed,
        n_traded=n_traded,
        n_suspended=n_suspended,
        n_no_data=n_no_data,
        n_valid_return=len(valid_returns),
        n_return_eligible=n_return_eligible,
        n_valid_ma20=n_valid_ma20,
        n_ma20_eligible=n_ma20_eligible,
        coverage_return=coverage_return,
        coverage_ma20=coverage_ma20,
        adv_share=adv_share,
        above_ma20=above_metric,
        down_breadth=down_breadth,
        reason=None,
        n_resume_without_pre_close=n_resume_without_pre_close,
    )


# ---------------------------------------------------------------------------
# Future labels (evaluation only; never part of the causal state)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class FutureLabel:
    status: str
    horizon: int
    t: date
    theta_ret: float
    theta_loss: float
    r_h: float | None = None
    mae_h: float | None = None
    mfe_h: float | None = None
    y_h: int | None = None
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "status": self.status,
            "horizon": self.horizon,
            "t": self.t.isoformat(),
            "theta_ret": self.theta_ret,
            "theta_loss": self.theta_loss,
            "R_H": self.r_h,
            "MAE_H": self.mae_h,
            "MFE_H": self.mfe_h,
            "Y_H": self.y_h,
        }
        if self.reason is not None:
            out["reason"] = self.reason
        return out


def future_label(
    series: PriceSeries,
    t: date,
    horizon: int,
    theta_ret: float,
    theta_loss: float,
) -> FutureLabel:
    """Evaluate ``Y_H = 1 iff R_H > theta_ret AND MAE_H > -theta_loss``.

    Uses prices strictly after ``t``.  Past RET20 is never substituted for the
    future return.  Immature windows are RIGHT_CENSORED; missing path prices
    are RESULT_MISSING and are never filled with zero.
    """
    if horizon < 1:
        raise ValueError("horizon must be >= 1")
    i = series.index_of(t)
    if i is None:
        return FutureLabel(
            "RESULT_MISSING", horizon, t, theta_ret, theta_loss, reason="t not in series"
        )
    p0_bar = series.bars[i]
    if not _valid_close(p0_bar):
        return FutureLabel(
            "RESULT_MISSING", horizon, t, theta_ret, theta_loss, reason="P_t missing/invalid"
        )
    if i + horizon >= len(series.bars):
        return FutureLabel(
            "RIGHT_CENSORED", horizon, t, theta_ret, theta_loss, reason="window not mature"
        )
    path = series.bars[i + 1 : i + horizon + 1]
    if any(not _valid_close(bar) for bar in path):
        return FutureLabel(
            "RESULT_MISSING",
            horizon,
            t,
            theta_ret,
            theta_loss,
            reason="missing/invalid price inside future path",
        )
    assert p0_bar.close is not None
    p0 = p0_bar.close
    ratios = [bar.close / p0 - 1.0 for bar in path if bar.close is not None]
    r_h = ratios[-1]
    mae_h = min(ratios)
    mfe_h = max(ratios)
    y_h = 1 if (r_h > theta_ret and mae_h > -theta_loss) else 0
    return FutureLabel(
        "OK", horizon, t, theta_ret, theta_loss, r_h=r_h, mae_h=mae_h, mfe_h=mfe_h, y_h=y_h
    )


# ---------------------------------------------------------------------------
# Bottom-layer state machine
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Pivot:
    kind: str
    candidate_index: int
    candidate_date: date
    value: float
    confirmed_index: int
    confirmed_at: date

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "candidate_date": self.candidate_date.isoformat(),
            "value": self.value,
            "confirmed_at": self.confirmed_at.isoformat(),
        }


@dataclass(frozen=True)
class LayerDay:
    as_of: date
    index_position: int
    drawdown: TriValue
    rebound: TriValue
    trend: TriValue
    breadth: TriValue
    volume_support: TriValue
    episode_active: bool
    episode_id: int | None
    episode_pre_peak: float | None
    anchor_low: float | None
    anchor_held: TriValue
    retest_status: str
    retest_start_date: date | None
    retest_min_close: float | None
    retest_min_date: date | None
    retest_confirmed_at: date | None
    retest_volume_shrinking: TriValue
    retest_volume_end_date: date | None
    pivot_low: Pivot | None
    pivot_high: Pivot | None
    hh_hl: TriValue
    hh_hl_status: str
    l1: TriValue
    l2: TriValue
    l3: TriValue
    state_candidate: str | None
    confirmed_state: str | None
    confirmed_state_at: date | None
    confirmed_at: Mapping[str, date]
    episode_closed_today: bool
    episode_close_reason: str | None
    risk_axes: Mapping[str, Metric]
    breadth_snapshot: BreadthSnapshot | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "as_of": self.as_of.isoformat(),
            "episode_active": self.episode_active,
            "episode_id": self.episode_id,
            "episode_pre_peak": self.episode_pre_peak,
            "anchor_low": self.anchor_low,
            "anchor_held": self.anchor_held.to_dict(),
            "retest_status": self.retest_status,
            "retest_start_date": (
                self.retest_start_date.isoformat() if self.retest_start_date else None
            ),
            "retest_min_close": self.retest_min_close,
            "retest_min_date": self.retest_min_date.isoformat() if self.retest_min_date else None,
            "retest_confirmed_at": (
                self.retest_confirmed_at.isoformat() if self.retest_confirmed_at else None
            ),
            "retest_volume_shrinking": self.retest_volume_shrinking.to_dict(),
            "retest_volume_end_date": (
                self.retest_volume_end_date.isoformat() if self.retest_volume_end_date else None
            ),
            "pivot_low": self.pivot_low.to_dict() if self.pivot_low else None,
            "pivot_high": self.pivot_high.to_dict() if self.pivot_high else None,
            "hh_hl": self.hh_hl.to_dict(),
            "hh_hl_status": self.hh_hl_status,
            "L1": self.l1.to_dict(),
            "L2": self.l2.to_dict(),
            "L3": self.l3.to_dict(),
            "state_candidate": self.state_candidate,
            "confirmed_state": self.confirmed_state,
            "confirmed_state_at": (
                self.confirmed_state_at.isoformat() if self.confirmed_state_at else None
            ),
            "confirmed_at": {k: v.isoformat() for k, v in self.confirmed_at.items()},
            "episode_closed_today": self.episode_closed_today,
            "episode_close_reason": self.episode_close_reason,
            "drawdown": self.drawdown.to_dict(),
            "rebound": self.rebound.to_dict(),
            "trend": self.trend.to_dict(),
            "breadth": self.breadth.to_dict(),
            "volume_support": self.volume_support.to_dict(),
            "risk_axes": {k: v.to_dict() for k, v in self.risk_axes.items()},
            "coverage": self.breadth_snapshot.to_dict() if self.breadth_snapshot else None,
        }


def _daily_return_at(series: PriceSeries, k: int) -> float | None:
    if k < 1:
        return None
    prev_bar = series.bars[k - 1]
    cur_bar = series.bars[k]
    if not _valid_close(prev_bar) or not _valid_close(cur_bar):
        return None
    assert prev_bar.close is not None and cur_bar.close is not None
    return cur_bar.close / prev_bar.close - 1.0


def _pivot_value(series: PriceSeries, d: int, k: int, kind: str) -> float | None:
    """Return the pivot value if ``d`` is the earliest extreme in [d-k, d+k]."""
    if d - k < 0 or d + k >= len(series.bars):
        return None
    window = series.bars[d - k : d + k + 1]
    if any(not _valid_close(bar) for bar in window):
        return None
    closes = [bar.close for bar in window if bar.close is not None]
    if kind == "LOW":
        target = min(closes)
    elif kind == "HIGH":
        target = max(closes)
    else:  # pragma: no cover
        raise ValueError(f"unknown pivot kind {kind!r}")
    if closes[k] != target:
        return None
    earliest = next(idx for idx, value in enumerate(closes) if value == target)
    if earliest != k:
        return None
    return target


def retest_volume_shrinking(
    series: PriceSeries,
    episode_start_i: int,
    retest_start_i: int,
    current_i: int,
) -> TriValue:
    """Compare down-day amount inside the retest with up-day amount before it.

    Only already observed days are used.  If either set is empty, or any
    return/amount is missing, the result is UNKNOWN (never FALSE).
    """
    down_amounts: list[float] = []
    up_amounts: list[float] = []
    for k in range(retest_start_i, current_i + 1):
        r = _daily_return_at(series, k)
        amount = series.bars[k].amount
        if r is None or amount is None:
            return tri_unknown("return or amount missing in retest volume window", "RETEST_VOLUME")
        if r < 0:
            down_amounts.append(amount)
    for k in range(episode_start_i, retest_start_i):
        r = _daily_return_at(series, k)
        amount = series.bars[k].amount
        if r is None or amount is None:
            return tri_unknown("return or amount missing in retest volume window", "RETEST_VOLUME")
        if r > 0:
            up_amounts.append(amount)
    if not down_amounts or not up_amounts:
        return tri_unknown("empty down-day or up-day amount set", "RETEST_VOLUME")
    mean_down = sum(down_amounts) / len(down_amounts)
    mean_up = sum(up_amounts) / len(up_amounts)
    return TriValue(
        Tri.TRUE if mean_down < mean_up else Tri.FALSE,
        f"mean_down={mean_down:.10g}, mean_up={mean_up:.10g}",
        "RETEST_VOLUME",
        {
            "mean_down_amount": mean_down,
            "mean_up_amount": mean_up,
            "down_days": len(down_amounts),
            "up_days": len(up_amounts),
        },
    )


def run_bottom_layer(
    series: PriceSeries,
    config: Idea007Config,
    *,
    breadth_ctx: BreadthContext | None = None,
    assume_adjusted_series: bool = False,
    breadth_provider: Callable[[date], BreadthSnapshot] | None = None,
) -> list[LayerDay]:
    """Run the causal L1/L2/L3 state machine over ``series``.

    The returned list has one entry per trading day.  Every entry uses only
    bars at or before that day.  Breadth, when supplied, is computed from
    ``breadth_ctx`` with the same restriction.
    """
    out: list[LayerDay] = []
    breadth_cache: dict[date, BreadthSnapshot] = {}

    episode_active = False
    episode_id = 0
    episode_start_i: int | None = None
    anchor_low: float | None = None
    anchor_held = tri_unknown("no active episode")
    anchor_broken = False
    running_peak: float | None = None
    retest_status = "NONE"
    retest_start_i: int | None = None
    retest_min_close: float | None = None
    retest_min_i: int | None = None
    retest_confirmed_at: date | None = None
    retest_confirmed_i: int | None = None
    episode_pre_peak: float | None = None
    episode_close_reason: str | None = None

    pivot_lows: list[Pivot] = []
    pivot_highs: list[Pivot] = []

    streak = {layer: 0 for layer in _LAYER_ORDER}
    false_streak = {layer: 0 for layer in _LAYER_ORDER}
    confirmed_flag = {layer: False for layer in _LAYER_ORDER}
    confirmed_at: dict[str, date] = {}

    def _get_breadth(t: date) -> BreadthSnapshot | None:
        if breadth_provider is not None:
            return breadth_provider(t)
        if breadth_ctx is None:
            return None
        if t not in breadth_cache:
            breadth_cache[t] = compute_breadth(
                breadth_ctx,
                t,
                config,
                assume_adjusted_series=assume_adjusted_series,
            )
        return breadth_cache[t]

    def _breadth_change(t: date) -> Metric:
        if breadth_ctx is None:
            return Metric("BREADTH_CHANGE_5", None, "UNKNOWN", "breadth input not provided")
        i_cal = breadth_ctx.calendar_index(t)
        if i_cal is None:
            return _metric_missing("BREADTH_CHANGE_5", "date not in breadth calendar")
        if i_cal < W_SHORT:
            return Metric("BREADTH_CHANGE_5", None, "NOT_YET_OBSERVED", "need 5 prior days")
        prev_t = breadth_ctx.calendar[i_cal - W_SHORT]
        cur = _get_breadth(t)
        prev = _get_breadth(prev_t)
        assert cur is not None and prev is not None
        if not cur.above_ma20.is_computed() or not prev.above_ma20.is_computed():
            return Metric(
                "BREADTH_CHANGE_5",
                None,
                "UNKNOWN",
                "ABOVE_MA20 not computed at t or t-5",
            )
        assert cur.above_ma20.value is not None and prev.above_ma20.value is not None
        return Metric(
            "BREADTH_CHANGE_5",
            cur.above_ma20.value - prev.above_ma20.value,
            "COMPUTED",
            detail={
                "above_ma20_t": cur.above_ma20.value,
                "above_ma20_t_minus_5": prev.above_ma20.value,
            },
        )

    for i, bar in enumerate(series.bars):
        t = bar.trade_date
        close = bar.close
        valid_close = _valid_close(bar)

        m_ret5 = _ret_w_at(series, i, W_SHORT)
        m_ret20 = _ret_w_at(series, i, W_MID)
        m_dd60 = _dd_w_at(series, i, W_LONG)
        m_ma20 = _ma_gap_w_at(series, i, W_MID)
        m_rv20 = _rv20_at(series, i)
        m_amount = _amount_rel_at(series, i)

        drawdown = _compare(
            m_dd60, "<=", -config.theta_dd_for(getattr(series, "code", None)), "DRAWDOWN"
        )
        rebound = _compare(m_ret5, ">=", config.theta_r5, "REBOUND")
        trend = tri_and(
            _compare(m_ma20, ">", 0.0, "TREND_MA_GAP20"),
            _compare(m_ret20, ">=", config.theta_r20, "TREND_RET20"),
        )
        volume_support = _compare(m_amount, ">=", config.theta_v, "VOLUME_SUPPORT")

        breadth_snap = _get_breadth(t)
        if breadth_snap is None:
            breadth_tri = tri_unknown("breadth input not provided")
        else:
            breadth_tri = tri_and(
                _compare(breadth_snap.above_ma20, ">=", config.theta_b, "BREADTH_LEVEL"),
                _compare(_breadth_change(t), ">=", config.theta_db, "BREADTH_CHANGE"),
            )

        # --- pivots confirmed exactly at i = candidate + k_pivot -----------
        if i >= 2 * config.k_pivot:
            d = i - config.k_pivot
            low_value = _pivot_value(series, d, config.k_pivot, "LOW")
            if low_value is not None:
                pivot_lows.append(Pivot("LOW", d, series.bars[d].trade_date, low_value, i, t))
            high_value = _pivot_value(series, d, config.k_pivot, "HIGH")
            if high_value is not None:
                pivot_highs.append(Pivot("HIGH", d, series.bars[d].trade_date, high_value, i, t))

        if len(pivot_lows) >= 2 and len(pivot_highs) >= 2:
            higher_high = pivot_highs[-1].value > pivot_highs[-2].value
            higher_low = pivot_lows[-1].value > pivot_lows[-2].value
            hh_hl = (
                tri_true(
                    f"HH={higher_high}, HL={higher_low}",
                    "HH_HL",
                    {
                        "last_two_highs": [pivot_highs[-2].value, pivot_highs[-1].value],
                        "last_two_lows": [pivot_lows[-2].value, pivot_lows[-1].value],
                    },
                )
                if (higher_high and higher_low)
                else tri_false(f"HH={higher_high}, HL={higher_low}", "HH_HL")
            )
            hh_hl_status = "COMPUTED"
        else:
            hh_hl = tri_unknown(
                "NOT_YET_OBSERVED: fewer than two confirmed pivot highs/lows", "HH_HL"
            )
            hh_hl_status = "NOT_YET_OBSERVED"

        # --- episode start -------------------------------------------------
        if not episode_active and drawdown.value is Tri.TRUE and rebound.value is Tri.TRUE:
            if i >= ANCHOR_WINDOW - 1:
                window = series.bars[i - ANCHOR_WINDOW + 1 : i + 1]
                if all(_valid_close(w) for w in window):
                    closes = [w.close for w in window if w.close is not None]
                    episode_active = True
                    episode_id += 1
                    episode_start_i = i
                    anchor_low = min(closes)
                    anchor_held = tri_true("anchor observed at episode start", "ANCHOR_HELD")
                    anchor_broken = False
                    running_peak = close
                    retest_status = "NONE"
                    retest_start_i = None
                    retest_min_close = None
                    retest_min_i = None
                    retest_confirmed_at = None
                    retest_confirmed_i = None
                    pre_window = series.bars[max(0, i - W_LONG) : i]
                    pre_closes = [
                        b.close for b in pre_window if _valid_close(b) and b.close is not None
                    ]
                    episode_pre_peak = max(pre_closes) if pre_closes else None
                    episode_close_reason = None

        # --- episode maintenance -------------------------------------------
        if episode_active and anchor_low is not None:
            if valid_close and close is not None:
                if running_peak is None or close > running_peak:
                    running_peak = close
                threshold = anchor_low * (1.0 - config.delta_low)
                if close < threshold:
                    anchor_broken = True
                    anchor_held = tri_false(
                        f"close {close:.10g} < anchor_low*(1-delta_low) {threshold:.10g}",
                        "ANCHOR_HELD",
                    )
                elif not anchor_broken:
                    anchor_held = tri_true(f"close {close:.10g} >= {threshold:.10g}", "ANCHOR_HELD")

                if retest_status == "NONE" and running_peak is not None:
                    if close / running_peak - 1.0 <= -config.theta_pb:
                        retest_status = "PENDING"
                        retest_start_i = i
                        retest_min_close = close
                        retest_min_i = i

                if retest_status == "PENDING":
                    if retest_min_close is None or close < retest_min_close:
                        retest_min_close = close
                        retest_min_i = i
                    if anchor_broken:
                        retest_status = "FAILED"
                    elif (
                        retest_start_i is not None
                        and i - retest_start_i >= config.k_confirm
                        and retest_min_close is not None
                    ):
                        retest_floor = anchor_low * (1.0 - config.delta_low)
                        if retest_min_close >= retest_floor and close > retest_min_close:
                            retest_status = "CONFIRMED"
                            retest_confirmed_at = t
                            retest_confirmed_i = i

        # --- retest volume comparison --------------------------------------
        if not episode_active or episode_start_i is None or retest_start_i is None:
            volume_shrinking = tri_unknown(
                "NOT_YET_OBSERVED: retest window not available", "RETEST_VOLUME"
            )
        else:
            volume_end_i = retest_confirmed_i if retest_confirmed_i is not None else i
            volume_shrinking = retest_volume_shrinking(
                series, episode_start_i, retest_start_i, volume_end_i
            )

        # --- layer candidates ----------------------------------------------
        candidate_active = episode_active and not anchor_broken
        active_tri = (
            tri_true("episode active", "EPISODE_ACTIVE")
            if candidate_active
            else tri_false(
                "anchor broken" if anchor_broken else "no active episode",
                "EPISODE_ACTIVE",
            )
        )
        if not episode_active:
            retest_tri = tri_false("no active episode", "RETEST")
        elif anchor_broken:
            retest_tri = tri_false("anchor invalidated", "RETEST")
        elif retest_status == "CONFIRMED":
            retest_tri = tri_true("retest confirmed", "RETEST")
        elif retest_status == "FAILED":
            retest_tri = tri_false("retest failed", "RETEST")
        elif retest_status == "PENDING":
            retest_tri = tri_unknown("retest pending", "RETEST")
        else:
            retest_tri = tri_unknown("NOT_YET_OBSERVED: no retest yet", "RETEST")

        confirmed_l2 = (
            tri_true("L2 already confirmed", "CONFIRMED_L2")
            if confirmed_flag["L2"]
            else tri_false("L2 not confirmed", "CONFIRMED_L2")
        )
        confirmed_l3 = (
            tri_true("L3 already confirmed", "CONFIRMED_L3")
            if confirmed_flag["L3"]
            else tri_false("L3 not confirmed", "CONFIRMED_L3")
        )

        l1 = tri_and(active_tri, rebound, tri_not(confirmed_l2), tri_not(confirmed_l3))
        l2 = tri_and(active_tri, retest_tri, breadth_tri, volume_shrinking)
        l3 = tri_and(trend, hh_hl, breadth_tri, volume_support)

        state_candidate = None
        for layer, value in (("L3", l3), ("L2", l2), ("L1", l1)):
            if value.value is Tri.TRUE:
                state_candidate = layer
                break

        # --- update confirmation streaks -----------------------------------
        for layer, candidate in (("L1", l1), ("L2", l2), ("L3", l3)):
            if candidate.value is Tri.TRUE:
                streak[layer] += 1
                false_streak[layer] = 0
            elif candidate.value is Tri.FALSE:
                false_streak[layer] += 1
                streak[layer] = 0
            else:
                streak[layer] = 0
                false_streak[layer] = 0
            if streak[layer] >= config.k_confirm and not confirmed_flag[layer]:
                confirmed_flag[layer] = True
                confirmed_at[layer] = t
            if confirmed_flag[layer] and false_streak[layer] >= config.k_confirm:
                confirmed_flag[layer] = False

        # Severe veto: an anchor break is an immediate failure close.
        # Both confirmed bottom-layer flags and their streaks are cleared.
        if anchor_broken:
            for layer in ("L1", "L2"):
                confirmed_flag[layer] = False
                streak[layer] = 0
                false_streak[layer] = 0
        if not valid_close:
            for layer in _LAYER_ORDER:
                confirmed_flag[layer] = False

        confirmed_state = None
        for layer in ("L3", "L2", "L1"):
            if confirmed_flag[layer]:
                confirmed_state = layer
                break

        risk_axes: dict[str, Metric] = {
            "RET5": m_ret5,
            "RET20": m_ret20,
            "DD60": m_dd60,
            "RV20": m_rv20,
            "MA_GAP20": m_ma20,
            "AMOUNT_REL_5_20": m_amount,
        }
        if breadth_snap is not None:
            risk_axes["ADV_SHARE"] = breadth_snap.adv_share
            risk_axes["ABOVE_MA20"] = breadth_snap.above_ma20
            risk_axes["DOWN_BREADTH"] = breadth_snap.down_breadth
            risk_axes["BREADTH_CHANGE_5"] = _breadth_change(t)

        episode_closed_today = False
        if episode_active:
            if anchor_broken:
                episode_closed_today = True
                episode_close_reason = "ANCHOR_BROKEN"
            elif confirmed_flag["L3"]:
                episode_closed_today = True
                episode_close_reason = "L3_CONFIRMED"
            elif episode_pre_peak is not None and close is not None and close >= episode_pre_peak:
                episode_closed_today = True
                episode_close_reason = "PRE_PEAK_RECOVERED"

        out.append(
            LayerDay(
                as_of=t,
                index_position=i,
                drawdown=drawdown,
                rebound=rebound,
                trend=trend,
                breadth=breadth_tri,
                volume_support=volume_support,
                episode_active=episode_active,
                episode_id=episode_id if episode_active else None,
                episode_pre_peak=episode_pre_peak if episode_active else None,
                anchor_low=anchor_low if episode_active else None,
                anchor_held=anchor_held if episode_active else tri_unknown("no active episode"),
                retest_status=retest_status if episode_active else "NONE",
                retest_start_date=(
                    series.bars[retest_start_i].trade_date
                    if episode_active and retest_start_i is not None
                    else None
                ),
                retest_min_close=retest_min_close if episode_active else None,
                retest_min_date=(
                    series.bars[retest_min_i].trade_date
                    if episode_active and retest_min_i is not None
                    else None
                ),
                retest_confirmed_at=retest_confirmed_at if episode_active else None,
                retest_volume_shrinking=volume_shrinking,
                retest_volume_end_date=(
                    series.bars[retest_confirmed_i].trade_date
                    if episode_active and retest_confirmed_i is not None
                    else (t if episode_active and retest_start_i is not None else None)
                ),
                pivot_low=pivot_lows[-1] if pivot_lows else None,
                pivot_high=pivot_highs[-1] if pivot_highs else None,
                hh_hl=hh_hl,
                hh_hl_status=hh_hl_status,
                l1=l1,
                l2=l2,
                l3=l3,
                state_candidate=state_candidate,
                confirmed_state=confirmed_state,
                confirmed_state_at=confirmed_at.get(confirmed_state) if confirmed_state else None,
                confirmed_at=dict(confirmed_at),
                episode_closed_today=episode_closed_today,
                episode_close_reason=episode_close_reason,
                risk_axes=risk_axes,
                breadth_snapshot=breadth_snap,
            )
        )

        if episode_closed_today:
            episode_active = False
            episode_start_i = None
            anchor_low = None
            anchor_held = tri_unknown("no active episode")
            anchor_broken = False
            running_peak = None
            retest_status = "NONE"
            retest_start_i = None
            retest_min_close = None
            retest_min_i = None
            retest_confirmed_at = None
            retest_confirmed_i = None
            episode_pre_peak = None
            episode_close_reason = None

    return out


# ---------------------------------------------------------------------------
# Candidate output protocol (idea.market-assessment@0.1)
# ---------------------------------------------------------------------------
def style_relative_strength(
    style_a: PriceSeries,
    style_b: PriceSeries,
    t: date,
    w: int = W_MID,
) -> Metric:
    metric_id = f"STYLE_RS{w}"
    ret_a = ret_w(style_a, t, w)
    ret_b = ret_w(style_b, t, w)
    return relative_return(ret_a, ret_b, metric_id)


def _collect_refs(day: LayerDay, style_metric: Metric) -> tuple[list[str], list[str], list[str]]:
    support: list[str] = []
    counter: list[str] = []
    unknowns: list[str] = []
    axes = {
        "TREND": day.trend,
        "BREADTH": day.breadth,
        "VOLUME_SUPPORT": day.volume_support,
        "HH_HL": day.hh_hl,
        "L1": day.l1,
        "L2": day.l2,
        "L3": day.l3,
    }
    for name, tri in axes.items():
        if tri.value is Tri.TRUE:
            support.append(name)
        elif tri.value is Tri.FALSE:
            counter.append(name)
        else:
            unknowns.append(f"{name}: {tri.reason or 'UNKNOWN'}")
    if style_metric.is_computed():
        support.append(style_metric.metric_id)
    elif style_metric.status == "UNKNOWN":
        unknowns.append(f"{style_metric.metric_id}: {style_metric.reason or 'UNKNOWN'}")
    else:
        counter.append(style_metric.metric_id)
    return support, counter, unknowns


def build_market_assessment(
    *,
    series: PriceSeries,
    as_of: date,
    config: Idea007Config,
    breadth_ctx: BreadthContext | None = None,
    assume_adjusted_series: bool = False,
    style_series: Mapping[str, PriceSeries] | None = None,
    style_pair: tuple[str, str] | None = None,
    entity_refs: Sequence[str] = (),
    input_refs: Sequence[Mapping[str, Any]] = (),
    method_ref: str = "IDEA-DESIGN-20261209-v1.1",
    config_ref: str = "UNCALIBRATED-INLINE",
    valid_until: date | None = None,
) -> dict[str, Any]:
    """Build a PROPOSED ``idea.market-assessment@0.1`` candidate document.

    The input series is truncated at ``as_of`` before the state machine runs,
    so the assessment cannot depend on later bars.  Style data is optional: if
    it is absent, only ``STYLE_RS20`` becomes UNKNOWN; trend and breadth keep
    their own statuses.
    """
    cut_index = series.index_of(as_of)
    if cut_index is None:
        raise ValueError(f"as_of {as_of.isoformat()} is not in the price series")
    cut_series = PriceSeries(series.bars[: cut_index + 1])
    days = run_bottom_layer(
        cut_series,
        config,
        breadth_ctx=breadth_ctx,
        assume_adjusted_series=assume_adjusted_series,
    )
    day = days[-1]

    if style_series is not None and style_pair is not None:
        name_a, name_b = style_pair
        if name_a in style_series and name_b in style_series:
            style_metric = style_relative_strength(
                style_series[name_a], style_series[name_b], as_of, W_MID
            )
        else:
            missing = [n for n in (name_a, name_b) if n not in style_series]
            style_metric = Metric(
                "STYLE_RS20",
                None,
                "UNKNOWN",
                f"style series missing: {', '.join(missing)}; only the style subitem is UNKNOWN",
            )
    else:
        style_metric = Metric(
            "STYLE_RS20",
            None,
            "UNKNOWN",
            "style input not provided; only the style subitem is UNKNOWN",
        )

    support, counter, unknowns = _collect_refs(day, style_metric)
    coverage = (
        day.breadth_snapshot.to_dict()
        if day.breadth_snapshot is not None
        else {"status": "UNKNOWN", "reason": "breadth input not provided"}
    )

    metric_refs = sorted(
        set(day.risk_axes) | {"TREND", "BREADTH", "VOLUME_SUPPORT", "HH_HL", "STYLE_RS20"}
    )

    assessment: dict[str, Any] = {
        "schema_id": "idea.market-assessment@0.1",
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "param_status": "V1_1_CANDIDATE_UNCALIBRATED",
        "owner": "RESEARCH_CANDIDATE",
        "entity_refs": list(entity_refs),
        "cutoff": as_of.isoformat(),
        "observed_period": {
            "start": cut_series.bars[0].trade_date.isoformat(),
            "end": as_of.isoformat(),
        },
        "risk_axes": {key: metric.to_dict() for key, metric in day.risk_axes.items()},
        "structure_axes": {
            "TREND": day.trend.to_dict(),
            "BREADTH": day.breadth.to_dict(),
            "VOLUME_SUPPORT": day.volume_support.to_dict(),
            "HH_HL": day.hh_hl.to_dict(),
            "HH_HL_STATUS": day.hh_hl_status,
            "STYLE_RS20": style_metric.to_dict(),
        },
        "bottom_layer_candidates": {
            "L1": day.l1.to_dict(),
            "L2": day.l2.to_dict(),
            "L3": day.l3.to_dict(),
        },
        "state_candidate": day.state_candidate,
        "confirmed_state": day.confirmed_state,
        "confirmed_at": {k: v.isoformat() for k, v in day.confirmed_at.items()},
        "confirmed_state_at": (
            day.confirmed_state_at.isoformat() if day.confirmed_state_at else None
        ),
        "episode": {
            "active": day.episode_active,
            "episode_id": day.episode_id,
            "pre_peak": day.episode_pre_peak,
            "close_reason": day.episode_close_reason,
            "anchor_low": day.anchor_low,
            "anchor_held": day.anchor_held.to_dict(),
            "retest_status": day.retest_status,
            "retest_start_date": (
                day.retest_start_date.isoformat() if day.retest_start_date else None
            ),
            "retest_min_close": day.retest_min_close,
            "retest_min_date": (day.retest_min_date.isoformat() if day.retest_min_date else None),
            "retest_confirmed_at": (
                day.retest_confirmed_at.isoformat() if day.retest_confirmed_at else None
            ),
            "retest_volume_end_date": (
                day.retest_volume_end_date.isoformat() if day.retest_volume_end_date else None
            ),
        },
        "coverage": coverage,
        "support_refs": support,
        "counter_refs": counter,
        "unknowns": unknowns,
        "metric_refs": metric_refs,
        "input_refs": [dict(ref) for ref in input_refs],
        "quality": {
            "numeric_backend": "float64",
            "absolute_tolerance": NUMERIC_TOLERANCE,
            "calibration_status": "UNCALIBRATED",
            "real_strict_pit": "UNKNOWN",
            "empirical_validation": "NOTRUN",
        },
        "method_ref": method_ref,
        "config_ref": config_ref,
        "config": config.to_dict(),
        "valid_until": valid_until.isoformat() if valid_until else None,
    }
    return cast(dict[str, Any], to_jsonable(assessment))


def to_jsonable(obj: Any) -> Any:
    if isinstance(obj, TriValue):
        return obj.to_dict()
    if isinstance(obj, Metric):
        return obj.to_dict()
    if isinstance(obj, Pivot):
        return obj.to_dict()
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, date):
        return obj.isoformat()
    if isinstance(obj, Mapping):
        return {str(key): to_jsonable(value) for key, value in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(value) for value in obj]
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    return obj
