"""Deterministic sector-lifecycle core engine -- PROPOSED, UNCALIBRATED.

Pure computation core ported from IDEA-006 for the TradingSystem mainline
market-radar module.  It deliberately has:

* no I/O, no database, no network, no model API;
* no hard-coded calibrated thresholds -- every economic threshold is injected
  through :class:`Idea006Config`; a missing threshold yields ``UNKNOWN``;
* Kleene three-valued logic (TRUE / FALSE / UNKNOWN); ``UNKNOWN`` is never
  silently converted to ``FALSE``;
* point-in-time (PIT) membership: a member is eligible on date ``t`` only if
  it is both *effective* and *known* by ``t``; future members are rejected;
* ex-ante frozen leader / top-k groups supplied by the caller, never selected
  from realised future returns.

Precision note: prices and amounts are plain ``float`` for research
prototyping.  This is not production accounting.

All outputs are research candidates:
``status="PROPOSED"``, ``authority=False``, ``investment_value="UNKNOWN"``.
"""

from __future__ import annotations

import json
import math
import statistics
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from enum import Enum
from typing import Any, ClassVar, TypeGuard

# ---------------------------------------------------------------------------
# Three-valued logic (Kleene)
# ---------------------------------------------------------------------------


class Tri(Enum):
    TRUE = "TRUE"
    FALSE = "FALSE"
    UNKNOWN = "UNKNOWN"


def tri_not(value: Tri) -> Tri:
    if value is Tri.TRUE:
        return Tri.FALSE
    if value is Tri.FALSE:
        return Tri.TRUE
    return Tri.UNKNOWN


def tri_and(*values: Tri) -> Tri:
    if any(v is Tri.FALSE for v in values):
        return Tri.FALSE
    if any(v is Tri.UNKNOWN for v in values):
        return Tri.UNKNOWN
    return Tri.TRUE


def tri_or(*values: Tri) -> Tri:
    if any(v is Tri.TRUE for v in values):
        return Tri.TRUE
    if any(v is Tri.UNKNOWN for v in values):
        return Tri.UNKNOWN
    return Tri.FALSE


_OPERATORS: dict[str, Callable[[float, float], bool]] = {
    ">": lambda a, b: a > b,
    ">=": lambda a, b: a >= b,
    "<": lambda a, b: a < b,
    "<=": lambda a, b: a <= b,
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
}


def _valid(value: float | None) -> TypeGuard[float]:
    return value is not None and isinstance(value, (int, float)) and math.isfinite(value)


def _valid_values(values: Sequence[float | None]) -> list[float] | None:
    out: list[float] = []
    for value in values:
        if not _valid(value):
            return None
        out.append(value)
    return out


def tri_cmp(value: float | None, operator: str, threshold: float | None) -> Tri:
    """Three-valued comparison; missing value/threshold -> UNKNOWN."""
    if not _valid(value) or not _valid(threshold):
        return Tri.UNKNOWN
    try:
        return Tri.TRUE if _OPERATORS[operator](value, threshold) else Tri.FALSE
    except KeyError as exc:  # pragma: no cover - programming error
        raise ValueError(f"unsupported operator {operator!r}") from exc


# ---------------------------------------------------------------------------
# Configuration (all economic thresholds injected; None = uncalibrated)
# ---------------------------------------------------------------------------

DEFAULT_WINDOWS: dict[str, int] = {
    "ret_short_w": 5,
    "ret_long_w": 20,
    "ret_60_w": 60,
    "ma_w": 20,
    "dd_w": 20,
    "dd_long_w": 60,
    "diffusion_lag": 5,
    "breakout_lookback": 20,
    "restart_lookback": 60,
}


@dataclass(frozen=True)
class Idea006Config:
    """Candidate config.  Threshold fields default to ``None`` = UNCALIBRATED.

    Window fields are candidate windows from the shared dictionary (5/20/60),
    not calibrated optima.  They may be overridden but must be frozen before a
    confirmatory run.
    """

    # candidate windows
    ret_short_w: int = 5
    ret_long_w: int = 20
    ret_60_w: int = 60
    ma_w: int = 20
    dd_w: int = 20
    dd_long_w: int = 60
    diffusion_lag: int = 5
    breakout_lookback: int = 20
    restart_lookback: int = 60

    # economic thresholds -- None means UNKNOWN / not calibrated
    theta_rs: float | None = None
    theta_rs_exit: float | None = None
    theta_rs_weak: float | None = None
    theta_rs_improve: float | None = None
    theta_spread: float | None = None
    theta_gap: float | None = None
    theta_acc: float | None = None
    theta_v: float | None = None
    theta_v_extreme: float | None = None
    theta_v_contract: float | None = None
    theta_conc: float | None = None
    theta_b: float | None = None
    theta_b_low: float | None = None
    theta_pb: float | None = None
    theta_r5_up: float | None = None
    delta_low: float | None = None
    leader_k: int | None = None
    topk_k: int | None = None
    proxy_topk_k: int | None = None
    proxy_theta_conc: float | None = None
    k_confirm: int | None = None
    min_coverage: float | None = None
    valid_until_days: int | None = None

    @property
    def param_status(self) -> str:
        return "UNCALIBRATED"

    def as_dict(self) -> dict[str, Any]:
        return {
            "param_status": self.param_status,
            "windows": {k: getattr(self, k) for k in DEFAULT_WINDOWS},
            "thresholds": {
                k: getattr(self, k)
                for k in (
                    "theta_rs",
                    "theta_rs_exit",
                    "theta_rs_weak",
                    "theta_rs_improve",
                    "theta_spread",
                    "theta_gap",
                    "theta_acc",
                    "theta_v",
                    "theta_v_extreme",
                    "theta_v_contract",
                    "theta_conc",
                    "theta_b",
                    "theta_b_low",
                    "theta_pb",
                    "theta_r5_up",
                    "delta_low",
                    "leader_k",
                    "topk_k",
                    "proxy_topk_k",
                    "proxy_theta_conc",
                    "k_confirm",
                    "min_coverage",
                    "valid_until_days",
                )
            },
        }


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MembershipEntry:
    """One membership row with explicit effective and known timestamps.

    ``effective_from <= t < effective_to`` and ``known_at <= t`` are required
    for the member to enter a computation on date ``t``.
    """

    symbol: str
    effective_from: date
    effective_to: date | None
    known_at: date


