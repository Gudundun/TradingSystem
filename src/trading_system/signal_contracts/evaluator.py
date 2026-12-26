"""ADR-008 Stage 3 pure-offline strict-PIT module scorecard and ablation engine.

Computes Scorecard B (single-module independent KPIs) and leave-one-out
ablation marginal contributions strictly on out-of-sample forward HFQ returns.
Zero parameter mutation, zero LLM tokens, zero external dependencies.

Governance boundary: all outputs remain ``status="PROPOSED"``,
``authority=False``, ``investment_value="UNKNOWN"``,
``live_execution_blocked=True``, and ``broker_connected=False``.
"""

from __future__ import annotations

import collections
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from trading_system.signal_contracts.aggregator import aggregate_signal_vectors
from trading_system.signal_contracts.models import (
    GOVERNANCE_FLAGS,
    ConflictStatus,
    MarketRegime,
    ModuleSignalVector,
)

MODULE_SCORECARD_SCHEMA = "ts.signal_contracts.module_scorecard@1.0"
SYSTEM_ABLATION_SCHEMA = "ts.signal_contracts.system_ablation@1.0"


@dataclass(frozen=True)
class SignalObservation:
    """One strict-PIT signal vector paired with realized forward HFQ outcomes."""

    vector: ModuleSignalVector
    forward_return_20d: float | None = None
    forward_excess_20d: float | None = None
    forward_return_60d: float | None = None
    forward_excess_60d: float | None = None
    forward_max_drawdown_20d: float | None = None
    benchmark_return_20d: float | None = None
    regime: MarketRegime = MarketRegime.UNKNOWN

    def excess_for_horizon(self, horizon_days: int) -> float | None:
        if horizon_days == 60:
            return (
                self.forward_excess_60d
                if self.forward_excess_60d is not None
                else self.forward_return_60d
            )
        return (
            self.forward_excess_20d
            if self.forward_excess_20d is not None
            else self.forward_return_20d
        )


def _average_ranks(values: Sequence[float]) -> list[float]:
    n = len(values)
    indexed = sorted(enumerate(values), key=lambda pair: pair[1])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and indexed[j + 1][1] == indexed[i][1]:
            j += 1
        avg_rank = 0.5 * (i + j) + 1.0
        for k in range(i, j + 1):
            ranks[indexed[k][0]] = avg_rank
        i = j + 1
    return ranks


