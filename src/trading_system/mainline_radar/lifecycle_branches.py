"""Seven-stage lifecycle inference and extensible non-standard branch rules.

The lifecycle vocabulary and Kleene three-valued logic are imported directly
from :mod:`trading_system.market_radar.sector_engine`; this module never
forks the canonical stage labels or the ``Tri`` implementation.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from statistics import fmean
from typing import Protocol

from trading_system.mainline_radar.config import (
    resolve_config,
    stage_conditions_from_config,
)
from trading_system.mainline_radar.regime_adapter import EffectiveRadarParams
from trading_system.mainline_radar.tdx_blocks import DailyBar, truncate_bars
from trading_system.market_radar.sector_engine import (
    STAGE_LABELS,
    Tri,
    tri_and,
    tri_cmp,
    tri_not,
    tri_or,
)

MetricNumber = float | int | bool | None
MetricMap = Mapping[str, MetricNumber]
StageHistory = tuple[tuple[str, ...], ...]

CATALYST_HOOK_STATUS = "PHASE2_PENDING_BLANK"
BRANCH_IDS = (
    "DIRECT_GAP_SKIP_INCUBATION",
    "FALSE_START_ABORT",
    "HIGH_SIDEWAYS_RELAY",
    "ONE_DAY_FAN_SPIKE",
    "WAVE2_REVIVAL_CANDIDATE",
)


@dataclass(frozen=True)
class BranchContext:
    """Causal inputs available to every branch rule."""

    index_metrics: MetricMap
    cohort_metrics: MetricMap
    stage_history: StageHistory
    effective_params: EffectiveRadarParams
    catalyst_hook: Mapping[str, object] | None = None

    @property
    def prior_stages(self) -> StageHistory:
        return self.stage_history


@dataclass(frozen=True)
class BranchSignal:
    branch_id: str
    branch_cn: str
    severity: str
    watch_action_cn: str
    evidence_cn: str

    def as_dict(self) -> dict[str, str]:
        return {
            "branch_id": self.branch_id,
            "branch_cn": self.branch_cn,
            "severity": self.severity,
            "watch_action_cn": self.watch_action_cn,
            "evidence_cn": self.evidence_cn,
        }


class BranchRule(Protocol):
    """Extension point for future non-standard lifecycle branches."""

    branch_id: str

    def evaluate(self, ctx: BranchContext) -> BranchSignal | None: ...


class BranchRegistry:
    """Ordered registry; every registered rule is evaluated and none overwrites another."""

    def __init__(self, rules: Sequence[BranchRule] = ()) -> None:
        self._rules: list[BranchRule] = []
        for rule in rules:
            self.register(rule)

    @property
    def rules(self) -> tuple[BranchRule, ...]:
        return tuple(self._rules)

    def register(self, rule: BranchRule) -> BranchRegistry:
        if any(existing.branch_id == rule.branch_id for existing in self._rules):
            raise ValueError(f"duplicate branch_id: {rule.branch_id}")
        self._rules.append(rule)
        return self

    def evaluate_all(self, ctx: BranchContext) -> tuple[BranchSignal, ...]:
        signals: list[BranchSignal] = []
        for rule in self._rules:
            signal = rule.evaluate(ctx)
            if signal is not None:
                signals.append(signal)
        return tuple(signals)


def _metric_float(mapping: Mapping[str, object], key: str) -> float | None:
    value = mapping.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _metric_int(mapping: Mapping[str, object], key: str) -> int | None:
    value = _metric_float(mapping, key)
    if value is None:
        return None
    return int(round(value))


def _metric_bool(mapping: Mapping[str, object], key: str) -> bool | None:
    value = mapping.get(key)
    return value if isinstance(value, bool) else None


def _param_float(params: Mapping[str, float | int], key: str, default: float) -> float:
    value = params.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return default
    return float(value)


def _param_int(params: Mapping[str, float | int], key: str, default: int) -> int:
    return max(1, int(round(_param_float(params, key, float(default)))))


def _stage_age(history: StageHistory, labels: tuple[str, ...]) -> int | None:
    for age, stages in enumerate(reversed(history), start=1):
        if any(label in stages for label in labels):
            return age
    return None


def _history_has_recent(history: StageHistory, labels: tuple[str, ...], lookback: int) -> bool:
    return any(any(label in stages for label in labels) for stages in history[-lookback:])


class _DirectGapSkipIncubation:
    branch_id = "DIRECT_GAP_SKIP_INCUBATION"

    def evaluate(self, ctx: BranchContext) -> BranchSignal | None:
        params = ctx.effective_params.branch_params
        gap = _metric_float(ctx.index_metrics, "gap_open")
        ret1d = _metric_float(ctx.index_metrics, "ret1d")
        volume_ratio = _metric_float(ctx.index_metrics, "volume_ratio_1_5")
        close = _metric_float(ctx.index_metrics, "close")
        ma20 = _metric_float(ctx.index_metrics, "ma20")
        min_gap = _param_float(params, "direct_gap_min_gap", 0.03)
        min_ret = _param_float(params, "direct_gap_min_ret1d", 0.04)
        required_volume = _param_float(params, "direct_gap_required_volume_ratio", 1.5)
        if None in (gap, ret1d, volume_ratio, close, ma20):
            return None
        if _history_has_recent(ctx.stage_history, ("酝酿",), 5):
            return None
        assert gap is not None and ret1d is not None and volume_ratio is not None
        assert close is not None and ma20 is not None
        if gap < min_gap or ret1d < min_ret or volume_ratio < required_volume:
            return None
        if close < ma20:
            return None
        hook_note = "价格量能代理，未核验新闻；催化和公告待二期接入"
        if ctx.catalyst_hook:
            hook_note = "存在预留催化输入，但当前仍不视为已核验新闻"
        return BranchSignal(
            branch_id=self.branch_id,
            branch_cn="突发催化跳过酝酿",
            severity="WATCH",
            watch_action_cn="核查是否放量突破且至少3只成分股共振，防一日游追高",
            evidence_cn=(
                f"阶段历史近5日未见酝酿；跳空{gap:.2%}、单日涨{ret1d:.2%}、"
                f"量比{volume_ratio:.2f}、收盘站上MA20。{hook_note}。"
            ),
        )


class _FalseStartAbort:
    branch_id = "FALSE_START_ABORT"

    def evaluate(self, ctx: BranchContext) -> BranchSignal | None:
        params = ctx.effective_params.branch_params
        max_days = _param_int(params, "false_start_max_days", 4)
        drawdown_trigger = _param_float(params, "false_start_drawdown_trigger", 0.05)
        age = _stage_age(ctx.stage_history, ("启动",))
        if age is None or age > max_days:
            return None
        close = _metric_float(ctx.index_metrics, "close")
        ma20 = _metric_float(ctx.index_metrics, "ma20")
        origin = _metric_float(ctx.index_metrics, "launch_origin_price")
        drawdown = _metric_float(ctx.index_metrics, "drawdown_from_20d_high")
        ret1d = _metric_float(ctx.index_metrics, "ret1d")
        active = _metric_float(ctx.cohort_metrics, "active_breakout_count")
        diffusion = _metric_float(ctx.cohort_metrics, "diffusion_5d")
        min_active = _tracks_min_cohort_active(ctx.effective_params, 3)

        back_to_origin = origin is not None and close is not None and close <= origin
        below_ma20 = ma20 is not None and close is not None and close < ma20
        deep_pullback = drawdown is not None and drawdown >= drawdown_trigger
        weak_after_launch = ret1d is not None and ret1d < 0 and (below_ma20 or deep_pullback)
        diffusion_failed = (
            active is not None and diffusion is not None and active < min_active and diffusion < 0
        )
        if not (back_to_origin or weak_after_launch or diffusion_failed):
            return None
        return BranchSignal(
            branch_id=self.branch_id,
            branch_cn="假启动夭折",
            severity="HIGH",
            watch_action_cn="移出主升观察名单，等待重新放量突破并确认集团军扩散",
            evidence_cn=(
                f"启动后{age}个交易日内走弱；回到启动起点={back_to_origin}、"
                f"跌破MA20={below_ma20}、回撤={drawdown if drawdown is not None else '未知'}、"
                f"扩散失败={diffusion_failed}。"
            ),
        )


class _HighSidewaysRelay:
    branch_id = "HIGH_SIDEWAYS_RELAY"

    def evaluate(self, ctx: BranchContext) -> BranchSignal | None:
        params = ctx.effective_params.branch_params
        min_days = _param_int(params, "high_sideways_min_days", 5)
        max_days = _param_int(params, "high_sideways_max_days", 12)
        max_days = max(min_days, max_days)
        pullback_tolerance = _param_float(params, "high_sideways_pullback_tolerance", 0.12)
        ma_tolerance = _param_float(params, "high_sideways_ma20_tolerance", 0.01)
        min_amount_rel = _param_float(params, "high_sideways_min_amount_rel", 0.8)
        age = _stage_age(ctx.stage_history, ("高潮",))
        if age is None or age < min_days or age > max_days:
            return None
        close = _metric_float(ctx.index_metrics, "close")
        ma20 = _metric_float(ctx.index_metrics, "ma20")
        drawdown = _metric_float(ctx.index_metrics, "drawdown_from_20d_high")
        amount_rel = _metric_float(ctx.index_metrics, "amount_rel_5_20")
        if None in (close, ma20, drawdown, amount_rel):
            return None
        assert close is not None and ma20 is not None
        assert drawdown is not None and amount_rel is not None
        holds_ma20 = close >= ma20 * (1.0 - ma_tolerance)
        controlled = drawdown <= pullback_tolerance
        turnover_alive = amount_rel >= min_amount_rel
        if not (holds_ma20 and controlled and turnover_alive):
            return None
        return BranchSignal(
            branch_id=self.branch_id,
            branch_cn="高位横盘空中加油",
            severity="WATCH",
            watch_action_cn="观察MA20支撑与换手是否延续，跌破则转为分歧或退潮",
            evidence_cn=(
                f"高潮后第{age}日（适配窗口{min_days}-{max_days}日）；"
                f"回撤{drawdown:.2%}≤{pullback_tolerance:.2%}，"
                f"收盘守住MA20，成交额相对20日{amount_rel:.2f}倍。"
            ),
        )


class _OneDayFanSpike:
    branch_id = "ONE_DAY_FAN_SPIKE"

    def evaluate(self, ctx: BranchContext) -> BranchSignal | None:
        params = ctx.effective_params.branch_params
        lookback = _param_int(params, "one_day_spike_lookback_days", 3)
        contract_ratio = _param_float(params, "one_day_spike_volume_contract_ratio", 0.65)
        min_drop = _param_float(params, "one_day_spike_min_followup_drop", 0.03)
        days_since = _metric_int(ctx.index_metrics, "days_since_spike")
        volume_ratio = _metric_float(ctx.index_metrics, "spike_volume_ratio")
        post_return = _metric_float(ctx.index_metrics, "post_spike_return")
        if days_since is None or days_since < 1 or days_since > lookback:
            return None
        if volume_ratio is None or post_return is None:
            return None
        if volume_ratio > contract_ratio or post_return > -min_drop:
            return None
        diffusion = _metric_float(ctx.cohort_metrics, "diffusion_5d")
        diffusion_note = f"，5日扩散度{diffusion:.2f}" if diffusion is not None else ""
        return BranchSignal(
            branch_id=self.branch_id,
            branch_cn="电风扇一日游脉冲",
            severity="WARNING",
            watch_action_cn="不追次日反抽，等成交额重新扩张且至少3只成分股同步走强",
            evidence_cn=(
                f"{days_since}日前单日脉冲后量能骤缩至{volume_ratio:.2f}倍，"
                f"脉冲后回落{abs(post_return):.2%}{diffusion_note}。"
            ),
        )


class _Wave2RevivalCandidate:
    branch_id = "WAVE2_REVIVAL_CANDIDATE"

    def evaluate(self, ctx: BranchContext) -> BranchSignal | None:
        params = ctx.effective_params.branch_params
        min_washout = _param_int(params, "wave2_min_washout_days", 3)
        required_volume = _param_float(params, "wave2_required_volume_ratio", 1.2)
        min_rs5 = _param_float(params, "wave2_min_rs5", 0.02)
        age = _stage_age(ctx.stage_history, ("退潮",))
        if age is None or age < min_washout:
            return None
        close = _metric_float(ctx.index_metrics, "close")
        ma20 = _metric_float(ctx.index_metrics, "ma20")
        volume_ratio = _metric_float(ctx.index_metrics, "volume_ratio_1_5")
        rs5 = _metric_float(ctx.index_metrics, "rs5")
        reclaim = _metric_bool(ctx.index_metrics, "reclaim_ma20")
        if reclaim is None:
            streak = _metric_int(ctx.index_metrics, "above_ma20_streak")
            reclaim = streak == 1 if streak is not None else None
        if None in (close, ma20, volume_ratio, rs5, reclaim):
            return None
        assert close is not None and ma20 is not None
        assert volume_ratio is not None and rs5 is not None
        if reclaim is not True or close < ma20:
            return None
        if volume_ratio < required_volume or rs5 < min_rs5:
            return None
        return BranchSignal(
            branch_id=self.branch_id,
            branch_cn="二波重启候选",
            severity="WATCH",
            watch_action_cn="观察次日能否守住MA20并扩散，未获集团军确认前只作候选",
            evidence_cn=(
                f"退潮后已洗{past_tense(age)}日（适配门槛{min_washout}日）；"
                f"放量{volume_ratio:.2f}倍重新站回MA20，5日相对收益{rs5:.2%}转强。"
            ),
        )


def past_tense(days: int) -> str:
    """Small Chinese evidence helper kept separate for deterministic wording."""
    return f"{days}个交易日"


def _tracks_min_cohort_active(params: EffectiveRadarParams, default: int) -> int:
    for track_name in ("SHORT_MEDIUM_THEME", "MEDIUM_TREND"):
        track = params.tracks.get(track_name)
        if track is not None:
            value = track.get("min_cohort_active")
            if isinstance(value, int | float) and not isinstance(value, bool):
                return max(1, int(round(float(value))))
    return default


def build_default_branch_registry() -> BranchRegistry:
    """Return the five built-in causal branch rules in stable evaluation order."""
    return BranchRegistry(
        (
            _DirectGapSkipIncubation(),
            _FalseStartAbort(),
            _HighSidewaysRelay(),
            _OneDayFanSpike(),
            _Wave2RevivalCandidate(),
        )
    )


def _round(value: float | None, digits: int = 6) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    return round(value, digits)


def _mean(values: Sequence[float]) -> float | None:
    if not values:
        return None
    return float(fmean(values))


def _return_at(closes: Sequence[float], idx: int, window: int) -> float | None:
    if idx < window or window <= 0:
        return None
    start = closes[idx - window]
    if start <= 0 or closes[idx] <= 0:
        return None
    return closes[idx] / start - 1.0


def _ma_at(closes: Sequence[float], idx: int, window: int) -> float | None:
    if idx + 1 < window:
        return None
    return _mean(closes[idx - window + 1 : idx + 1])


def _benchmark_return(
    bench_closes: Sequence[float],
    bench_index_by_date: Mapping[date, int],
    trade_date: date,
    window: int,
) -> float | None:
    idx = bench_index_by_date.get(trade_date)
    if idx is None or idx < window:
        return None
    start = bench_closes[idx - window]
    if start <= 0 or bench_closes[idx] <= 0:
        return None
    return bench_closes[idx] / start - 1.0


def _relative_return(
    index_closes: Sequence[float],
    index_dates: Sequence[date],
    bench_closes: Sequence[float],
    bench_index_by_date: Mapping[date, int],
    idx: int,
    window: int,
) -> float | None:
    index_ret = _return_at(index_closes, idx, window)
    if index_ret is None:
        return None
    bench_ret = _benchmark_return(bench_closes, bench_index_by_date, index_dates[idx], window)
    if bench_ret is None:
        return None
    return index_ret - bench_ret


def _amount_relative(amounts: Sequence[float], idx: int) -> float | None:
    if idx - 24 < 0:
        return None
    recent = _mean(amounts[idx - 4 : idx + 1])
    previous = _mean(amounts[idx - 24 : idx - 4])
    if recent is None or previous is None or previous <= 0:
        return None
    return recent / previous


def _volume_ratio_1_5(volumes: Sequence[float], idx: int) -> float | None:
    if idx < 5 or volumes[idx] <= 0:
        return None
    previous = _mean(volumes[idx - 5 : idx])
    if previous is None or previous <= 0:
        return None
    return volumes[idx] / previous


def _above_ma20_streak(closes: Sequence[float], idx: int) -> int | None:
    if _ma_at(closes, idx, 20) is None:
        return None
    streak = 0
    for j in range(idx, 18, -1):
        ma20 = _ma_at(closes, j, 20)
        if ma20 is None or closes[j] < ma20:
            break
        streak += 1
    return streak


def _reclaim_ma20(closes: Sequence[float], idx: int) -> bool | None:
    current_ma = _ma_at(closes, idx, 20)
    previous_ma = _ma_at(closes, idx - 1, 20) if idx >= 1 else None
    if current_ma is None or previous_ma is None:
        return None
    return closes[idx] >= current_ma and closes[idx - 1] < previous_ma


def _breakout(bars: Sequence[DailyBar], idx: int, lookback: int) -> bool | None:
    if idx < lookback:
        return None
    previous_high = max(bar.high_or_close() for bar in bars[idx - lookback : idx])
    return bars[idx].close > previous_high


def _drawdown_from_high(bars: Sequence[DailyBar], idx: int, lookback: int) -> float | None:
    if idx + 1 < lookback:
        return None
    peak = max(bar.high_or_close() for bar in bars[idx - lookback + 1 : idx + 1])
    if peak <= 0:
        return None
    return max(0.0, 1.0 - bars[idx].close / peak)


def _position_120d(bars: Sequence[DailyBar], idx: int) -> float | None:
    if idx + 1 < 120:
        return None
    window = bars[idx - 119 : idx + 1]
    high = max(bar.high_or_close() for bar in window)
    low = min(bar.low_or_close() for bar in window)
    if high <= low:
        return None
    return (bars[idx].close - low) / (high - low)


def _ma_dispersion(closes: Sequence[float], idx: int) -> float | None:
    averages = [_ma_at(closes, idx, window) for window in (5, 10, 20, 60)]
    if any(value is None for value in averages):
        return None
    values = [float(value) for value in averages if value is not None]
    mean_value = _mean(values)
    if mean_value is None or mean_value <= 0:
        return None
    return (max(values) - min(values)) / mean_value


def _max_drawdown_60(bars: Sequence[DailyBar], idx: int, lookback: int) -> float | None:
    start = max(0, idx - lookback + 1)
    window = bars[start : idx + 1]
    if len(window) < 20:
        return None
    peak = -1.0
    max_drawdown = 0.0
    for bar in window:
        high = bar.high_or_close()
        low = bar.low_or_close()
        if high > peak:
            peak = high
        if peak > 0:
            max_drawdown = max(max_drawdown, 1.0 - low / peak)
    return max_drawdown


def _weak_days_below_ma20(closes: Sequence[float], idx: int) -> int | None:
    if _ma_at(closes, idx, 20) is None:
        return None
    count = 0
    for j in range(idx, 18, -1):
        ma20 = _ma_at(closes, j, 20)
        if ma20 is None or closes[j] >= ma20:
            break
        count += 1
    return count


def _spike_metrics(
    bars: Sequence[DailyBar], idx: int, min_spike_return: float, lookback: int
) -> tuple[int | None, float | None, float | None]:
    closes = [bar.close for bar in bars]
    for j in range(idx - 1, max(0, idx - lookback) - 1, -1):
        spike_return = _return_at(closes, j, 1)
        if spike_return is not None and spike_return >= min_spike_return:
            post_return = bars[idx].close / closes[j] - 1.0
            spike_volume = bars[j].volume
            volume_ratio = bars[idx].volume / spike_volume if spike_volume > 0 else None
            return idx - j, volume_ratio, post_return
    return None, None, None


def _normalise_prior_stages(
    prior_stages: Sequence[Sequence[str] | str] | None,
) -> StageHistory:
    if prior_stages is None:
        return ()
    stage_set = set(STAGE_LABELS)
    history: list[tuple[str, ...]] = []
    for item in prior_stages:
        labels: tuple[str, ...]
        if isinstance(item, str):
            labels = (item,) if item in stage_set else ()
        else:
            labels = tuple(label for label in item if label in stage_set)
        history.append(labels)
    return tuple(history)


def _launch_origin_price(
    bars: Sequence[DailyBar], idx: int, history: StageHistory, max_days: int
) -> float | None:
    if not history:
        return None
    recent = history[-max_days:]
    first_launch_offset: int | None = None
    for offset, stages in enumerate(recent):
        if "启动" in stages:
            first_launch_offset = offset
            break
    if first_launch_offset is None:
        return None
    history_start_idx = idx - len(history)
    launch_idx = history_start_idx + (len(history) - len(recent)) + first_launch_offset
    if 0 <= launch_idx < len(bars):
        return bars[launch_idx].low_or_close()
    return None


def _normalise_cohort(
    cohort_metrics: Mapping[str, object],
) -> dict[str, MetricNumber]:
    numeric_keys = (
        "valid_members",
        "active_breakout_count",
        "incubation_count",
        "above_ma20_share",
        "diffusion_5d",
        "limit_up_like_count",
        "one_word_lock_count",
    )
    out: dict[str, MetricNumber] = {}
    for key in numeric_keys:
        value = _metric_float(cohort_metrics, key)
        if value is not None:
            out[key] = value
    confirmed = _metric_bool(cohort_metrics, "cohort_confirmed")
    if confirmed is not None:
        out["cohort_confirmed"] = confirmed
    return out


def _stage_evaluation(
    bars: Sequence[DailyBar],
    benchmark_bars: Sequence[DailyBar],
    cohort: Mapping[str, MetricNumber],
    history: StageHistory,
    effective_params: EffectiveRadarParams,
) -> tuple[dict[str, Tri], dict[str, MetricNumber]]:
    idx = len(bars) - 1
    if idx < 0:
        return {label: Tri.UNKNOWN for label in STAGE_LABELS}, {}
    closes = [bar.close for bar in bars]
    dates = [bar.trade_date for bar in bars]
    amounts = [bar.amount for bar in bars]
    volumes = [bar.volume for bar in bars]
    benchmark_closes = [bar.close for bar in benchmark_bars]
    bench_index_by_date: dict[date, int] = {}
    for j, bench_bar in enumerate(benchmark_bars):
        bench_index_by_date[bench_bar.trade_date] = j

    ret1d = _return_at(closes, idx, 1)
    ret5 = _return_at(closes, idx, 5)
    ret20 = _return_at(closes, idx, 20)
    ret60 = _return_at(closes, idx, 60)
    ma20 = _ma_at(closes, idx, 20)
    ma60 = _ma_at(closes, idx, 60)
    ma20_above_ma60 = ma20 >= ma60 if ma20 is not None and ma60 is not None else None
    rs5 = _relative_return(closes, dates, benchmark_closes, bench_index_by_date, idx, 5)
    rs10 = _relative_return(closes, dates, benchmark_closes, bench_index_by_date, idx, 10)
    rs20 = _relative_return(closes, dates, benchmark_closes, bench_index_by_date, idx, 20)
    rs60 = _relative_return(closes, dates, benchmark_closes, bench_index_by_date, idx, 60)
    rs5_previous = (
        _relative_return(closes, dates, benchmark_closes, bench_index_by_date, idx - 5, 5)
        if idx >= 5
        else None
    )
    rs_change_5d = rs5 - rs5_previous if rs5 is not None and rs5_previous is not None else None
    amount_rel = _amount_relative(amounts, idx)
    volume_ratio = _volume_ratio_1_5(volumes, idx)
    breakout_lookback = int(effective_params.lifecycle_params.get("start_breakout_lookback", 20))
    breakout_20d = _breakout(bars, idx, breakout_lookback)
    drawdown_20d = _drawdown_from_high(bars, idx, 20)
    drawdown_60d = _drawdown_from_high(bars, idx, 60)
    pos_120d = _position_120d(bars, idx)
    dispersion = _ma_dispersion(closes, idx)
    streak = _above_ma20_streak(closes, idx)
    reclaim = _reclaim_ma20(closes, idx)
    open_price = bars[idx].open
    gap_open: float | None = None
    if open_price is not None and idx >= 1 and bars[idx - 1].close > 0:
        gap_open = open_price / bars[idx - 1].close - 1.0

    outperform_days_5d: int | None = None
    if idx >= 5:
        comparisons: list[bool] = []
        for offset in range(5):
            j = idx - offset
            index_day_ret = _return_at(closes, j, 1)
            bench_day_ret = _benchmark_return(benchmark_closes, bench_index_by_date, dates[j], 1)
            if index_day_ret is None or bench_day_ret is None:
                comparisons = []
                break
            comparisons.append(index_day_ret > bench_day_ret)
        if len(comparisons) == 5:
            outperform_days_5d = sum(comparisons)

    spike_threshold = float(effective_params.branch_params.get("one_day_spike_min_ret1d", 0.07))
    spike_lookback = int(effective_params.branch_params.get("one_day_spike_lookback_days", 3))
    days_since_spike, spike_volume_ratio, post_spike_return = _spike_metrics(
        bars, idx, spike_threshold, spike_lookback
    )

    prior_lookback = int(effective_params.lifecycle_params.get("prior_adjustment_lookback", 60))
    max_drawdown_60 = _max_drawdown_60(bars, idx, prior_lookback)
    prior_drawdown_observed = (
        max_drawdown_60 >= float(effective_params.lifecycle_params.get("ebb_min_drawdown", 0.08))
        if max_drawdown_60 is not None
        else None
    )
    weak_days = _weak_days_below_ma20(closes, idx)
    launch_max_days = int(effective_params.branch_params.get("false_start_max_days", 4))
    launch_origin = _launch_origin_price(bars, idx, history, launch_max_days)

    metrics: dict[str, MetricNumber] = {
        "close": closes[idx],
        "ma20": ma20,
        "ma60": ma60,
        "ma20_above_ma60": ma20_above_ma60,
        "ret1d": ret1d,
        "ret5": ret5,
        "ret10": _return_at(closes, idx, 10),
        "ret20": ret20,
        "ret60": ret60,
        "rs5": rs5,
        "rs10": rs10,
        "rs20": rs20,
        "rs60": rs60,
        "rs_change_5d": rs_change_5d,
        "amount_rel_5_20": amount_rel,
        "volume_ratio_1_5": volume_ratio,
        "breakout_20d": breakout_20d,
        "drawdown_from_20d_high": drawdown_20d,
        "drawdown_from_60d_high": drawdown_60d,
        "pos_120d": pos_120d,
        "ma_dispersion": dispersion,
        "above_ma20_streak": streak,
        "reclaim_ma20": reclaim,
        "gap_open": gap_open,
        "outperform_days_5d": outperform_days_5d,
        "days_since_spike": days_since_spike,
        "spike_volume_ratio": spike_volume_ratio,
        "post_spike_return": post_spike_return,
        "prior_drawdown_observed": prior_drawdown_observed,
        "weak_days_below_ma20": weak_days,
        "launch_origin_price": launch_origin,
        "days_since_climax": _stage_age(history, ("高潮",)),
        "days_since_ebb": _stage_age(history, ("退潮",)),
        "days_since_launch": _stage_age(history, ("启动",)),
    }

    lp = effective_params.lifecycle_params
    short_track = effective_params.tracks.get("SHORT_MEDIUM_THEME", {})
    medium_track = effective_params.tracks.get("MEDIUM_TREND", {})
    long_track = effective_params.tracks.get("LONG_CYCLE_INCUBATION", {})
    min_active = max(
        1,
        int(short_track.get("min_cohort_active", 3) or medium_track.get("min_cohort_active", 3)),
    )
    min_incubation = max(1, int(long_track.get("min_cohort_incubation", 3)))

    def param(name: str, default: float) -> float:
        value = lp.get(name, default)
        return float(value)

    # 酝酿: low position + tight averages + quiet accumulation + incubating cohort.
    incubating = tri_and(
        tri_cmp(
            _metric_float(metrics, "pos_120d"),
            "<=",
            param("incubation_max_pos_120d", 0.40),
        ),
        tri_cmp(
            _metric_float(metrics, "ret20"),
            "<=",
            param("incubation_max_ret20d", 0.16),
        ),
        tri_cmp(
            _metric_float(metrics, "ma_dispersion"),
            "<=",
            param("incubation_max_ma_dispersion", 0.045),
        ),
        tri_cmp(
            _metric_float(metrics, "amount_rel_5_20"),
            ">=",
            param("incubation_min_amount_rel", 1.0),
        ),
        tri_not(_tri_bool(breakout_20d)),
        tri_cmp(
            _metric_float(cohort, "incubation_count"),
            ">=",
            float(min_incubation),
        ),
    )

    # 启动: breakout + RS turn + volume expansion, capped below late-stage highs.
    launch = tri_and(
        _tri_bool(breakout_20d),
        tri_cmp(
            _metric_float(metrics, "rs5"),
            ">=",
            param("start_min_rs5", 0.03),
        ),
        tri_cmp(
            _metric_float(metrics, "amount_rel_5_20"),
            ">=",
            param("start_min_amount_rel", 1.35),
        ),
        tri_cmp(
            _metric_float(metrics, "pos_120d"),
            "<=",
            param("start_max_pos_120d", 0.82),
        ),
    )

    # 扩散与主升: RS trend + cohort breadth/diffusion.
    main_rise = tri_and(
        tri_cmp(
            _metric_float(metrics, "rs20"),
            ">=",
            param("main_rise_min_rs20", 0.05),
        ),
        tri_cmp(
            _metric_float(metrics, "close"),
            ">=",
            _metric_float(metrics, "ma20"),
        ),
        tri_cmp(
            _metric_float(cohort, "active_breakout_count"),
            ">=",
            float(min_active),
        ),
        tri_cmp(
            _metric_float(cohort, "above_ma20_share"),
            ">=",
            param("main_rise_min_above_ma20_share", 0.5),
        ),
        tri_cmp(
            _metric_float(cohort, "diffusion_5d"),
            ">=",
            param("main_rise_min_diffusion_5d", 0.0),
        ),
        _tri_bool(_metric_bool(cohort, "cohort_confirmed")),
    )

    # 高潮: acceleration + high position + extreme amount + limit-up-like breadth.
    acceleration: float | None = None
    if ret5 is not None and ret20 is not None:
        acceleration = ret5 - ret20 / 4.0
    climax = tri_and(
        tri_cmp(
            ret5,
            ">=",
            param("climax_min_ret5", 0.09),
        ),
        tri_cmp(
            acceleration,
            ">=",
            param("climax_min_acceleration", 0.015),
        ),
        tri_cmp(
            _metric_float(metrics, "pos_120d"),
            ">=",
            param("climax_min_pos_120d", 0.75),
        ),
        tri_cmp(
            _metric_float(metrics, "amount_rel_5_20"),
            ">=",
            param("climax_min_amount_rel", 1.5),
        ),
        tri_cmp(
            _metric_float(cohort, "limit_up_like_count"),
            ">=",
            param("climax_min_limit_up_like", 2),
        ),
    )

    # 分歧: high position + pullback OR breadth fade OR volume-price conflict.
    volume_conflict = tri_and(
        tri_cmp(_metric_float(metrics, "ret5"), ">", 0.0),
        tri_cmp(
            _metric_float(metrics, "amount_rel_5_20"),
            "<",
            param("divergence_amount_contract", 0.85) * effective_params.volume_expansion_scale,
        ),
    )
    divergence = tri_and(
        tri_cmp(
            _metric_float(metrics, "pos_120d"),
            ">=",
            param("divergence_min_high_pos", 0.60),
        ),
        tri_or(
            tri_cmp(
                _metric_float(metrics, "drawdown_from_20d_high"),
                ">=",
                param("divergence_min_drawdown", 0.04),
            ),
            tri_cmp(
                _metric_float(cohort, "diffusion_5d"),
                "<",
                param("divergence_max_diffusion", 0.0),
            ),
            volume_conflict,
        ),
    )

    # 修复二波: prior drawdown + reclaim MA20 + expanding volume + RS turn.
    prior_history_drawdown = _history_has_recent(history, ("高潮", "分歧", "退潮"), prior_lookback)
    prior_adjustment: Tri
    if prior_history_drawdown:
        prior_adjustment = Tri.TRUE
    elif prior_drawdown_observed is not None:
        prior_adjustment = _tri_bool(prior_drawdown_observed)
    else:
        prior_adjustment = Tri.UNKNOWN
    repair = tri_and(
        prior_adjustment,
        tri_cmp(
            _metric_float(metrics, "close"),
            ">=",
            _metric_float(metrics, "ma20"),
        ),
        tri_cmp(
            _metric_float(metrics, "volume_ratio_1_5"),
            ">=",
            param("repair_min_volume_ratio", 1.2),
        ),
        tri_cmp(
            _metric_float(metrics, "rs5"),
            ">=",
            param("repair_min_rs5", 0.02),
        ),
        tri_cmp(
            _metric_float(metrics, "weak_days_below_ma20"),
            "<=",
            1.0,
        ),
    )

    # 退潮: confirmed weak run + meaningful drawdown + RS20 weak.
    ebb_confirm_days = param("ebb_confirm_days", 3.0)
    ebb = tri_and(
        tri_cmp(
            _metric_float(metrics, "weak_days_below_ma20"),
            ">=",
            ebb_confirm_days,
        ),
        tri_cmp(
            _metric_float(metrics, "drawdown_from_60d_high"),
            ">=",
            param("ebb_min_drawdown", 0.08),
        ),
        tri_cmp(
            _metric_float(metrics, "rs20"),
            "<",
            param("ebb_max_rs20", 0.0),
        ),
    )

    stages: dict[str, Tri] = {
        "酝酿": incubating,
        "启动": launch,
        "扩散与主升": main_rise,
        "高潮": climax,
        "分歧": divergence,
        "修复二波": repair,
        "退潮": ebb,
    }
    return stages, metrics


def _tri_bool(value: bool | None) -> Tri:
    if value is True:
        return Tri.TRUE
    if value is False:
        return Tri.FALSE
    return Tri.UNKNOWN


def _primary_stage(stage_states: Mapping[str, Tri]) -> str:
    candidates = [label for label in STAGE_LABELS if stage_states.get(label) is Tri.TRUE]
    if candidates:
        return candidates[-1]
    if any(stage_states.get(label) is Tri.UNKNOWN for label in STAGE_LABELS):
        return "UNKNOWN"
    return "UNKNOWN"


def evaluate_mainline_lifecycle(
    index_bars: Sequence[DailyBar],
    benchmark_bars: Sequence[DailyBar],
    cohort_metrics: Mapping[str, object],
    effective_params: EffectiveRadarParams,
    *,
    prior_stages: Sequence[Sequence[str] | str] | None = None,
    branch_registry: BranchRegistry | None = None,
    config: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Evaluate the seven-stage Kleene lifecycle and all registered branch rules."""
    cfg = resolve_config(config) if config is not None else resolve_config(None)
    ordered_index = truncate_bars(index_bars)
    trade_date: date | None = ordered_index[-1].trade_date if ordered_index else None
    ordered_benchmark = truncate_bars(benchmark_bars, trade_date)
    history = _normalise_prior_stages(prior_stages)
    cohort = _normalise_cohort(cohort_metrics)
    stages, metrics = _stage_evaluation(
        ordered_index,
        ordered_benchmark,
        cohort,
        history,
        effective_params,
    )
    if not ordered_index:
        stages = {label: Tri.UNKNOWN for label in STAGE_LABELS}

    primary = _primary_stage(stages)
    if primary in STAGE_LABELS:
        watch, counter = stage_conditions_from_config(cfg, primary)
    else:
        watch = ("关键指数、基准或集团军数据不足，保持观察并补齐数据后再判断。",)
        counter = ("数据补齐后若相对收益、扩散度与量价结构发生变化，再重新判定阶段。",)

    registry = branch_registry if branch_registry is not None else build_default_branch_registry()
    context = BranchContext(
        index_metrics=metrics,
        cohort_metrics=cohort,
        stage_history=history,
        effective_params=effective_params,
        catalyst_hook=None,
    )
    signals = registry.evaluate_all(context)

    stage_states: dict[str, Tri] = {label: stages.get(label, Tri.UNKNOWN) for label in STAGE_LABELS}
    candidates = [label for label in STAGE_LABELS if stage_states[label] is Tri.TRUE]
    unknowns = [label for label in STAGE_LABELS if stage_states[label] is Tri.UNKNOWN]
    return {
        "trade_date": trade_date.isoformat() if trade_date is not None else None,
        "stage_states": stage_states,
        "stage_candidates": candidates,
        "stage_unknowns": unknowns,
        "primary_stage": primary,
        "watch_conditions_cn": list(watch),
        "counter_evidence_cn": list(counter),
        "active_branches": [signal.as_dict() for signal in signals],
        "active_branch_ids": [signal.branch_id for signal in signals],
        "catalyst_hook_status": CATALYST_HOOK_STATUS,
        "catalyst_hook_present": False,
        "metrics": {
            key: _round(value) if isinstance(value, float) else value
            for key, value in metrics.items()
        },
    }