@dataclass
class MembershipBook:
    entries: tuple[MembershipEntry, ...]
    source: str = "UNSPECIFIED"
    has_effective_and_known_dates: bool = True

    def members_at(self, as_of: date) -> tuple[str, ...]:
        out: list[str] = []
        for entry in self.entries:
            if entry.effective_from > as_of:
                continue
            if entry.effective_to is not None and as_of >= entry.effective_to:
                continue
            if entry.known_at > as_of:
                continue
            if entry.symbol not in out:
                out.append(entry.symbol)
        return tuple(out)


@dataclass(frozen=True)
class FundamentalAssessment:
    """Human industry-axis assessment -- never derived from price.

    ``status`` must be one of ``仅研究线索 / 工程验证 / 商业证据 / 重复兑现 / 不足``.
    """

    status: str
    verified_items: int
    declared_items: int
    as_of: date | None = None
    evidence_refs: tuple[str, ...] = ()
    assessor: str = "HUMAN_ASSESSMENT"

    VALID_STATUSES: ClassVar[tuple[str, ...]] = (
        "仅研究线索",
        "工程验证",
        "商业证据",
        "重复兑现",
        "不足",
    )

    def __post_init__(self) -> None:
        if self.status not in self.VALID_STATUSES:
            raise ValueError(f"fundamental status {self.status!r} not in {self.VALID_STATUSES}")
        if self.verified_items < 0 or self.declared_items < 0:
            raise ValueError("verified_items/declared_items must be non-negative")
        if self.assessor != "HUMAN_ASSESSMENT":
            raise ValueError(
                "fundamental axis must be marked HUMAN_ASSESSMENT, never price-derived"
            )


@dataclass
class SectorPanel:
    """Aligned daily panel for one sector.

    All sequences are indexed by ``dates`` and must have the same length.
    ``member_closes`` / ``member_amounts`` are keyed by symbol; a missing key
    or ``None`` value is a coverage gap, never a zero fill.
    """

    sector_id: str
    benchmark_id: str
    dates: tuple[date, ...]
    sector_closes: tuple[float | None, ...]
    benchmark_closes: tuple[float | None, ...]
    sector_amounts: Sequence[float | None] | None = None
    member_closes: Mapping[str, Sequence[float | None]] = field(default_factory=dict)
    member_amounts: Mapping[str, Sequence[float | None]] = field(default_factory=dict)
    membership: MembershipBook | None = None
    leaders_by_date: Mapping[date, tuple[str, ...]] = field(default_factory=dict)
    topk_by_date: Mapping[date, tuple[str, ...]] = field(default_factory=dict)
    support_low: float | None = None
    episode_start_date: date | None = None
    limit_rules_available: bool = False
    limit_events_by_date: Mapping[date, int] = field(default_factory=dict)
    limit_eligible_by_date: Mapping[date, int] = field(default_factory=dict)
    fundamental_assessment: FundamentalAssessment | None = None
    membership_source: str = "MISSING"

    def validate(self) -> None:
        n = len(self.dates)
        if len(self.sector_closes) != n or len(self.benchmark_closes) != n:
            raise ValueError("sector/benchmark series length must equal len(dates)")
        if self.sector_amounts is not None and len(self.sector_amounts) != n:
            raise ValueError("sector_amounts length must equal len(dates)")
        for symbol, series in self.member_closes.items():
            if len(series) != n:
                raise ValueError(f"member_closes[{symbol!r}] length != len(dates)")
        for symbol, series in self.member_amounts.items():
            if len(series) != n:
                raise ValueError(f"member_amounts[{symbol!r}] length != len(dates)")
        if list(self.dates) != sorted(self.dates):
            raise ValueError("dates must be sorted ascending")


# ---------------------------------------------------------------------------
# Metric primitives
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MetricValue:
    metric_id: str
    value: float | None
    status: str  # COMPUTED / MISSING / UNKNOWN / UNDEFINED / CONFLICT
    reason: str | None = None
    unit: str = ""
    coverage: float | None = None
    details: dict[str, object] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "metric_id": self.metric_id,
            "value": self.value,
            "status": self.status,
            "reason": self.reason,
            "unit": self.unit,
            "coverage": self.coverage,
            "details": dict(self.details),
        }


def _num(metric: MetricValue) -> float | None:
    return metric.value if metric.status == "COMPUTED" else None


def _ret(closes: Sequence[float | None], i: int, w: int) -> float | None:
    if w <= 0 or i - w < 0:
        return None
    a, b = closes[i], closes[i - w]
    if not (_valid(a) and _valid(b)) or b == 0:
        return None
    return a / b - 1.0


def _ma(closes: Sequence[float | None], i: int, w: int) -> float | None:
    if w <= 0 or i - w + 1 < 0:
        return None
    window = closes[i - w + 1 : i + 1]
    if len(window) != w:
        return None
    values = _valid_values(window)
    if values is None:
        return None
    return sum(values) / w


def _dd(closes: Sequence[float | None], i: int, w: int) -> float | None:
    if w <= 0 or i - w + 1 < 0:
        return None
    window = closes[i - w + 1 : i + 1]
    if len(window) != w:
        return None
    values = _valid_values(window)
    if values is None:
        return None
    peak = max(values)
    if peak == 0:
        return None
    return values[-1] / peak - 1.0


def _amount_rel(amounts: Sequence[float | None], i: int) -> float | None:
    # recent 5: t-4..t ; previous 20: t-24..t-5 (non-overlapping)
    if i - 24 < 0:
        return None
    recent = _valid_values(amounts[i - 4 : i + 1])
    previous = _valid_values(amounts[i - 24 : i - 4])
    if recent is None or previous is None:
        return None
    if len(recent) != 5 or len(previous) != 20:
        return None
    previous_mean = sum(previous) / 20
    if previous_mean <= 0:
        return None
    return (sum(recent) / 5) / previous_mean


def _relative_return(
    sector: Sequence[float | None],
    benchmark: Sequence[float | None],
    i: int,
    w: int,
) -> MetricValue:
    r_s = _ret(sector, i, w)
    r_b = _ret(benchmark, i, w)
    if r_s is None or r_b is None:
        return MetricValue(
            f"SECTOR_RS{w}",
            None,
            "MISSING",
            "INSUFFICIENT_OR_INVALID_RETURN_WINDOW",
            "fraction",
            details={"sector_ret": r_s, "benchmark_ret": r_b},
        )
    denominator = 1.0 + r_b
    if denominator <= 0:
        return MetricValue(
            f"SECTOR_RS{w}",
            None,
            "UNDEFINED",
            "BENCHMARK_GROWTH_FACTOR_NON_POSITIVE",
            "fraction",
            details={"sector_ret": r_s, "benchmark_ret": r_b},
        )
    # Composite relative return: (1+Rs)/(1+Rb)-1.  Never a subtraction.
    return MetricValue(
        f"SECTOR_RS{w}",
        (1.0 + r_s) / denominator - 1.0,
        "COMPUTED",
        None,
        "fraction",
        details={"sector_ret": r_s, "benchmark_ret": r_b, "formula": "(1+Rs)/(1+Rb)-1"},
    )