def _pearson(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    n = len(xs)
    if n < 3 or n != len(ys):
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    dx = [x - mx for x in xs]
    dy = [y - my for y in ys]
    vx = sum(a * a for a in dx)
    vy = sum(b * b for b in dy)
    if vx <= 1e-18 or vy <= 1e-18:
        return None
    corr = sum(a * b for a, b in zip(dx, dy, strict=True)) / math.sqrt(vx * vy)
    return max(-1.0, min(1.0, corr))


def spearman_rank_ic(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    """Compute exact tie-aware Spearman rank correlation (Rank IC)."""

    if len(xs) < 3 or len(xs) != len(ys):
        return None
    return _pearson(_average_ranks(xs), _average_ranks(ys))


def compute_icir(
    ic_series: Sequence[float],
) -> tuple[float | None, float | None, float | None]:
    """Return ``(mean_ic, std_ic, icir)`` from a sequence of period ICs."""

    clean = [float(v) for v in ic_series if math.isfinite(v)]
    if not clean:
        return None, None, None
    mean_ic = sum(clean) / len(clean)
    if len(clean) < 2:
        return round(mean_ic, 6), None, None
    variance = sum((v - mean_ic) ** 2 for v in clean) / (len(clean) - 1)
    std_ic = math.sqrt(max(0.0, variance))
    icir = (mean_ic / std_ic) if std_ic > 1e-12 else None
    return (
        round(mean_ic, 6),
        round(std_ic, 6),
        round(icir, 6) if icir is not None else None,
    )


def _mean_or_none(values: Sequence[float]) -> float | None:
    if not values:
        return None
    return round(sum(values) / len(values), 6)


def _bucket_stats(
    pairs: Sequence[tuple[float, float]],
) -> tuple[float | None, float | None, float | None, bool | None]:
    """Compute 3-tertile (Low / Mid / High score) forward excess return stats."""

    if len(pairs) < 6:
        return None, None, None, None
    ordered = sorted(pairs, key=lambda item: item[0])
    n = len(ordered)
    k = max(2, n // 3)
    bottom = [y for _x, y in ordered[:k]]
    mid = [y for _x, y in ordered[k : n - k]]
    top = [y for _x, y in ordered[n - k :]]
    top_mean = sum(top) / len(top)
    bot_mean = sum(bottom) / len(bottom)
    mid_mean = (sum(mid) / len(mid)) if mid else 0.5 * (top_mean + bot_mean)
    spread = top_mean - bot_mean
    monotone = bool(top_mean > mid_mean > bot_mean)
    return round(top_mean, 6), round(bot_mean, 6), round(spread, 6), monotone


@dataclass(frozen=True)
class ModuleScorecard:
    """ADR-008 Scorecard B report for a single standardized module."""

    module_id: str
    horizon_days: int
    total_observations: int
    active_observations: int
    coverage_rate: float
    distinct_dates: int
    m3_sample_ready: bool
    m3_gaps_cn: tuple[str, ...]
    pooled_rank_ic: float | None
    cross_sectional_periods: int
    mean_rank_ic: float | None
    std_rank_ic: float | None
    icir: float | None
    ic_hit_rate: float | None
    top_bucket_mean_excess: float | None
    bottom_bucket_mean_excess: float | None
    top_minus_bottom_spread: float | None
    is_monotone_3bucket: bool | None
    veto_or_avoid_count: int
    veto_hit_rate: float | None
    net_veto_contribution: float | None
    veto_avoided_loss_mean: float | None
    veto_false_alarm_cost_mean: float | None
    regime_pooled_ic: dict[str, float | None]
    verdict_code: str
    verdict_cn: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": MODULE_SCORECARD_SCHEMA,
            **GOVERNANCE_FLAGS,
            "module_id": self.module_id,
            "horizon_days": self.horizon_days,
            "total_observations": self.total_observations,
            "active_observations": self.active_observations,
            "coverage_rate": self.coverage_rate,
            "distinct_dates": self.distinct_dates,
            "m3_sample_ready": self.m3_sample_ready,
            "m3_gaps_cn": list(self.m3_gaps_cn),
            "pooled_rank_ic": self.pooled_rank_ic,
            "cross_sectional_periods": self.cross_sectional_periods,
            "mean_rank_ic": self.mean_rank_ic,
            "std_rank_ic": self.std_rank_ic,
            "icir": self.icir,
            "ic_hit_rate": self.ic_hit_rate,
            "top_bucket_mean_excess": self.top_bucket_mean_excess,
            "bottom_bucket_mean_excess": self.bottom_bucket_mean_excess,
            "top_minus_bottom_spread": self.top_minus_bottom_spread,
            "is_monotone_3bucket": self.is_monotone_3bucket,
            "veto_or_avoid_count": self.veto_or_avoid_count,
            "veto_hit_rate": self.veto_hit_rate,
            "net_veto_contribution": self.net_veto_contribution,
            "veto_avoided_loss_mean": self.veto_avoided_loss_mean,
            "veto_false_alarm_cost_mean": self.veto_false_alarm_cost_mean,
            "regime_pooled_ic": dict(self.regime_pooled_ic),
            "verdict_code": self.verdict_code,
            "verdict_cn": self.verdict_cn,
        }


def evaluate_module_scorecard(
    module_id: str,
    observations: Sequence[SignalObservation],
    *,
    horizon_days: int = 20,
    min_coverage: float = 0.10,
    avoid_score_threshold: float = -0.50,
    m3_min_triggers: int = 100,
    m3_min_span_days: int = 1095,
) -> ModuleScorecard:
    """Evaluate one module's independent historical KPIs (ADR-008 Scorecard B)."""

    relevant = [o for o in observations if o.vector.module_id == module_id]
    total = len(relevant)
    active_pairs: list[tuple[SignalObservation, float]] = []
    dates_seen: set[str] = set()
    by_date: dict[str, list[tuple[float, float]]] = collections.defaultdict(list)
    by_regime: dict[str, list[tuple[float, float]]] = collections.defaultdict(list)
    veto_excesses: list[float] = []

    for obs in relevant:
        if obs.vector.as_of:
            dates_seen.add(obs.vector.as_of)
        fwd = obs.excess_for_horizon(horizon_days)
        if fwd is None or not math.isfinite(fwd):
            continue
        if obs.vector.coverage < min_coverage and obs.vector.gate == 1:
            continue
        active_pairs.append((obs, fwd))
        if obs.vector.as_of:
            by_date[obs.vector.as_of].append((obs.vector.score, fwd))
        reg_key = (
            obs.regime.value if obs.regime != MarketRegime.UNKNOWN else obs.vector.regime.value
        )
        by_regime[reg_key].append((obs.vector.score, fwd))
        if obs.vector.gate == 0 or obs.vector.score <= avoid_score_threshold:
            veto_excesses.append(fwd)

    active_count = len(active_pairs)
    coverage_rate = round(active_count / total, 6) if total > 0 else 0.0
    distinct_dates = len(dates_seen)
    span_days = 0
    if len(dates_seen) >= 2:
        try:
            sorted_dts = sorted(dates_seen)
            span_days = (
                date.fromisoformat(sorted_dts[-1][:10]) - date.fromisoformat(sorted_dts[0][:10])
            ).days
        except ValueError:
            span_days = 0

    m3_gaps: list[str] = []
    if span_days < m3_min_span_days:
        m3_gaps.append(
            f"历史跨度仅 {span_days} 自然日（{distinct_dates} 个评估期），"
            f"未达 M3 门槛（≥{m3_min_span_days} 自然日/约3年牛熊周期）"
        )
    if active_count < m3_min_triggers:
        m3_gaps.append(
            f"有效样本仅 {active_count} 条，未达 M3 门槛（≥{m3_min_triggers} 条独立样本）"
        )
    m3_ready = len(m3_gaps) == 0

    pooled_xs = [o.vector.score for o, _y in active_pairs]
    pooled_ys = [y for _o, y in active_pairs]
    pooled_ic_raw = spearman_rank_ic(pooled_xs, pooled_ys)
    pooled_ic = round(pooled_ic_raw, 6) if pooled_ic_raw is not None else None

    period_ics: list[float] = []
    for dt in sorted(by_date):
        pairs = by_date[dt]
        if len(pairs) >= 4:
            ic_val = spearman_rank_ic([a for a, _ in pairs], [b for _, b in pairs])
            if ic_val is not None:
                period_ics.append(ic_val)

    mean_ic, std_ic, icir = compute_icir(period_ics)
    ic_hit_rate = (
        round(sum(1 for v in period_ics if v > 0.0) / len(period_ics), 6) if period_ics else None
    )

    top_m, bot_m, spread, monotone = _bucket_stats(list(zip(pooled_xs, pooled_ys, strict=True)))

    veto_count = len(veto_excesses)
    if veto_count > 0:
        hits = [v for v in veto_excesses if v < 0.0]
        misses = [v for v in veto_excesses if v > 0.0]
        veto_hit_rate: float | None = round(len(hits) / veto_count, 6)
        net_veto_contrib: float | None = round(-(sum(veto_excesses) / veto_count), 6)
        avoided_loss_mean: float | None = round(-sum(hits) / len(hits), 6) if hits else 0.0
        false_alarm_cost_mean: float | None = round(sum(misses) / len(misses), 6) if misses else 0.0
    else:
        veto_hit_rate = None
        net_veto_contrib = None
        avoided_loss_mean = None
        false_alarm_cost_mean = None

    regime_ic: dict[str, float | None] = {}
    for reg_key, pairs in sorted(by_regime.items()):
        r_ic = spearman_rank_ic([a for a, _ in pairs], [b for _, b in pairs])
        regime_ic[reg_key] = round(r_ic, 6) if r_ic is not None else None

    # Honest plain-Chinese verdict
    primary_ic = mean_ic if mean_ic is not None else pooled_ic
    if active_count < 20:
        verdict_code = "INSUFFICIENT_SAMPLES_FOR_VERDICT"
        verdict_cn = "样本不足（<20条），暂不下质量结论，继续沉淀数据。"
    elif primary_ic is not None and primary_ic >= 0.03 and (spread is None or spread > 0.0):
        verdict_code = "PROMISING_RANKER"
        verdict_cn = "具备正向排序区分度（高分组跑赢低分组），可保留为核心进攻/排序参考。"
    elif (
        veto_count >= 10
        and net_veto_contrib is not None
        and net_veto_contrib > 0.005
        and (veto_hit_rate or 0.0) >= 0.52
    ):
        verdict_code = "EFFECTIVE_RISK_GUARD"
        verdict_cn = "作为防守/回避闸门具有正向净避坑贡献（规避损失大于误杀机会成本）。"
    elif primary_ic is not None and primary_ic <= -0.03:
        verdict_code = "NEGATIVE_DRAG_NEEDS_REVIEW"
        verdict_cn = "当前样本下呈负向排序（高分反跑输低分），建议复核规则方向或降权观察。"
    else:
        verdict_code = "NEUTRAL_OR_NOISY"
        verdict_cn = "当前样本下排序信号接近中性/噪音，暂不具备调参依据。"

    return ModuleScorecard(
        module_id=module_id,
        horizon_days=horizon_days,
        total_observations=total,
        active_observations=active_count,
        coverage_rate=coverage_rate,
        distinct_dates=distinct_dates,
        m3_sample_ready=m3_ready,
        m3_gaps_cn=tuple(m3_gaps),
        pooled_rank_ic=pooled_ic,
        cross_sectional_periods=len(period_ics),
        mean_rank_ic=mean_ic,
        std_rank_ic=std_ic,
        icir=icir,
        ic_hit_rate=ic_hit_rate,
        top_bucket_mean_excess=top_m,
        bottom_bucket_mean_excess=bot_m,
        top_minus_bottom_spread=spread,
        is_monotone_3bucket=monotone,
        veto_or_avoid_count=veto_count,
        veto_hit_rate=veto_hit_rate,
        net_veto_contribution=net_veto_contrib,
        veto_avoided_loss_mean=avoided_loss_mean,
        veto_false_alarm_cost_mean=false_alarm_cost_mean,
        regime_pooled_ic=regime_ic,
        verdict_code=verdict_code,
        verdict_cn=verdict_cn,
    )


@dataclass(frozen=True)
class AblationEntry:
    """Marginal contribution when unplugging one module from the ensemble."""

    module_id: str
    without_module_ic: float | None
    marginal_ic_contribution: float | None
    without_module_spread: float | None
    marginal_spread_contribution: float | None
    diagnosis_cn: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "module_id": self.module_id,
            "without_module_ic": self.without_module_ic,
            "marginal_ic_contribution": self.marginal_ic_contribution,
            "without_module_spread": self.without_module_spread,
            "marginal_spread_contribution": self.marginal_spread_contribution,
            "diagnosis_cn": self.diagnosis_cn,
        }


@dataclass(frozen=True)
class SystemAblationReport:
    """Full-ensemble evaluation, leave-one-out ablation, and conflict stats."""

    horizon_days: int
    panel_observations: int
    full_system_pooled_ic: float | None
    full_system_top_minus_bottom: float | None
    conflict_wait_count: int
    conflict_mean_forward_excess: float | None
    conflict_mean_max_drawdown: float | None
    ablation_entries: tuple[AblationEntry, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": SYSTEM_ABLATION_SCHEMA,
            **GOVERNANCE_FLAGS,
            "horizon_days": self.horizon_days,
            "panel_observations": self.panel_observations,
            "full_system_pooled_ic": self.full_system_pooled_ic,
            "full_system_top_minus_bottom": self.full_system_top_minus_bottom,
            "conflict_wait_count": self.conflict_wait_count,
            "conflict_mean_forward_excess": self.conflict_mean_forward_excess,
            "conflict_mean_max_drawdown": self.conflict_mean_max_drawdown,
            "ablation_entries": [e.to_dict() for e in self.ablation_entries],
        }


def evaluate_system_ablation(
    observations: Sequence[SignalObservation],
    *,
    base_weights: Mapping[str, float] | None = None,
    horizon_days: int = 20,
) -> SystemAblationReport:
    """Run ADR-008 leave-one-out ablation across multi-module ``(as_of, symbol)`` panels."""

    grouped: dict[tuple[str, str], list[SignalObservation]] = collections.defaultdict(list)
    all_modules: set[str] = set()
    for obs in observations:
        if obs.vector.as_of is None:
            continue
        fwd = obs.excess_for_horizon(horizon_days)
        if fwd is None or not math.isfinite(fwd):
            continue
        grouped[(obs.vector.as_of, obs.vector.symbol)].append(obs)
        all_modules.add(obs.vector.module_id)

    def _run_subset(
        excluded_module: str | None,
    ) -> tuple[float | None, float | None, int, list[float], list[float]]:
        pairs: list[tuple[float, float]] = []
        conflict_ex: list[float] = []
        conflict_dd: list[float] = []
        for (_dt, _sym), obs_list in sorted(grouped.items()):
            vecs = [o.vector for o in obs_list if o.vector.module_id != excluded_module]
            if not vecs:
                continue
            fwd = obs_list[0].excess_for_horizon(horizon_days)
            if fwd is None:
                continue
            agg = aggregate_signal_vectors(vecs, base_weights=base_weights)
            if agg.conflict_status == ConflictStatus.INSUFFICIENT_COVERAGE:
                continue
            pairs.append((agg.system_score, fwd))
            if agg.conflict_status == ConflictStatus.CONFLICT_WAIT:
                conflict_ex.append(fwd)
                dd = obs_list[0].forward_max_drawdown_20d
                if dd is not None and math.isfinite(dd):
                    conflict_dd.append(dd)
        ic_val = spearman_rank_ic([a for a, _ in pairs], [b for _, b in pairs])
        _t, _b, spread_val, _m = _bucket_stats(pairs)
        return (
            round(ic_val, 6) if ic_val is not None else None,
            spread_val,
            len(pairs),
            conflict_ex,
            conflict_dd,
        )

    full_ic, full_spread, panel_n, conf_ex, conf_dd = _run_subset(None)

    entries: list[AblationEntry] = []
    for mod_id in sorted(all_modules):
        wo_ic, wo_spread, _n, _ce, _cd = _run_subset(mod_id)
        marg_ic = round(full_ic - wo_ic, 6) if full_ic is not None and wo_ic is not None else None
        marg_sp = (
            round(full_spread - wo_spread, 6)
            if full_spread is not None and wo_spread is not None
            else None
        )
        if marg_ic is None:
            diag = "有效面板样本不足，暂无法判定边际消融贡献。"
        elif marg_ic >= 0.01:
            diag = f"正向贡献（拔掉后全系统 Rank IC 下降 {marg_ic:+.4f}，不可替代价值明显）。"
        elif marg_ic <= -0.01:
            diag = (
                f"当前样本下存在拖累（拔掉后全系统 Rank IC 反而提升 "
                f"{-marg_ic:+.4f}，建议复核降权）。"
            )
        else:
            diag = f"边际影响温和（Rank IC 变化 {marg_ic:+.4f}，与其余模块存在一定相关性）。"
        entries.append(
            AblationEntry(
                module_id=mod_id,
                without_module_ic=wo_ic,
                marginal_ic_contribution=marg_ic,
                without_module_spread=wo_spread,
                marginal_spread_contribution=marg_sp,
                diagnosis_cn=diag,
            )
        )

    return SystemAblationReport(
        horizon_days=horizon_days,
        panel_observations=panel_n,
        full_system_pooled_ic=full_ic,
        full_system_top_minus_bottom=full_spread,
        conflict_wait_count=len(conf_ex),
        conflict_mean_forward_excess=_mean_or_none(conf_ex),
        conflict_mean_max_drawdown=_mean_or_none(conf_dd),
        ablation_entries=tuple(entries),
    )
