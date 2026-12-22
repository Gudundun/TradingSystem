"""Causal cohort resonance metrics and volume-price role proxies.

No Level-2 order-book, dragon-tiger-list or intraday turnover evidence is
available here. Every role is therefore a PROPOSED volume/price proxy and is
marked ``VOLUME_PRICE_PROXY_NO_L2`` rather than presented as a confirmed
institutional identity.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from trading_system.mainline_radar.config import resolve_config
from trading_system.mainline_radar.lifecycle_branches import (
    _above_ma20_streak,
    _amount_relative,
    _drawdown_from_high,
    _ma_at,
    _ma_dispersion,
    _mean,
    _position_120d,
    _return_at,
)
from trading_system.mainline_radar.regime_adapter import EffectiveRadarParams
from trading_system.mainline_radar.tdx_blocks import DailyBar, truncate_bars

PROXY_NOTE = "VOLUME_PRICE_PROXY_NO_L2"
ROLE_STATUS = "PROPOSED"
ROLE_LABELS_CN = {
    "LEADER_PIONEER": "龙一先锋",
    "TREND_MID_ARMY": "趋势中军",
    "ELASTIC_FOLLOWER": "龙二弹性跟风",
    "LAGGARD_DRAGON3_WARN": "后排龙三警示",
}
ROLE_ORDER = (
    "LEADER_PIONEER",
    "TREND_MID_ARMY",
    "ELASTIC_FOLLOWER",
    "LAGGARD_DRAGON3_WARN",
)


@dataclass(frozen=True)
class _MemberProfile:
    code: str
    name: str
    bars: tuple[DailyBar, ...]
    ret1d: float | None
    ret5: float | None
    ret10: float | None
    ret20: float | None
    avg_amount_5: float | None
    avg_amount_20: float | None
    ma10: float | None
    ma20: float | None
    above_ma20: bool | None
    above_ma20_streak: int | None
    steady_share_5: float | None
    drawdown_20d: float | None
    pos_120d: float | None
    ma_dispersion: float | None
    amount_rel_5_20: float | None
    active_breakout: bool
    incubation: bool
    limit_up_like: bool
    one_word_lock: bool
    first_move_days_ago: int | None

    def trend_ok(self, tolerance: float) -> bool:
        if self.ma10 is None or self.ma20 is None or self.above_ma20 is not True:
            return False
        close = self.bars[-1].close
        return close >= self.ma10 * (1.0 - tolerance) and self.ma10 >= self.ma20 * (1.0 - tolerance)


def _role_float(
    params: Mapping[str, float | int | str | bool],
    key: str,
    default: float,
) -> float:
    value = params.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return default
    return float(value)


def _role_int(params: Mapping[str, float | int | str | bool], key: str, default: int) -> int:
    return max(1, int(round(_role_float(params, key, float(default)))))


def _role_str(params: Mapping[str, float | int | str | bool], key: str, default: str) -> str:
    value = params.get(key)
    return value if isinstance(value, str) and value else default


def _is_one_word_lock(
    bar: DailyBar,
    previous_close: float | None,
    *,
    gain_threshold: float,
    max_range: float,
) -> bool:
    if previous_close is None or previous_close <= 0:
        return False
    if bar.open is None or bar.high is None or bar.low is None:
        return False
    gain = bar.close / previous_close - 1.0
    if gain < gain_threshold:
        return False
    range_ratio = (bar.high - bar.low) / previous_close
    body_gap = (
        max(
            abs(bar.high - bar.open),
            abs(bar.open - bar.close),
            abs(bar.close - bar.low),
        )
        / previous_close
    )
    return range_ratio <= max_range and body_gap <= max_range


def _is_breakout_day(
    bars: Sequence[DailyBar],
    idx: int,
    *,
    gain_threshold: float,
    volume_ratio_threshold: float,
) -> bool:
    closes = [bar.close for bar in bars]
    ret1d = _return_at(closes, idx, 1)
    if ret1d is not None and ret1d >= gain_threshold:
        return True
    if idx < 20:
        return False
    ma20 = _ma_at(closes, idx, 20)
    if ma20 is None:
        return False
    previous_high = max(bar.high_or_close() for bar in bars[idx - 20 : idx])
    prior_volumes = [bar.volume for bar in bars[idx - 20 : idx]]
    mean_volume = _mean(prior_volumes)
    if mean_volume is None or mean_volume <= 0:
        return False
    return (
        bars[idx].close > previous_high
        and bars[idx].close > ma20
        and bars[idx].volume >= mean_volume * volume_ratio_threshold
    )


def _member_profile(
    code: str,
    name: str,
    bars: tuple[DailyBar, ...],
    *,
    role_params: Mapping[str, float | int | str | bool],
    effective_params: EffectiveRadarParams,
) -> _MemberProfile | None:
    if not bars:
        return None
    closes = [bar.close for bar in bars]
    amounts = [bar.amount for bar in bars]
    idx = len(bars) - 1
    ret1d = _return_at(closes, idx, 1)
    ret5 = _return_at(closes, idx, 5)
    ret10 = _return_at(closes, idx, 10)
    ret20 = _return_at(closes, idx, 20)
    ma10 = _ma_at(closes, idx, 10)
    ma20 = _ma_at(closes, idx, 20)
    above_ma20 = closes[idx] >= ma20 if ma20 is not None else None
    avg_amount_days = _role_int(role_params, "mid_army_avg_amount_days", 5)
    avg_amount_5 = _mean(amounts[-avg_amount_days:])
    avg_amount_20 = _mean(amounts[-20:])
    steady_share: float | None = None
    if idx >= 4 and idx >= 23:
        checks: list[bool] = []
        for j in range(idx - 4, idx + 1):
            ma_j = _ma_at(closes, j, 20)
            if ma_j is None:
                checks = []
                break
            checks.append(closes[j] >= ma_j)
        if len(checks) == 5:
            steady_share = sum(checks) / 5.0
    gain_threshold = _role_float(role_params, "active_breakout_gain_threshold", 0.07)
    volume_threshold = _role_float(role_params, "breakout_volume_ratio", 1.5)
    volume_threshold *= effective_params.volume_expansion_scale
    active_breakout = any(
        _is_breakout_day(
            bars,
            j,
            gain_threshold=gain_threshold,
            volume_ratio_threshold=volume_threshold,
        )
        for j in range(max(0, idx - 4), idx + 1)
    )
    first_move_days_ago: int | None = None
    lookback = _role_int(role_params, "leader_lookback_days", 20)
    for j in range(max(0, idx - lookback + 1), idx + 1):
        if _is_breakout_day(
            bars,
            j,
            gain_threshold=gain_threshold,
            volume_ratio_threshold=volume_threshold,
        ):
            first_move_days_ago = idx - j
            break

    one_word_threshold = _role_float(role_params, "one_word_lock_threshold", 0.095)
    one_word_range = _role_float(role_params, "one_word_lock_max_range", 0.005)
    previous_close = closes[idx - 1] if idx >= 1 else None
    one_word_lock = _is_one_word_lock(
        bars[idx],
        previous_close,
        gain_threshold=one_word_threshold,
        max_range=one_word_range,
    )
    limit_up_threshold = _role_float(role_params, "limit_up_like_threshold", 0.095)
    limit_up_like = ret1d is not None and ret1d >= limit_up_threshold

    long_track = effective_params.tracks.get("LONG_CYCLE_INCUBATION", {})
    max_pos = long_track.get("max_pos_120d", 0.40)
    max_dispersion = long_track.get("max_ma_dispersion", 0.045)
    max_pos_float = (
        float(max_pos)
        if isinstance(max_pos, int | float) and not isinstance(max_pos, bool)
        else 0.40
    )
    max_disp_float = (
        float(max_dispersion)
        if isinstance(max_dispersion, int | float) and not isinstance(max_dispersion, bool)
        else 0.045
    )
    pos_120d = _position_120d(bars, idx)
    dispersion = _ma_dispersion(closes, idx)
    amount_rel = _amount_relative(amounts, idx)
    incubation_min_amount = _role_float(role_params, "incubation_min_amount_rel", 0.8)
    incubation_max_amount = _role_float(role_params, "incubation_max_amount_rel", 1.5)
    max_abs_ret5 = _role_float(role_params, "incubation_max_abs_ret5", 0.06)
    incubation = (
        pos_120d is not None
        and pos_120d <= max_pos_float
        and dispersion is not None
        and dispersion <= max_disp_float
        and amount_rel is not None
        and incubation_min_amount <= amount_rel <= incubation_max_amount
        and ret5 is not None
        and abs(ret5) <= max_abs_ret5
        and above_ma20 is True
    )

    return _MemberProfile(
        code=code,
        name=name,
        bars=bars,
        ret1d=ret1d,
        ret5=ret5,
        ret10=ret10,
        ret20=ret20,
        avg_amount_5=avg_amount_5,
        avg_amount_20=avg_amount_20,
        ma10=ma10,
        ma20=ma20,
        above_ma20=above_ma20,
        above_ma20_streak=_above_ma20_streak(closes, idx),
        steady_share_5=steady_share,
        drawdown_20d=_drawdown_from_high(bars, idx, 20),
        pos_120d=pos_120d,
        ma_dispersion=dispersion,
        amount_rel_5_20=amount_rel,
        active_breakout=active_breakout,
        incubation=incubation,
        limit_up_like=limit_up_like,
        one_word_lock=one_word_lock,
        first_move_days_ago=first_move_days_ago,
    )


def _share_above_ma20(
    member_bars_map: Mapping[str, Sequence[DailyBar]], cutoff: date
) -> float | None:
    eligible = 0
    above = 0
    for bars in member_bars_map.values():
        truncated = truncate_bars(bars, cutoff)
        if not truncated:
            continue
        closes = [bar.close for bar in truncated]
        ma20 = _ma_at(closes, len(closes) - 1, 20)
        if ma20 is None:
            continue
        eligible += 1
        if closes[-1] >= ma20:
            above += 1
    if eligible == 0:
        return None
    return above / eligible


def _benchmark_returns(
    benchmark_bars: Sequence[DailyBar], as_of_date: date
) -> tuple[float | None, float | None]:
    truncated = truncate_bars(benchmark_bars, as_of_date)
    if not truncated:
        return None, None
    closes = [bar.close for bar in truncated]
    idx = len(closes) - 1
    return _return_at(closes, idx, 1), _return_at(closes, idx, 5)


def _metric_value(value: float | int | None) -> float | int | None:
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return round(value, 6)
    return value


def _role_record(
    profile: _MemberProfile,
    role: str,
    *,
    warning_labels: tuple[str, ...] = (),
    warning_cn: str | None = None,
    role_params: Mapping[str, float | int | str | bool],
) -> dict[str, object]:
    return {
        "code": profile.code,
        "name": profile.name,
        "role": role,
        "role_cn": ROLE_LABELS_CN[role],
        "role_status": ROLE_STATUS,
        "proxy_note": _role_str(role_params, "proxy_note", PROXY_NOTE),
        "warning_labels": list(warning_labels),
        "warning_cn": warning_cn,
        "metrics": {
            "ret1d": _metric_value(profile.ret1d),
            "ret5": _metric_value(profile.ret5),
            "ret10": _metric_value(profile.ret10),
            "ret20": _metric_value(profile.ret20),
            "avg_amount_5": _metric_value(profile.avg_amount_5),
            "ma10": _metric_value(profile.ma10),
            "ma20": _metric_value(profile.ma20),
            "above_ma20": profile.above_ma20,
            "steady_share_5": _metric_value(profile.steady_share_5),
            "drawdown_20d": _metric_value(profile.drawdown_20d),
            "first_move_days_ago": profile.first_move_days_ago,
            "active_breakout": profile.active_breakout,
            "incubation": profile.incubation,
            "limit_up_like": profile.limit_up_like,
            "one_word_lock": profile.one_word_lock,
        },
    }


def evaluate_cohort_and_roles(
    member_bars_map: Mapping[str, Sequence[DailyBar]],
    benchmark_bars: Sequence[DailyBar],
    as_of_date: date,
    effective_params: EffectiveRadarParams,
    *,
    member_names: Mapping[str, str] | None = None,
    config: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Evaluate strict-PIT cohort breadth and causal role proxies on ``as_of_date``."""
    if config is not None:
        resolve_config(config)
    role_params = effective_params.role_classification
    names = member_names or {}
    truncated_map: dict[str, tuple[DailyBar, ...]] = {}
    profiles: dict[str, _MemberProfile] = {}
    for code in sorted(member_bars_map):
        truncated = truncate_bars(member_bars_map[code], as_of_date)
        if not truncated:
            continue
        truncated_map[code] = truncated
        profile = _member_profile(
            code,
            names.get(code, code),
            truncated,
            role_params=role_params,
            effective_params=effective_params,
        )
        if profile is not None:
            profiles[code] = profile

    above_ma20_share = _share_above_ma20(truncated_map, as_of_date)
    all_dates = sorted(
        {
            bar.trade_date
            for bars in truncated_map.values()
            for bar in bars
            if bar.trade_date <= as_of_date
        }
    )
    benchmark_calendar = [bar.trade_date for bar in truncate_bars(benchmark_bars, as_of_date)]
    calendar = benchmark_calendar if len(benchmark_calendar) >= 6 else all_dates
    cutoff_5d = calendar[-6] if len(calendar) >= 6 else None
    share_5d_ago = _share_above_ma20(truncated_map, cutoff_5d) if cutoff_5d is not None else None
    diffusion_5d = (
        above_ma20_share - share_5d_ago
        if above_ma20_share is not None and share_5d_ago is not None
        else None
    )

    active_count = sum(profile.active_breakout for profile in profiles.values())
    incubation_count = sum(profile.incubation for profile in profiles.values())
    limit_up_count = sum(profile.limit_up_like for profile in profiles.values())
    one_word_count = sum(profile.one_word_lock for profile in profiles.values())
    short_track = effective_params.tracks.get("SHORT_MEDIUM_THEME", {})
    medium_track = effective_params.tracks.get("MEDIUM_TREND", {})
    long_track = effective_params.tracks.get("LONG_CYCLE_INCUBATION", {})
    raw_min_active = short_track.get("min_cohort_active", medium_track.get("min_cohort_active", 3))
    min_active = max(
        1,
        int(round(float(raw_min_active)))
        if isinstance(raw_min_active, int | float) and not isinstance(raw_min_active, bool)
        else 3,
    )
    raw_min_inc = long_track.get("min_cohort_incubation", 3)
    min_incubation = max(
        1,
        int(round(float(raw_min_inc)))
        if isinstance(raw_min_inc, int | float) and not isinstance(raw_min_inc, bool)
        else 3,
    )
    min_share = _role_float(role_params, "cohort_min_above_ma20_share", 0.35)
    share_ok = above_ma20_share is not None and above_ma20_share >= min_share
    active_confirmed = active_count >= min_active and share_ok
    incubation_confirmed = incubation_count >= min_incubation and share_ok
    cohort_confirmed = active_confirmed or incubation_confirmed
    confirmation_basis: list[str] = []
    if active_confirmed:
        confirmation_basis.append("ACTIVE_BREAKOUT_COHORT")
    if incubation_confirmed:
        confirmation_basis.append("INCUBATION_COHORT")

    bench_ret1d, bench_ret5 = _benchmark_returns(benchmark_bars, as_of_date)
    leader_role = "LEADER_PIONEER"
    mid_role = "TREND_MID_ARMY"
    follower_role = "ELASTIC_FOLLOWER"
    laggard_role = "LAGGARD_DRAGON3_WARN"
    leader_lookback = _role_int(role_params, "leader_lookback_days", 20)
    leader_min_ret5 = _role_float(role_params, "leader_min_ret5", 0.03)
    leader_min_ret1d = _role_float(role_params, "leader_min_ret1d", 0.0)
    follower_min_ret5 = _role_float(role_params, "follower_min_ret5", 0.01)
    mid_min_amount = _role_float(role_params, "mid_army_min_avg_amount", 300_000_000.0)
    mid_tolerance = _role_float(role_params, "mid_army_ma_tolerance", 0.01)
    mid_steady_share = _role_float(role_params, "mid_army_steady_share", 0.8)
    mid_max_count = _role_int(role_params, "mid_army_max_count", 2)
    lag_days = _role_int(role_params, "laggard_lag_days", 2)
    lag_underperformance = _role_float(role_params, "laggard_min_underperformance", 0.03)
    lag_drop_floor = _role_float(role_params, "laggard_drop_floor", -0.02)
    laggard_warning = _role_str(
        role_params,
        "laggard_warning_cn",
        "主升涨得慢、主跌跌得快，谨慎回避",
    )

    leader_candidates = [
        profile
        for profile in profiles.values()
        if profile.ret5 is not None
        and profile.ret5 >= leader_min_ret5
        and profile.ret1d is not None
        and profile.ret1d >= leader_min_ret1d
        and profile.first_move_days_ago is not None
        and profile.first_move_days_ago <= leader_lookback
    ]

    def leader_score(profile: _MemberProfile) -> float:
        ret5 = profile.ret5 or 0.0
        ret10 = profile.ret10 or 0.0
        amount_rel = profile.amount_rel_5_20 or 0.0
        age_bonus = float(leader_lookback - (profile.first_move_days_ago or 0))
        lock_penalty = 0.03 if profile.one_word_lock else 0.0
        return ret5 + 0.5 * ret10 + 0.002 * age_bonus + 0.01 * min(amount_rel, 2.0) - lock_penalty

    assigned: dict[str, str] = {}
    warnings_by_code: dict[str, list[str]] = {}
    leader: _MemberProfile | None
    if leader_candidates:
        leader = min(
            leader_candidates,
            key=lambda profile: (-leader_score(profile), profile.code),
        )
    else:
        fallback_candidates = [
            profile
            for profile in profiles.values()
            if profile.ret5 is not None and profile.ret5 >= leader_min_ret5
        ]
        leader = (
            min(
                fallback_candidates,
                key=lambda profile: (-(profile.ret5 or 0.0), profile.code),
            )
            if fallback_candidates
            else None
        )
        if leader is not None:
            warnings_by_code.setdefault(leader.code, []).append("NO_CLEAR_FIRST_MOVE_IN_WINDOW")
    leader_profile: _MemberProfile | None = None
    if leader is not None:
        assigned[leader.code] = leader_role
        leader_profile = leader
        if leader.one_word_lock:
            warnings_by_code.setdefault(leader.code, []).append("ONE_WORD_LOCK_WARNING")

    mid_candidates = [
        profile
        for profile in profiles.values()
        if profile.code not in assigned
        and profile.avg_amount_5 is not None
        and profile.avg_amount_5 >= mid_min_amount
        and profile.trend_ok(mid_tolerance)
        and profile.steady_share_5 is not None
        and profile.steady_share_5 >= mid_steady_share
        and (bench_ret1d is None or profile.ret1d is None or profile.ret1d >= bench_ret1d - 0.02)
        and (bench_ret5 is None or profile.ret5 is None or profile.ret5 >= bench_ret5 - 0.02)
    ]
    mid_candidates.sort(
        key=lambda profile: (
            -(profile.avg_amount_5 or 0.0),
            -(profile.ret5 or 0.0),
            profile.code,
        )
    )
    mid_codes = [profile.code for profile in mid_candidates[:mid_max_count]]
    for code in mid_codes:
        assigned[code] = mid_role

    follower_candidates = [
        profile
        for profile in profiles.values()
        if profile.code not in assigned
        and profile.ret5 is not None
        and profile.ret5 >= follower_min_ret5
        and profile.first_move_days_ago is not None
        and profile.first_move_days_ago <= leader_lookback
    ]
    follower: _MemberProfile | None = None
    if follower_candidates:
        follower = min(
            follower_candidates,
            key=lambda profile: (
                -(profile.ret5 or 0.0),
                -(profile.ret10 or 0.0),
                profile.code,
            ),
        )
        assigned[follower.code] = follower_role
        if follower.one_word_lock:
            warnings_by_code.setdefault(follower.code, []).append("ONE_WORD_LOCK_WARNING")

    laggard_reasons: dict[str, list[str]] = {}
    for code, profile in profiles.items():
        if code in assigned:
            continue
        assigned[code] = laggard_role
        reasons: list[str] = []
        if leader_profile is not None:
            leader_age = leader_profile.first_move_days_ago
            lag_age = profile.first_move_days_ago
            if leader_age is not None and lag_age is not None and leader_age - lag_age >= lag_days:
                reasons.append("起势滞后")
            if (
                leader_profile.ret5 is not None
                and profile.ret5 is not None
                and leader_profile.ret5 - profile.ret5 >= lag_underperformance
            ):
                reasons.append("5日涨幅明显落后")
        if (
            profile.ret1d is not None
            and profile.ret1d <= lag_drop_floor
            and profile.above_ma20 is False
        ):
            reasons.append("弱势先跌")
        laggard_reasons[code] = reasons
        warnings_by_code.setdefault(code, []).append("LAGGARD_DRAGON3_WARN")

    roles: list[dict[str, object]] = []
    role_by_code: dict[str, str] = {}
    role_layers: dict[str, list[str]] = {role: [] for role in ROLE_ORDER}
    for code in sorted(profiles):
        profile = profiles[code]
        role = assigned.get(code, laggard_role)
        role_by_code[code] = role
        role_layers[role].append(code)
        warning_labels = tuple(warnings_by_code.get(code, ()))
        warning_cn: str | None = None
        if role == laggard_role:
            warning_cn = laggard_warning
        elif "ONE_WORD_LOCK_WARNING" in warning_labels:
            warning_cn = "单日一字板锁死，真实换手受限，需防开板兑现。"
        roles.append(
            _role_record(
                profile,
                role,
                warning_labels=warning_labels,
                warning_cn=warning_cn,
                role_params=role_params,
            )
        )

    leader_intact = False
    if leader_profile is not None:
        leader_intact = (
            leader_profile.above_ma20 is True
            and profile_ma_ok(leader_profile, mid_tolerance)
            and (leader_profile.ret1d is None or leader_profile.ret1d >= -0.05)
        )
    mid_profiles = [profiles[code] for code in mid_codes if code in profiles]
    mid_army_above_ma20 = bool(mid_profiles) and all(
        profile.above_ma20 is True for profile in mid_profiles
    )
    laggard_profiles = [
        profile for code, profile in profiles.items() if role_by_code.get(code) == laggard_role
    ]
    laggard_dropping_first = False
    for laggard in laggard_profiles:
        if laggard.ret1d is None:
            continue
        leader_ret1d = leader_profile.ret1d if leader_profile is not None else None
        below_or_falling = laggard.above_ma20 is False or laggard.ret1d <= lag_drop_floor
        falls_more_than_leader = leader_ret1d is not None and laggard.ret1d < leader_ret1d
        falls_more_than_bench = bench_ret1d is not None and laggard.ret1d < bench_ret1d
        if below_or_falling and (falls_more_than_leader or falls_more_than_bench):
            laggard_dropping_first = True
            break

    member_metrics: dict[str, dict[str, object]] = {}
    for code, profile in sorted(profiles.items()):
        member_metrics[code] = {
            "name": profile.name,
            "ret1d": _metric_value(profile.ret1d),
            "ret5": _metric_value(profile.ret5),
            "ret10": _metric_value(profile.ret10),
            "ret20": _metric_value(profile.ret20),
            "avg_amount_5": _metric_value(profile.avg_amount_5),
            "avg_amount_20": _metric_value(profile.avg_amount_20),
            "above_ma20": profile.above_ma20,
            "above_ma20_streak": profile.above_ma20_streak,
            "active_breakout": profile.active_breakout,
            "incubation": profile.incubation,
            "limit_up_like": profile.limit_up_like,
            "one_word_lock": profile.one_word_lock,
            "first_move_days_ago": profile.first_move_days_ago,
            "laggard_reasons_cn": laggard_reasons.get(code, []),
        }

    return {
        "trade_date": as_of_date.isoformat(),
        "valid_members": len(profiles),
        "above_ma20_eligible_members": sum(
            profile.above_ma20 is not None for profile in profiles.values()
        ),
        "active_breakout_count": active_count,
        "incubation_count": incubation_count,
        "above_ma20_share": _metric_value(above_ma20_share),
        "above_ma20_share_5d_ago": _metric_value(share_5d_ago),
        "diffusion_5d": _metric_value(diffusion_5d),
        "limit_up_like_count": limit_up_count,
        "one_word_lock_count": one_word_count,
        "cohort_confirmed": cohort_confirmed,
        "cohort_confirmation_basis": confirmation_basis,
        "proxy_note": _role_str(role_params, "proxy_note", PROXY_NOTE),
        "role_status": _role_str(role_params, "role_status", ROLE_STATUS),
        "roles": roles,
        "role_by_code": role_by_code,
        "role_layers": role_layers,
        "member_metrics": member_metrics,
        "leader_intact": leader_intact,
        "mid_army_above_ma20": mid_army_above_ma20,
        "laggard_dropping_first": laggard_dropping_first,
    }


def profile_ma_ok(profile: _MemberProfile, tolerance: float) -> bool:
    """Leader-health helper: price should remain above MA10 with tolerance."""
    if profile.ma10 is None:
        return False
    return profile.bars[-1].close >= profile.ma10 * (1.0 - tolerance)