def _eligible_members(panel: SectorPanel, i: int) -> tuple[str, ...] | None:
    if panel.membership is None:
        return None
    # A static current snapshot must never be replayed as history.
    if not panel.membership.has_effective_and_known_dates:
        return None
    return panel.membership.members_at(panel.dates[i])


def _membership_reason(panel: SectorPanel) -> str:
    if panel.membership is None:
        return "MEMBERSHIP_MISSING"
    if not panel.membership.has_effective_and_known_dates:
        return "MEMBERSHIP_NOT_PIT"
    return "MEMBERSHIP_UNKNOWN"


def _above_ma20(panel: SectorPanel, cfg: Idea006Config, i: int) -> MetricValue:
    members = _eligible_members(panel, i)
    if members is None:
        return MetricValue(
            "ABOVE_MA20",
            None,
            "UNKNOWN",
            _membership_reason(panel),
            "fraction",
        )
    if not members:
        return MetricValue("ABOVE_MA20", None, "MISSING", "NO_ELIGIBLE_MEMBERS", "fraction")
    start = i - cfg.ma_w + 1
    valid = 0
    above = 0
    for symbol in members:
        closes = panel.member_closes.get(symbol)
        if closes is None or start < 0:
            continue
        raw_window = closes[start : i + 1]
        if len(raw_window) != cfg.ma_w:
            continue
        window = _valid_values(raw_window)
        if window is None:
            continue
        valid += 1
        if window[-1] > sum(window) / cfg.ma_w:
            above += 1
    coverage = valid / len(members)
    details: dict[str, object] = {
        "eligible": len(members),
        "valid_ma20": valid,
        "above": above,
        "as_of": panel.dates[i].isoformat(),
        "membership_source": panel.membership_source,
    }
    if valid == 0:
        return MetricValue(
            "ABOVE_MA20",
            None,
            "MISSING",
            "NO_VALID_MA_WINDOW",
            "fraction",
            coverage,
            details,
        )
    if cfg.min_coverage is None:
        return MetricValue(
            "ABOVE_MA20",
            None,
            "UNKNOWN",
            "MIN_COVERAGE_UNCALIBRATED",
            "fraction",
            coverage,
            details,
        )
    if coverage < cfg.min_coverage:
        return MetricValue(
            "ABOVE_MA20",
            None,
            "UNKNOWN",
            "COVERAGE_BELOW_MIN",
            "fraction",
            coverage,
            details,
        )
    return MetricValue(
        "ABOVE_MA20",
        above / valid,
        "COMPUTED",
        None,
        "fraction",
        coverage,
        details,
    )


def _diffusion5(panel: SectorPanel, cfg: Idea006Config, i: int) -> MetricValue:
    now = _above_ma20(panel, cfg, i)
    lag_i = i - cfg.diffusion_lag
    if lag_i < 0:
        return MetricValue(
            "DIFFUSION5",
            None,
            "MISSING",
            "INSUFFICIENT_HISTORY_FOR_LAG",
            "fraction-point",
            details={"above_now": now.as_dict(), "above_lag": None},
        )
    before = _above_ma20(panel, cfg, lag_i)
    if now.status != "COMPUTED" or before.status != "COMPUTED":
        reason = "BREADTH_UNKNOWN"
        if now.status in ("MISSING", "UNKNOWN") and before.status in ("MISSING", "UNKNOWN"):
            reason = "BREADTH_NOT_COMPUTABLE"
        return MetricValue(
            "DIFFUSION5",
            None,
            "UNKNOWN",
            reason,
            "fraction-point",
            details={"above_now": now.as_dict(), "above_lag": before.as_dict()},
        )
    assert now.value is not None
    assert before.value is not None
    return MetricValue(
        "DIFFUSION5",
        now.value - before.value,
        "COMPUTED",
        None,
        "fraction-point",
        details={"above_now": now.as_dict(), "above_lag": before.as_dict()},
    )


def _leader_gap20(panel: SectorPanel, cfg: Idea006Config, i: int) -> MetricValue:
    if panel.membership is not None and not panel.membership.has_effective_and_known_dates:
        return MetricValue(
            "LEADER_GAP20",
            None,
            "UNKNOWN",
            "MEMBERSHIP_NOT_PIT",
            "fraction-point",
        )
    day = panel.dates[i]
    leaders = panel.leaders_by_date.get(day)
    if leaders is None:
        return MetricValue(
            "LEADER_GAP20",
            None,
            "UNKNOWN",
            "LEADER_GROUP_NOT_FROZEN",
            "fraction-point",
        )
    if cfg.leader_k is not None and len(leaders) != cfg.leader_k:
        return MetricValue(
            "LEADER_GAP20",
            None,
            "UNKNOWN",
            "LEADER_GROUP_SIZE_MISMATCH",
            "fraction-point",
            details={"frozen_size": len(leaders), "leader_k": cfg.leader_k},
        )
    members = _eligible_members(panel, i)
    universe = members if members is not None else tuple(panel.member_closes)
    leader_rets: list[float] = []
    for symbol in leaders:
        closes = panel.member_closes.get(symbol)
        if closes is None:
            continue
        r = _ret(closes, i, cfg.ret_long_w)
        if r is not None:
            leader_rets.append(r)
    all_rets: list[float] = []
    for symbol in universe:
        closes = panel.member_closes.get(symbol)
        if closes is None:
            continue
        r = _ret(closes, i, cfg.ret_long_w)
        if r is not None:
            all_rets.append(r)
    if not leader_rets:
        return MetricValue(
            "LEADER_GAP20",
            None,
            "MISSING",
            "NO_VALID_LEADER_RETURNS",
            "fraction-point",
            details={"leader_count": len(leaders), "valid_leader": 0},
        )
    if len(all_rets) < 2:
        return MetricValue(
            "LEADER_GAP20",
            None,
            "MISSING",
            "INSUFFICIENT_VALID_SECTOR_RETURNS",
            "fraction-point",
            details={"valid_members": len(all_rets)},
        )
    gap = statistics.fmean(leader_rets) - statistics.median(all_rets)
    return MetricValue(
        "LEADER_GAP20",
        gap,
        "COMPUTED",
        None,
        "fraction-point",
        details={
            "leader_count": len(leaders),
            "valid_leader": len(leader_rets),
            "valid_members": len(all_rets),
            "frozen_at": day.isoformat(),
        },
    )


def _concentration(panel: SectorPanel, cfg: Idea006Config, i: int) -> MetricValue:
    if panel.membership is not None and not panel.membership.has_effective_and_known_dates:
        return MetricValue(
            "CONCENTRATION_SECTOR",
            None,
            "UNKNOWN",
            "MEMBERSHIP_NOT_PIT",
            "fraction",
        )
    day = panel.dates[i]
    topk = panel.topk_by_date.get(day)
    if topk is None:
        return MetricValue(
            "CONCENTRATION_SECTOR",
            None,
            "UNKNOWN",
            "TOPK_GROUP_NOT_FROZEN",
            "fraction",
        )
    if cfg.topk_k is not None and len(topk) != cfg.topk_k:
        return MetricValue(
            "CONCENTRATION_SECTOR",
            None,
            "UNKNOWN",
            "TOPK_GROUP_SIZE_MISMATCH",
            "fraction",
            details={"frozen_size": len(topk), "topk_k": cfg.topk_k},
        )
    members = _eligible_members(panel, i)
    universe = members if members is not None else tuple(panel.member_amounts)
    top_sum = 0.0
    all_sum = 0.0
    for symbol in universe:
        amounts = panel.member_amounts.get(symbol)
        if amounts is None:
            continue
        a = amounts[i]
        if not _valid(a):
            continue
        all_sum += a
        if symbol in topk:
            top_sum += a
    if all_sum <= 0:
        return MetricValue(
            "CONCENTRATION_SECTOR",
            None,
            "UNDEFINED",
            "ZERO_TOTAL_AMOUNT",
            "fraction",
            details={"topk": list(topk)},
        )
    return MetricValue(
        "CONCENTRATION_SECTOR",
        top_sum / all_sum,
        "COMPUTED",
        None,
        "fraction",
        details={"topk": list(topk), "top_amount": top_sum, "total_amount": all_sum},
    )


def _pullback_depth(panel: SectorPanel, cfg: Idea006Config, i: int) -> MetricValue:
    if panel.episode_start_date is None:
        return MetricValue(
            "PULLBACK_DEPTH",
            None,
            "UNKNOWN",
            "EPISODE_START_NOT_FROZEN",
            "fraction",
        )
    try:
        u = panel.dates.index(panel.episode_start_date)
    except ValueError:
        return MetricValue(
            "PULLBACK_DEPTH",
            None,
            "UNKNOWN",
            "EPISODE_START_NOT_IN_CALENDAR",
            "fraction",
        )
    if u > i:
        return MetricValue(
            "PULLBACK_DEPTH",
            None,
            "UNKNOWN",
            "EPISODE_START_AFTER_CUTOFF",
            "fraction",
        )
    window = panel.sector_closes[u : i + 1]
    values = _valid_values(window)
    if values is None:
        return MetricValue(
            "PULLBACK_DEPTH", None, "MISSING", "INVALID_PRICE_IN_EPISODE", "fraction"
        )
    peak = max(values)
    if peak <= 0:
        return MetricValue("PULLBACK_DEPTH", None, "UNDEFINED", "NON_POSITIVE_PEAK", "fraction")
    return MetricValue(
        "PULLBACK_DEPTH",
        values[-1] / peak - 1.0,
        "COMPUTED",
        None,
        "fraction",
        details={
            "episode_start": panel.episode_start_date.isoformat(),
            "running_peak": peak,
        },
    )


def _fund_coverage(panel: SectorPanel, i: int) -> MetricValue:
    fa = panel.fundamental_assessment
    if fa is None:
        return MetricValue(
            "FUND_EVIDENCE_COVERAGE",
            None,
            "UNKNOWN",
            "FUNDAMENTAL_ASSESSMENT_MISSING",
            "fraction",
        )
    if fa.declared_items <= 0:
        return MetricValue(
            "FUND_EVIDENCE_COVERAGE",
            None,
            "UNDEFINED",
            "NO_DECLARED_CHECK_ITEMS",
            "fraction",
        )
    if fa.verified_items > fa.declared_items:
        return MetricValue(
            "FUND_EVIDENCE_COVERAGE",
            None,
            "CONFLICT",
            "VERIFIED_EXCEEDS_DECLARED",
            "fraction",
            details={
                "verified_items": fa.verified_items,
                "declared_items": fa.declared_items,
            },
        )
    return MetricValue(
        "FUND_EVIDENCE_COVERAGE",
        fa.verified_items / fa.declared_items,
        "COMPUTED",
        None,
        "fraction",
        details={
            "verified_items": fa.verified_items,
            "declared_items": fa.declared_items,
            "assessor": fa.assessor,
        },
    )


def _limit_event_share(panel: SectorPanel, i: int) -> MetricValue:
    if not panel.limit_rules_available:
        return MetricValue(
            "LIMIT_EVENT_SHARE",
            None,
            "UNKNOWN",
            "HISTORICAL_LIMIT_RULES_MISSING",
            "fraction",
        )
    day = panel.dates[i]
    events = panel.limit_events_by_date.get(day)
    eligible = panel.limit_eligible_by_date.get(day)
    if events is None or eligible is None or eligible <= 0:
        return MetricValue(
            "LIMIT_EVENT_SHARE",
            None,
            "UNKNOWN",
            "LIMIT_EVENT_DATA_MISSING",
            "fraction",
        )
    return MetricValue(
        "LIMIT_EVENT_SHARE",
        events / eligible,
        "COMPUTED",
        None,
        "fraction",
        details={"events": events, "eligible": eligible},
    )


def compute_metrics(panel: SectorPanel, cfg: Idea006Config, i: int) -> dict[str, MetricValue]:
    """Compute every metric for index ``i`` using only data up to ``i``."""
    day = panel.dates[i]
    metrics: dict[str, MetricValue] = {}

    for w, name in (
        (cfg.ret_short_w, "RET5"),
        (cfg.ret_long_w, "RET20"),
        (cfg.ret_60_w, "RET60"),
    ):
        value = _ret(panel.sector_closes, i, w)
        metrics[name] = MetricValue(
            name,
            value,
            "COMPUTED" if value is not None else "MISSING",
            None if value is not None else "INSUFFICIENT_OR_INVALID_WINDOW",
            "fraction",
        )

    for w, name in ((cfg.dd_w, "DD20"), (cfg.dd_long_w, "DD60")):
        value = _dd(panel.sector_closes, i, w)
        metrics[name] = MetricValue(
            name,
            value,
            "COMPUTED" if value is not None else "MISSING",
            None if value is not None else "INSUFFICIENT_OR_INVALID_WINDOW",
            "fraction",
        )

    ma_gap: float | None = None
    ma = _ma(panel.sector_closes, i, cfg.ma_w)
    close = panel.sector_closes[i]
    if ma is not None and _valid(close) and ma > 0:
        ma_gap = close / ma - 1.0
    metrics["MA_GAP20"] = MetricValue(
        "MA_GAP20",
        ma_gap,
        "COMPUTED" if ma_gap is not None else "MISSING",
        None if ma_gap is not None else "INSUFFICIENT_OR_INVALID_WINDOW",
        "fraction",
    )

    amount_rel = _amount_rel(panel.sector_amounts, i) if panel.sector_amounts is not None else None
    metrics["AMOUNT_REL_5_20"] = MetricValue(
        "AMOUNT_REL_5_20",
        amount_rel,
        "COMPUTED" if amount_rel is not None else "MISSING",
        None if amount_rel is not None else "SECTOR_AMOUNT_NOT_PROVIDED_OR_INSUFFICIENT",
        "ratio",
    )

    metrics["SECTOR_RS20"] = _relative_return(
        panel.sector_closes, panel.benchmark_closes, i, cfg.ret_long_w
    )
    metrics["ABOVE_MA20"] = _above_ma20(panel, cfg, i)
    metrics["DIFFUSION5"] = _diffusion5(panel, cfg, i)
    metrics["LEADER_GAP20"] = _leader_gap20(panel, cfg, i)
    metrics["CONCENTRATION_SECTOR"] = _concentration(panel, cfg, i)
    metrics["PULLBACK_DEPTH"] = _pullback_depth(panel, cfg, i)
    metrics["FUND_EVIDENCE_COVERAGE"] = _fund_coverage(panel, i)
    metrics["LIMIT_EVENT_SHARE"] = _limit_event_share(panel, i)

    # provenance
    for metric in metrics.values():
        metric.details.setdefault("as_of", day.isoformat())
    return metrics


# ---------------------------------------------------------------------------
# Conditions and stages
# ---------------------------------------------------------------------------

STAGE_LABELS = ("酝酿", "启动", "扩散与主升", "高潮", "分歧", "修复二波", "退潮")


@dataclass(frozen=True)
class Condition:
    name: str
    state: Tri
    metric_refs: tuple[str, ...]
    expression: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "state": self.state.value,
            "metric_refs": list(self.metric_refs),
            "expression": self.expression,
        }


def _impairment_at(panel: SectorPanel, cfg: Idea006Config, j: int) -> Tri:
    rs = _relative_return(panel.sector_closes, panel.benchmark_closes, j, cfg.ret_long_w)
    return tri_and(
        tri_cmp(_num(rs), "<", cfg.theta_rs_exit),
        tri_cmp(panel.sector_closes[j], "<", panel.support_low),
    )


def _prior_adjustment(panel: SectorPanel, cfg: Idea006Config, i: int) -> Tri:
    """Whether a prior drawdown adjustment was observed strictly before ``i``."""
    theta_pb = cfg.theta_pb
    if theta_pb is None:
        return Tri.UNKNOWN
    start = max(0, i - cfg.restart_lookback)
    if i - start < cfg.restart_lookback:
        return Tri.UNKNOWN
    for j in range(start, i):
        dd = _dd(panel.sector_closes, j, cfg.dd_w)
        if dd is None:
            return Tri.UNKNOWN
        if dd <= -theta_pb:
            return Tri.TRUE
    return Tri.FALSE


def _recovery_at(panel: SectorPanel, cfg: Idea006Config, j: int) -> Tri:
    """Recovery requires BOTH relative strength and price back above support.

    This is the explicit recovery rule for 退潮: a rebound that only restores
    price (or only RS) does not end the unrecovered breakdown run.
    """
    theta_rs_exit = cfg.theta_rs_exit
    support_low = panel.support_low
    if theta_rs_exit is None or support_low is None:
        return Tri.UNKNOWN
    rs = _relative_return(panel.sector_closes, panel.benchmark_closes, j, cfg.ret_long_w)
    rs_value = _num(rs)
    if rs_value is None:
        rs_state = Tri.UNKNOWN
    else:
        rs_state = Tri.TRUE if rs_value >= theta_rs_exit else Tri.FALSE
    close = panel.sector_closes[j]
    if not _valid(close):
        price_state = Tri.UNKNOWN
    else:
        price_state = Tri.TRUE if close >= support_low else Tri.FALSE
    return tri_and(rs_state, price_state)


def _ebb_state(panel: SectorPanel, cfg: Idea006Config, i: int) -> Tri:
    """退潮 = an unrecovered impairment run has lasted >= k_confirm days.

    Scan backwards from ``i`` to the *start* of the current unrecovered
    breakdown run (stop at a TRUE recovery day, or at the lookback boundary),
    and keep the EARLIEST impairment day inside that run.  The previous version
    kept the LATEST impairment day, which in a continuous decline was ``i``
    itself and therefore could never reach the confirmation window.
    """
    k_confirm = cfg.k_confirm
    theta_rs_exit = cfg.theta_rs_exit
    support_low = panel.support_low
    if k_confirm is None or theta_rs_exit is None or support_low is None:
        return Tri.UNKNOWN
    if i < k_confirm:
        return Tri.UNKNOWN
    lookback = max(2 * k_confirm, 40)
    start = max(0, i - lookback)
    first_unrecovered_impairment: int | None = None
    unknown_recovery = False
    for j in range(i, start - 1, -1):
        recovery = _recovery_at(panel, cfg, j)
        if recovery is Tri.TRUE:
            # Boundary: the run is (j, i]; stop scanning earlier days.
            break
        if recovery is Tri.UNKNOWN:
            unknown_recovery = True
        if _impairment_at(panel, cfg, j) is Tri.TRUE:
            first_unrecovered_impairment = j
    if first_unrecovered_impairment is None:
        return Tri.UNKNOWN if unknown_recovery else Tri.FALSE
    if i - first_unrecovered_impairment < k_confirm:
        return Tri.UNKNOWN  # still inside the confirmation window
    if unknown_recovery:
        return Tri.UNKNOWN  # cannot certify "no recovery" on unknown days
    return Tri.TRUE


def evaluate_conditions(
    panel: SectorPanel, cfg: Idea006Config, i: int, metrics: dict[str, MetricValue]
) -> dict[str, Tri]:
    rs20 = metrics["SECTOR_RS20"]
    diffusion = metrics["DIFFUSION5"]
    leader_gap = metrics["LEADER_GAP20"]
    ma_gap = metrics["MA_GAP20"]
    ret5 = metrics["RET5"]
    ret20 = metrics["RET20"]
    amount_rel = metrics["AMOUNT_REL_5_20"]
    above = metrics["ABOVE_MA20"]
    close = panel.sector_closes[i]

    strength = tri_cmp(_num(rs20), ">", cfg.theta_rs)
    spread = tri_and(
        tri_cmp(_num(diffusion), ">", cfg.theta_spread),
        Tri.TRUE if above.status == "COMPUTED" else Tri.UNKNOWN,
    )
    narrow = tri_and(tri_cmp(_num(leader_gap), ">", cfg.theta_gap), tri_not(spread))

    breakout = Tri.UNKNOWN
    start = i - cfg.breakout_lookback
    if start >= 0 and _valid(close):
        prior_window = panel.sector_closes[start:i]
        if len(prior_window) == cfg.breakout_lookback:
            prior = _valid_values(prior_window)
            if prior is not None:
                breakout = tri_cmp(close, ">", max(prior))

    accel_value: float | None = None
    ret5_value = _num(ret5)
    ret20_value = _num(ret20)
    if ret5_value is not None and ret20_value is not None:
        accel_value = ret5_value - ret20_value / 4.0
    acceleration = tri_cmp(accel_value, ">", cfg.theta_acc)

    trend_support = tri_cmp(_num(ma_gap), ">", 0.0)

    impairment = tri_and(
        tri_cmp(_num(rs20), "<", cfg.theta_rs_exit),
        tri_cmp(close, "<", panel.support_low),
    )

    price_volume_conflict = tri_and(
        tri_cmp(_num(ret5), ">", cfg.theta_r5_up),
        tri_cmp(_num(amount_rel), "<", cfg.theta_v_contract),
    )

    fa = panel.fundamental_assessment
    if fa is None:
        fundamental_weak = Tri.UNKNOWN
    elif fa.status == "不足":
        fundamental_weak = Tri.TRUE
    else:
        fundamental_weak = Tri.FALSE
    dual_cycle_conflict = tri_and(strength, fundamental_weak)
    divergence = tri_or(narrow, price_volume_conflict, dual_cycle_conflict)

    return {
        "strength": strength,
        "spread": spread,
        "narrow": narrow,
        "breakout": breakout,
        "acceleration": acceleration,
        "impairment": impairment,
        "restart": tri_and(_prior_adjustment(panel, cfg, i), breakout, spread),
        "divergence": divergence,
        "price_volume_conflict": price_volume_conflict,
        "dual_cycle_conflict": dual_cycle_conflict,
        "trend_support": trend_support,
        "volume_support": tri_cmp(_num(amount_rel), ">=", cfg.theta_v),
        "ebb": _ebb_state(panel, cfg, i),
    }


def evaluate_stages(conditions: Mapping[str, Tri], cfg: Idea006Config) -> dict[str, Tri]:
    """Independent multi-label seven-stage candidates (no forced 7-way choice)."""
    strength = conditions["strength"]
    spread = conditions["spread"]
    breakout = conditions["breakout"]
    acceleration = conditions["acceleration"]
    divergence = conditions["divergence"]

    # 酝酿: past weakness, RS improving, breakout not yet happened.
    # Weakness/improvement use the current RS level and 5-day RS change as
    # candidate proxies; thresholds stay in config.
    incubating = tri_and(
        conditions.get("weak_history", Tri.UNKNOWN),
        conditions.get("rs_change", Tri.UNKNOWN),
        tri_not(breakout),
    )

    launch = tri_and(breakout, strength, tri_not(spread))
    main_rise = tri_and(strength, spread, conditions["trend_support"])
    climax = tri_and(
        acceleration,
        tri_or(
            conditions.get("amount_extreme", Tri.UNKNOWN),
            conditions.get("concentration_extreme", Tri.UNKNOWN),
        ),
    )
    divergence_stage = divergence
    repair = conditions["restart"]
    ebb = conditions["ebb"]

    return {
        "酝酿": incubating,
        "启动": launch,
        "扩散与主升": main_rise,
        "高潮": climax,
        "分歧": divergence_stage,
        "修复二波": repair,
        "退潮": ebb,
    }


def four_state_baseline(conditions: Mapping[str, Tri]) -> str:
    """Simplified B3 baseline: 增强 / 盘整 / 减弱 / 未知."""
    strength = conditions["strength"]
    impairment = conditions["impairment"]
    if impairment is Tri.TRUE:
        return "减弱"
    if strength is Tri.TRUE:
        if tri_or(conditions["spread"], conditions["breakout"]) is Tri.TRUE:
            return "增强"
        return "未知"
    if strength is Tri.FALSE and impairment is Tri.FALSE:
        return "盘整"
    return "未知"


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ScenarioCondition:
    metric_ref: str
    operator: str
    param_ref: str
    threshold: float | None
    confirmation_window_days: int | None
    observed_value: float | None
    state: Tri

    def as_dict(self) -> dict[str, Any]:
        return {
            "metric_ref": self.metric_ref,
            "operator": self.operator,
            "param_ref": self.param_ref,
            "threshold": self.threshold,
            "confirmation_window_days": self.confirmation_window_days,
            "observed_value": self.observed_value,
            "state": self.state.value,
        }


@dataclass(frozen=True)
class ScenarioEvaluation:
    scenario_id: str
    label: str
    status: str
    reason: str
    trigger: tuple[ScenarioCondition, ...]
    confirmation: tuple[ScenarioCondition, ...]
    invalidate: tuple[ScenarioCondition, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "label": self.label,
            "status": self.status,
            "reason": self.reason,
            "trigger": [c.as_dict() for c in self.trigger],
            "confirmation": [c.as_dict() for c in self.confirmation],
            "invalidate": [c.as_dict() for c in self.invalidate],
        }


def _cond(
    metric_ref: str,
    operator: str,
    param_ref: str,
    threshold: float | None,
    observed: float | None,
    window: int | None,
) -> ScenarioCondition:
    return ScenarioCondition(
        metric_ref=metric_ref,
        operator=operator,
        param_ref=param_ref,
        threshold=threshold,
        confirmation_window_days=window,
        observed_value=observed,
        state=tri_cmp(observed, operator, threshold),
    )


def _aggregate(conditions: Sequence[ScenarioCondition]) -> Tri:
    return tri_and(*(c.state for c in conditions))


def _scenario_status(
    trigger: Tri,
    confirmation: Tri,
    invalidate: Tri,
    trigger_age_days: int,
    window: int | None,
) -> tuple[str, str]:
    if invalidate is Tri.TRUE:
        return "INVALIDATED", "失效条件成立"
    if trigger is Tri.TRUE:
        if confirmation is Tri.TRUE:
            return "CONFIRMED", "触发与确认条件均成立"
        if window is not None and trigger_age_days >= window:
            return "EXPIRED", "确认窗口到期仍未确认"
        return "ACTIVE", "已触发，等待确认"
    if trigger is Tri.FALSE:
        return "UNTRIGGERED", "触发条件未成立"
    return "UNTRIGGERED", "触发条件证据不足（UNKNOWN）"


def evaluate_scenarios(
    panel: SectorPanel,
    cfg: Idea006Config,
    i: int,
    metrics: dict[str, MetricValue],
    conditions: Mapping[str, Tri],
    trigger_age_days: int = 0,
) -> tuple[ScenarioEvaluation, ...]:
    close = panel.sector_closes[i]
    rs20 = _num(metrics["SECTOR_RS20"])
    diffusion = _num(metrics["DIFFUSION5"])
    above = _num(metrics["ABOVE_MA20"])
    ret5 = _num(metrics["RET5"])
    pullback = _num(metrics["PULLBACK_DEPTH"])
    amount_rel = _num(metrics["AMOUNT_REL_5_20"])
    window = cfg.k_confirm

    # 1) 继续走强
    t1 = [
        _cond("SECTOR_RS20", ">", "theta_rs", cfg.theta_rs, rs20, window),
    ]
    c1 = [
        _cond("DIFFUSION5", ">", "theta_spread", cfg.theta_spread, diffusion, window),
        _cond("ABOVE_MA20", ">=", "theta_b", cfg.theta_b, above, window),
    ]
    inv1 = [
        _cond("SECTOR_RS20", "<", "theta_rs_exit", cfg.theta_rs_exit, rs20, None),
        _cond("CLOSE", "<", "support_low", panel.support_low, close, None),
    ]
    s1 = _scenario_status(
        _aggregate(t1), _aggregate(c1), _aggregate(inv1), trigger_age_days, window
    )

    # 2) 震荡修复
    t2 = [
        _cond(
            "PULLBACK_DEPTH",
            "<=",
            "-theta_pb",
            None if cfg.theta_pb is None else -cfg.theta_pb,
            pullback,
            window,
        ),
        _cond(
            "AMOUNT_REL_5_20",
            "<",
            "theta_v_contract",
            cfg.theta_v_contract,
            amount_rel,
            window,
        ),
    ]
    c2 = [
        _cond("CLOSE", ">=", "support_low", panel.support_low, close, window),
        _cond("DIFFUSION5", ">", "theta_spread", cfg.theta_spread, diffusion, window),
    ]
    inv2 = [
        _cond("SECTOR_RS20", "<", "theta_rs_exit", cfg.theta_rs_exit, rs20, None),
        _cond("CLOSE", "<", "support_low", panel.support_low, close, None),
    ]
    s2 = _scenario_status(
        _aggregate(t2), _aggregate(c2), _aggregate(inv2), trigger_age_days, window
    )

    # 3) 恶化
    t3 = [
        _cond("SECTOR_RS20", "<", "theta_rs_exit", cfg.theta_rs_exit, rs20, window),
        _cond("ABOVE_MA20", "<", "theta_b_low", cfg.theta_b_low, above, window),
    ]
    c3 = [
        _cond("RET5", "<", "zero", 0.0, ret5, window),
    ]
    inv3 = [
        _cond("CLOSE", ">=", "support_low", panel.support_low, close, None),
        _cond("SECTOR_RS20", ">=", "theta_rs", cfg.theta_rs, rs20, None),
    ]
    s3 = _scenario_status(
        _aggregate(t3), _aggregate(c3), _aggregate(inv3), trigger_age_days, window
    )

    return (
        ScenarioEvaluation(
            "continue_strength", "继续走强", s1[0], s1[1], tuple(t1), tuple(c1), tuple(inv1)
        ),
        ScenarioEvaluation(
            "range_repair", "震荡修复", s2[0], s2[1], tuple(t2), tuple(c2), tuple(inv2)
        ),
        ScenarioEvaluation(
            "deterioration", "恶化", s3[0], s3[1], tuple(t3), tuple(c3), tuple(inv3)
        ),
    )


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


@dataclass
class SectorAssessment:
    sector_id: str
    cutoff: date
    metrics: dict[str, MetricValue]
    conditions: dict[str, Tri]
    stage_states: dict[str, Tri]
    stage_candidates: tuple[str, ...]
    stage_unknowns: tuple[str, ...]
    four_state_baseline: str
    fundamental_status: dict[str, Any]
    scenarios: tuple[ScenarioEvaluation, ...]
    market_context: str
    market_assessment_ref: dict[str, Any] | None
    unknowns: tuple[str, ...]
    candidate: dict[str, Any]

    def to_candidate_dict(self) -> dict[str, Any]:
        return self.candidate

    def to_json(self) -> str:
        return json.dumps(self.candidate, ensure_ascii=False, sort_keys=True)


def _index_for_cutoff(panel: SectorPanel, cutoff: date) -> int:
    if cutoff not in panel.dates:
        raise ValueError(f"cutoff {cutoff} is not a trading date in the panel")
    return panel.dates.index(cutoff)


def _rs_change(panel: SectorPanel, cfg: Idea006Config, i: int) -> float | None:
    now = _relative_return(panel.sector_closes, panel.benchmark_closes, i, cfg.ret_long_w)
    lag = i - cfg.diffusion_lag
    if lag < 0:
        return None
    before = _relative_return(panel.sector_closes, panel.benchmark_closes, lag, cfg.ret_long_w)
    now_value = _num(now)
    before_value = _num(before)
    if now_value is None or before_value is None:
        return None
    return now_value - before_value


def run_sector(
    panel: SectorPanel,
    config: Idea006Config,
    cutoff: date,
    *,
    fundamental_assessment: FundamentalAssessment | None = None,
    market_assessment_ref: dict[str, Any] | None = None,
    trigger_age_days: int = 0,
    config_ref: str = "UNCALIBRATED",
    method_ref: str = "IDEA-DESIGN-20261209-v1.1",
) -> SectorAssessment:
    """Run the deterministic sector-lifecycle core at ``cutoff``.

    ``market_assessment_ref=None`` yields ``market_context="UNKNOWN"`` and the
    sector is evaluated independently; a weak market never directly vetoes an
    independently strong sector.
    """
    panel.validate()
    i = _index_for_cutoff(panel, cutoff)
    if fundamental_assessment is not None:
        # Local copy: never mutate the caller's panel.
        panel = replace(panel, fundamental_assessment=fundamental_assessment)

    metrics = compute_metrics(panel, config, i)
    conditions = evaluate_conditions(panel, config, i, metrics)

    # Extra candidate proxies used by 酝酿/高潮, all config-driven.
    rs_change = _rs_change(panel, config, i)
    conditions["rs_change"] = tri_cmp(rs_change, ">", config.theta_rs_improve)
    conditions["weak_history"] = tri_cmp(_num(metrics["SECTOR_RS20"]), "<=", config.theta_rs_weak)
    conditions["amount_extreme"] = tri_cmp(
        _num(metrics["AMOUNT_REL_5_20"]), ">=", config.theta_v_extreme
    )
    conditions["concentration_extreme"] = tri_cmp(
        _num(metrics["CONCENTRATION_SECTOR"]), ">=", config.theta_conc
    )

    stages = evaluate_stages(conditions, config)
    four_state = four_state_baseline(conditions)
    scenarios = evaluate_scenarios(panel, config, i, metrics, conditions, trigger_age_days)

    candidates = tuple(label for label in STAGE_LABELS if stages[label] is Tri.TRUE)
    unknown_stages = tuple(label for label in STAGE_LABELS if stages[label] is Tri.UNKNOWN)

    fa = panel.fundamental_assessment
    fundamental_status: dict[str, Any]
    if fa is None:
        fundamental_status = {
            "status": "UNKNOWN",
            "assessor": "HUMAN_ASSESSMENT",
            "reason": "FUNDAMENTAL_ASSESSMENT_NOT_PROVIDED",
            "verified_items": None,
            "declared_items": None,
            "evidence_refs": [],
        }
    else:
        coverage = fa.verified_items / fa.declared_items if fa.declared_items > 0 else None
        fundamental_status = {
            "status": fa.status,
            "assessor": "HUMAN_ASSESSMENT",
            "verified_items": fa.verified_items,
            "declared_items": fa.declared_items,
            "coverage": coverage,
            "as_of": fa.as_of.isoformat() if fa.as_of else None,
            "evidence_refs": list(fa.evidence_refs),
        }

    market_context = "UNKNOWN" if market_assessment_ref is None else "PROVIDED"

    unknowns: list[str] = []
    for metric in metrics.values():
        if metric.status in ("UNKNOWN", "MISSING", "UNDEFINED", "CONFLICT"):
            unknowns.append(f"{metric.metric_id}:{metric.status}:{metric.reason}")
    for label in unknown_stages:
        unknowns.append(f"stage:{label}:UNKNOWN")
    if market_assessment_ref is None:
        unknowns.append("market_context:UNKNOWN")
    if fa is None:
        unknowns.append("fundamental_status:UNKNOWN")

    support_refs = [f"stage:{label}" for label in candidates]
    support_refs.extend(f"metric:{m.metric_id}" for m in metrics.values() if m.status == "COMPUTED")
    counter_refs = [f"stage:{label}" for label in candidates if label in ("分歧", "退潮")]
    counter_refs.extend(
        f"unknown:{m.metric_id}:{m.reason}"
        for m in metrics.values()
        if m.status in ("UNKNOWN", "MISSING", "UNDEFINED", "CONFLICT")
    )

    valid_days = config.valid_until_days
    valid_until = (
        (cutoff + timedelta(days=valid_days)).isoformat() if valid_days is not None else None
    )
    pit_ok = panel.membership is not None and panel.membership.has_effective_and_known_dates
    membership_pit_status = (
        "AVAILABLE" if pit_ok else ("NOT_PIT" if panel.membership is not None else "MISSING")
    )

    candidate: dict[str, Any] = {
        "schema_id": "idea.sector-assessment@0.1",
        "schema_version": "0.1",
        "status": "PROPOSED",
        "owner": "RESEARCH_CANDIDATE",
        "authority": False,
        "investment_value": "UNKNOWN",
        "sector_ref": {"kind": "SECTOR", "id": panel.sector_id},
        "membership_ref": {
            "source": panel.membership_source,
            "pit_membership_available": pit_ok,
        },
        "market_assessment_ref": market_assessment_ref,
        "market_context": market_context,
        "cutoff": cutoff.isoformat(),
        "observed_period": {
            "start": panel.dates[0].isoformat(),
            "end": cutoff.isoformat(),
        },
        "sentiment_stage_candidates": list(candidates),
        "sentiment_stage_unknowns": list(unknown_stages),
        "sentiment_stage_states": {k: v.value for k, v in stages.items()},
        "four_state_baseline": four_state,
        "fundamental_status": fundamental_status,
        "metrics": {mid: m.as_dict() for mid, m in metrics.items()},
        "conditions": {k: v.value for k, v in conditions.items()},
        "support_refs": support_refs,
        "counter_refs": counter_refs,
        "three_scenarios": [s.as_dict() for s in scenarios],
        "unknowns": unknowns,
        "quality": {
            "real_strict_pit": "UNKNOWN",
            "membership_pit": membership_pit_status,
            "empirical_status": "NOTRUN",
            "param_status": config.param_status,
        },
        "method_ref": method_ref,
        "config_ref": config_ref,
        "config": config.as_dict(),
        "valid_until": valid_until,
    }

    return SectorAssessment(
        sector_id=panel.sector_id,
        cutoff=cutoff,
        metrics=metrics,
        conditions=conditions,
        stage_states=stages,
        stage_candidates=candidates,
        stage_unknowns=unknown_stages,
        four_state_baseline=four_state,
        fundamental_status=fundamental_status,
        scenarios=scenarios,
        market_context=market_context,
        market_assessment_ref=market_assessment_ref,
        unknowns=tuple(unknowns),
        candidate=candidate,
    )
