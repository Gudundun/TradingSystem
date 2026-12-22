"""Mainline Module 2 case lifecycle, ebb exit, Wave-2 radar, and review scoreboard.

Ported from IDEA-012 for incremental integration into TradingSystem.

Hard invariants:
  * 100% strictly causal (Prefix-Invariance): mutating bars after ``t`` never
    changes profile triggers, ebb severity, or the Wave-2 radar at day ``t``.
  * All price calculations use HFQ; volume ratio uses aligned ``volume``;
    one-word-lock days are never misread as ground-volume washout.
  * Governance: PROPOSED / authority=False / investment_value=UNKNOWN /
    human_decision_required=True; all lifecycle transitions remain human decisions.
"""

from __future__ import annotations

import json
import math
import random
import sqlite3
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_CONFIG_DIR = Path(__file__).resolve().parent / "configs"
DEFAULT_LIFECYCLE_CONFIG_PATH = _CONFIG_DIR / "v1_lifecycle_rules.json"
DEFAULT_LIFECYCLE_CONFIG = DEFAULT_LIFECYCLE_CONFIG_PATH

PROFILE_ORDER = ("SENSITIVE", "BALANCED", "CONSERVATIVE")
VALID_STATES: set[str] = {
    "ACTIVE_DAILY",
    "COOLDOWN_WEEKLY",
    "ARCHIVED_FROZEN",
    "REVIVED_WAVE2",
    "DISMISSED_NO_VALUE",
}

STATE_CN: dict[str, str] = {
    "ACTIVE_DAILY": "日频跟踪",
    "COOLDOWN_WEEKLY": "降频周观",
    "ARCHIVED_FROZEN": "归档封存",
    "REVIVED_WAVE2": "二波重启",
    "DISMISSED_NO_VALUE": "彻底废弃",
}

ACTION_CN: dict[str, str] = {
    "KEEP_ACTIVE": "继续日频跟踪",
    "COOLDOWN_WEEKLY": "建议降频周观",
    "ARCHIVED_FROZEN": "建议归档封存",
}

SEVERITY_CN: dict[str, str] = {
    "NONE": "趋势正常",
    "MILD_COOLING": "初现降温",
    "MODERATE_EBB": "明确退潮",
    "SEVERE_WASH": "深度退潮",
}

TEMPO_CN: dict[str, str] = {
    "FAST_TEMPO": "快节奏题材",
    "TREND_TEMPO": "中线趋势",
}

PROFILE_CN: dict[str, str] = {
    "SENSITIVE": "敏锐预警档（早退防深套）",
    "BALANCED": "标准均衡档（默认推荐）",
    "CONSERVATIVE": "耐心确认档（防洗盘错杀）",
}

OUTCOME_CN: dict[str, str] = {
    "GOOD_EXIT": "有效退出（规避后续回撤/滞涨）",
    "MISSED_WAVE2": "漏掉二波（退出后显著反弹/唤醒）",
    "EARLY_MILD_REBOUND": "温和反抽（未达二波阈值）",
    "STUBBORN_HOLD": "死扛深套（继续持有后深跌）",
    "GOOD_HOLD": "有效持有（继续上涨）",
    "FLAT_HOLD": "横盘持有",
    "PENDING_HORIZON": "未满后验观察期",
}

LIFECYCLE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS case_lifecycle_state (
    case_id                  TEXT PRIMARY KEY,
    lifecycle_state          TEXT NOT NULL DEFAULT 'ACTIVE_DAILY',
    tempo_bucket             TEXT NOT NULL DEFAULT 'TREND_TEMPO',
    parent_wave_id           TEXT,
    wave_number              INTEGER NOT NULL DEFAULT 1,
    last_human_decision_date TEXT,
    last_reviewed_at         TEXT,
    updated_at               TEXT NOT NULL,
    FOREIGN KEY (case_id) REFERENCES cases (case_id)
);

CREATE TABLE IF NOT EXISTS case_lifecycle_decisions (
    decision_id                  TEXT PRIMARY KEY,
    case_id                      TEXT NOT NULL,
    decision_date                TEXT NOT NULL,
    from_state                   TEXT NOT NULL,
    to_state                     TEXT NOT NULL,
    human_reason                 TEXT NOT NULL,
    recommended_by_profiles_json TEXT NOT NULL,
    snapshot_json                TEXT NOT NULL,
    eval_t20_json                TEXT,
    eval_t60_json                TEXT,
    created_at                   TEXT NOT NULL,
    FOREIGN KEY (case_id) REFERENCES cases (case_id)
);
CREATE INDEX IF NOT EXISTS idx_cld_case_date ON case_lifecycle_decisions (case_id, decision_date);
"""


def load_lifecycle_config(path: Path | str | None = None) -> dict[str, Any]:
    """Load lifecycle rules from the package or an explicit path with governance guards."""
    cfg_path = Path(path) if path is not None else DEFAULT_LIFECYCLE_CONFIG_PATH
    raw: dict[str, Any] = json.loads(cfg_path.read_text(encoding="utf-8"))
    if raw.get("status") != "PROPOSED":
        raise ValueError("lifecycle rules must keep status=PROPOSED")
    if raw.get("authority") is not False:
        raise ValueError("lifecycle rules must enforce authority=false")
    if raw.get("investment_value") != "UNKNOWN":
        raise ValueError("lifecycle rules must keep investment_value=UNKNOWN")
    if raw.get("human_decision_required") is not True:
        raise ValueError("lifecycle rules must enforce human_decision_required=true")
    return raw


def infer_tempo_bucket(
    tempo_rhythm: str | None,
    config: Mapping[str, Any] | None = None,
) -> str:
    cfg = config if config is not None else load_lifecycle_config()
    configured_fast = cfg.get("fast_tempo_rhythms")
    fast_set = (
        {str(item) for item in configured_fast}
        if configured_fast
        else {"FAST_EVENT_SURGE_2_6W", "FALSE_START_ABORTED"}
    )
    return "FAST_TEMPO" if tempo_rhythm in fast_set else "TREND_TEMPO"


def _r4(v: float | None) -> float | None:
    if v is None or math.isnan(v) or math.isinf(v):
        return None
    return round(float(v), 4)


def _mean(vals: Sequence[float]) -> float | None:
    return (sum(vals) / len(vals)) if vals else None


def _precompute_member_causal_series(
    bars: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Precompute strictly causal per-day cohort metrics for one pair member."""
    out: dict[str, dict[str, Any]] = {}
    closes: list[float] = []
    vols: list[float] = []
    peak_c = -1.0
    for i, bar in enumerate(bars):
        trade_date = str(bar["trade_date"])
        close = float(bar["hfq_close"])
        volume = float(bar.get("volume") or 0.0)
        closes.append(close)
        vols.append(volume)
        if close > peak_c:
            peak_c = close
        ma20_raw = _mean(closes[i - 19 : i + 1]) if i >= 19 else bar.get("ma20")
        ma20 = float(ma20_raw) if ma20_raw is not None else None
        v_base = _mean(vols[i - 20 : i]) if i >= 20 else None
        vol_ratio = (volume / v_base) if (v_base and v_base > 0) else None
        ret_raw = (
            (close / closes[i - 1] - 1.0)
            if (i >= 1 and closes[i - 1] > 0)
            else bar.get("hfq_ret_1d")
        )
        ret = float(ret_raw) if ret_raw is not None else None
        drawdown = (close / peak_c - 1.0) if peak_c > 0 else 0.0
        out[trade_date] = {
            "close": close,
            "ma20": ma20,
            "below_ma20": bool(ma20 is not None and close < ma20),
            "above_ma20": bool(ma20 is not None and close > ma20),
            "dd_from_peak": drawdown,
            "vol_ratio": vol_ratio,
            "ret_1d": ret,
        }
    return out


def _build_cohort_daily_lookup(
    cohort_bars_by_case: Mapping[str, Sequence[Mapping[str, Any]]] | None,
    as_of_date: str | None = None,
) -> list[dict[str, dict[str, Any]]]:
    if not cohort_bars_by_case:
        return []
    result: list[dict[str, dict[str, Any]]] = []
    for bars in cohort_bars_by_case.values():
        clipped = [
            bar for bar in bars if as_of_date is None or str(bar["trade_date"]) <= as_of_date
        ]
        if clipped:
            result.append(_precompute_member_causal_series(clipped))
    return result


def evaluate_lifecycle_series(
    *,
    case_id: str,
    tempo_bucket: str,
    daily_bars: Sequence[Mapping[str, Any]],
    tech_signals: Sequence[Mapping[str, Any]] = (),
    cohort_bars_by_case: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    lifecycle_state: str = "ACTIVE_DAILY",
    config: Mapping[str, Any] | None = None,
    as_of_date: str | None = None,
) -> list[dict[str, Any]]:
    """Evaluate three profiles, severity, and Wave-2 radar causally day by day."""
    cfg = config if config is not None else load_lifecycle_config()
    bars = [bar for bar in daily_bars if as_of_date is None or str(bar["trade_date"]) <= as_of_date]
    if not bars:
        return []

    sigs_by_date: dict[str, set[str]] = {}
    for signal in tech_signals:
        signal_date = str(signal["trade_date"])
        if as_of_date is not None and signal_date > as_of_date:
            continue
        sigs_by_date.setdefault(signal_date, set()).add(str(signal["pattern_id"]))

    cohort_series = _build_cohort_daily_lookup(cohort_bars_by_case, as_of_date=as_of_date)

    break_pattern_ids = {
        str(item)
        for item in (
            cfg.get("break_pattern_ids") or ("UPTREND_BREAK_CLEAR", "DOUBLE_TOP_NECK_BREAK")
        )
    }
    break_lookback = int(cfg.get("break_pattern_lookback_days", 5))
    min_runup_giveback = float(cfg.get("min_runup_for_giveback", 0.30))

    wave2_cfg = cfg["wave2_wakeup_radar"]
    wave2_eligible = {str(item) for item in wave2_cfg["eligible_states"]}
    wave2_restart_pattern_ids = {str(item) for item in wave2_cfg["restart_pattern_ids"]}
    wave2_restart_lookback = int(wave2_cfg["restart_pattern_lookback_days"])
    wave2_min_days = int(
        wave2_cfg["min_days_since_peak_fast"]
        if tempo_bucket == "FAST_TEMPO"
        else wave2_cfg["min_days_since_peak_trend"]
    )

    closes: list[float] = []
    vols: list[float] = []
    vol_5ds: list[float | None] = []
    dates: list[str] = []

    peak_close = -1.0
    peak_idx = 0
    peak_date = str(bars[0]["trade_date"])

    below_ma10_streak = 0
    below_ma20_streak = 0
    below_ma60_streak = 0
    above_ma20_streak = 0
    vol_shrink35_streak = 0
    had_ground_vol_since_peak = False
    had_ma_squeeze_since_peak = False

    profile_cooldown_streaks: dict[str, int] = {profile_id: 0 for profile_id in PROFILE_ORDER}
    results: list[dict[str, Any]] = []

    for t, bar in enumerate(bars):
        trade_date = str(bar["trade_date"])
        close = float(bar["hfq_close"])
        volume = float(bar.get("volume") or 0.0)
        one_word_lock = int(bar.get("one_word_lock_flag") or 0)
        limit_up = int(bar.get("limit_up_flag") or 0)
        distortion_flag = str(
            bar.get("tech_distortion_flag")
            or ("DISTORTED_BY_LIMIT_LOCK" if one_word_lock else "CLEAN")
        )

        dates.append(trade_date)
        closes.append(close)
        vols.append(volume)

        if t >= 1 and closes[t - 1] > 0:
            ret1: float | None = close / closes[t - 1] - 1.0
        elif bar.get("hfq_ret_1d") is not None:
            ret1 = float(bar["hfq_ret_1d"])
        else:
            ret1 = None

        ma5 = (
            float(bar["ma5"])
            if bar.get("ma5") is not None
            else (_mean(closes[t - 4 : t + 1]) if t >= 4 else None)
        )
        ma10 = (
            float(bar["ma10"])
            if bar.get("ma10") is not None
            else (_mean(closes[t - 9 : t + 1]) if t >= 9 else None)
        )
        ma20 = (
            float(bar["ma20"])
            if bar.get("ma20") is not None
            else (_mean(closes[t - 19 : t + 1]) if t >= 19 else None)
        )
        ma60 = (
            float(bar["ma60"])
            if bar.get("ma60") is not None
            else (_mean(closes[t - 59 : t + 1]) if t >= 59 else None)
        )
        rs20 = float(bar["rs20_hs300"]) if bar.get("rs20_hs300") is not None else None

        vol_5d = _mean(vols[max(0, t - 4) : t + 1]) if t >= 4 else _mean(vols)
        vol_5ds.append(vol_5d)
        v_base20 = _mean(vols[t - 20 : t]) if t >= 20 else None
        vol_ratio = (volume / v_base20) if (v_base20 and v_base20 > 0) else None

        if close > peak_close:
            peak_close = close
            peak_idx = t
            peak_date = trade_date
            vol_shrink35_streak = 0
            had_ground_vol_since_peak = False
            had_ma_squeeze_since_peak = False

        days_since_peak = t - peak_idx
        dd_from_peak = (close / peak_close - 1.0) if peak_close > 0 else 0.0

        run_base = min(closes[: peak_idx + 1])
        runup_to_peak = (peak_close / run_base - 1.0) if run_base > 0 else 0.0
        if runup_to_peak >= min_runup_giveback and (peak_close - run_base) > 1e-9:
            giveback_ratio: float | None = max(0.0, (peak_close - close) / (peak_close - run_base))
        else:
            giveback_ratio = None

        climax_start = max(0, peak_idx - 10)
        climax_end = min(t, peak_idx + 4)
        climax_candidates = [
            value
            for value in vol_5ds[climax_start : climax_end + 1]
            if value is not None and value > 0
        ]
        climax_vol_5d = max(climax_candidates) if climax_candidates else (vol_5d or 0.0)
        vol_vs_climax = (
            (vol_5d / climax_vol_5d) if (vol_5d is not None and climax_vol_5d > 0) else None
        )

        below_ma10_streak = below_ma10_streak + 1 if (ma10 is not None and close < ma10) else 0
        below_ma20_streak = below_ma20_streak + 1 if (ma20 is not None and close < ma20) else 0
        below_ma60_streak = below_ma60_streak + 1 if (ma60 is not None and close < ma60) else 0
        above_ma20_streak = above_ma20_streak + 1 if (ma20 is not None and close > ma20) else 0

        if days_since_peak > 0:
            if not one_word_lock and vol_vs_climax is not None and vol_vs_climax < 0.35:
                vol_shrink35_streak += 1
            else:
                vol_shrink35_streak = 0
            if (
                not one_word_lock
                and vol_vs_climax is not None
                and vol_vs_climax < float(wave2_cfg["washout_vol_ratio_max"])
            ):
                had_ground_vol_since_peak = True
            if ma5 is not None and ma10 is not None and ma20 is not None and ma20 > 0:
                ma_spread = (max(ma5, ma10, ma20) - min(ma5, ma10, ma20)) / ma20
                if ma_spread < float(wave2_cfg["ma_squeeze_spread_max"]):
                    had_ma_squeeze_since_peak = True

        recent_break_dates = dates[max(0, t - break_lookback + 1) : t + 1]
        has_break_pattern = any(
            bool(sigs_by_date.get(recent_date, set()) & break_pattern_ids)
            for recent_date in recent_break_dates
        )

        recent_restart_dates = dates[max(0, t - wave2_restart_lookback + 1) : t + 1]
        has_restart_pattern = any(
            bool(sigs_by_date.get(recent_date, set()) & wave2_restart_pattern_ids)
            for recent_date in recent_restart_dates
        )

        cohort_total = 0
        cohort_below_ma20 = 0
        cohort_3d_strong = 0
        recent_3d = dates[max(0, t - int(wave2_cfg["cohort_strong_window_days"]) + 1) : t + 1]
        for member_series in cohort_series:
            if trade_date in member_series:
                cohort_total += 1
                if member_series[trade_date]["below_ma20"]:
                    cohort_below_ma20 += 1
            strong_recent = False
            for recent_date in recent_3d:
                member_row = member_series.get(recent_date)
                if (
                    member_row
                    and member_row["above_ma20"]
                    and member_row["ret_1d"] is not None
                    and member_row["ret_1d"] > 0
                    and member_row["vol_ratio"] is not None
                    and member_row["vol_ratio"] >= float(wave2_cfg["cohort_strong_vol_ratio_min"])
                ):
                    strong_recent = True
                    break
            if strong_recent:
                cohort_3d_strong += 1
        cohort_below_ma20_share = cohort_below_ma20 / cohort_total if cohort_total > 0 else 0.0

        profile_results: dict[str, dict[str, Any]] = {}
        for profile_id in PROFILE_ORDER:
            profile_cfg = cfg["profiles"][profile_id][tempo_bucket]
            cooldown_cfg = profile_cfg["cooldown"]
            archive_cfg = profile_cfg["archive"]

            cooldown_reasons: list[str] = []
            if dd_from_peak <= float(cooldown_cfg["drawdown_from_peak"]):
                cooldown_reasons.append(
                    f"峰值回撤 {dd_from_peak * 100:.1f}% ≤ "
                    f"{cooldown_cfg['drawdown_from_peak'] * 100:.0f}%"
                )

            ma_break_hit = False
            if cooldown_cfg.get("below_ma10_days") is not None and below_ma10_streak >= int(
                cooldown_cfg["below_ma10_days"]
            ):
                ma_break_hit = True
            if cooldown_cfg.get("below_ma20_days") is not None and below_ma20_streak >= int(
                cooldown_cfg["below_ma20_days"]
            ):
                ma_break_hit = True
            if (
                cooldown_cfg.get("allow_vol_break_ma20")
                and ma20 is not None
                and close < ma20
                and vol_ratio is not None
                and vol_ratio >= float(cooldown_cfg.get("vol_break_ratio", 1.2))
            ):
                ma_break_hit = True
            if has_break_pattern:
                ma_break_hit = True
            if ma_break_hit:
                cooldown_reasons.append("均线有效破位或触发趋势/颈线破位形态")

            if (
                rs20 is not None
                and rs20 < 0
                and not one_word_lock
                and vol_vs_climax is not None
                and vol_vs_climax <= float(cooldown_cfg["climax_vol_shrink_ratio"])
            ):
                cooldown_reasons.append(
                    f"相对强弱转负(RS20={rs20 * 100:.1f}%)且量能萎缩至高潮期 "
                    f"{vol_vs_climax * 100:.0f}%"
                )

            if cohort_total >= 2:
                cohort_weak_count = 0
                for member_series in cohort_series:
                    if trade_date in member_series and (
                        member_series[trade_date]["below_ma20"]
                        or member_series[trade_date]["dd_from_peak"]
                        <= float(cooldown_cfg["drawdown_from_peak"])
                    ):
                        cohort_weak_count += 1
                cohort_weak_share = cohort_weak_count / cohort_total
                if cohort_weak_share >= float(cooldown_cfg["cohort_resonance_share"]):
                    cooldown_reasons.append(
                        f"同梯队共振转弱({cohort_weak_count}/{cohort_total}只破MA20或超回撤线)"
                    )

            cooldown_triggered = len(cooldown_reasons) >= int(cooldown_cfg["min_triggers"])
            if cooldown_triggered:
                profile_cooldown_streaks[profile_id] += 1
            else:
                profile_cooldown_streaks[profile_id] = 0

            hard_reasons: list[str] = []
            hard_a_kill = False
            requires_ma60 = bool(archive_cfg.get("hard_drawdown_requires_ma60", False))
            required_ma60_days = int(archive_cfg.get("hard_below_ma60_days") or 1)
            if requires_ma60:
                if dd_from_peak <= float(archive_cfg["hard_drawdown"]) and (
                    below_ma60_streak >= required_ma60_days
                    or days_since_peak >= int(archive_cfg["hard_no_new_high_days"])
                ):
                    hard_reasons.append(
                        f"深度回撤 {dd_from_peak * 100:.1f}% 且"
                        + (
                            f"连续 {below_ma60_streak} 日跌破 MA60"
                            if below_ma60_streak >= required_ma60_days
                            else f"距前顶 {days_since_peak} 日未修复"
                        )
                    )
                    hard_a_kill = True
            else:
                if dd_from_peak <= float(archive_cfg["hard_drawdown"]):
                    hard_reasons.append(
                        f"深度A杀回撤 {dd_from_peak * 100:.1f}% ≤ "
                        f"{archive_cfg['hard_drawdown'] * 100:.0f}%"
                    )
                    hard_a_kill = True
                if archive_cfg.get("hard_below_ma60_days") is not None and below_ma60_streak >= int(
                    archive_cfg["hard_below_ma60_days"]
                ):
                    hard_reasons.append(f"连续 {below_ma60_streak} 日有效跌破 60 日线")
                    hard_a_kill = True

            if archive_cfg.get("hard_below_ma20_days") is not None and below_ma20_streak >= int(
                archive_cfg["hard_below_ma20_days"]
            ):
                hard_reasons.append(f"连续 {below_ma20_streak} 日跌破 20 日线")

            if (
                archive_cfg.get("hard_giveback_ratio") is not None
                and giveback_ratio is not None
                and giveback_ratio >= float(archive_cfg["hard_giveback_ratio"])
            ):
                hard_reasons.append(
                    f"起涨以来涨幅回吐 {giveback_ratio * 100:.0f}% ≥ "
                    f"{archive_cfg['hard_giveback_ratio'] * 100:.0f}%"
                )
                hard_a_kill = True

            if (
                days_since_peak >= int(archive_cfg["hard_no_new_high_days"])
                and (ma20 is not None and close < ma20)
                and dd_from_peak <= float(cooldown_cfg["drawdown_from_peak"])
            ):
                hard_reasons.append(
                    f"距前顶 {days_since_peak} 个交易日无新高、回撤 "
                    f"{dd_from_peak * 100:.1f}% 且运行于 MA20 下方"
                )

            soft_reasons: list[str] = []
            if vol_shrink35_streak >= int(archive_cfg["soft_vol_shrink_days"]):
                soft_reasons.append(f"5日均量低于高潮期 35% 已持续 {vol_shrink35_streak} 日")
            if cohort_total >= 2 and cohort_below_ma20_share >= float(
                archive_cfg["soft_cohort_below_ma20_share"]
            ):
                soft_reasons.append(f"同梯队 {cohort_below_ma20}/{cohort_total} 只跌破 MA20")
            if profile_cooldown_streaks[profile_id] >= int(
                archive_cfg["soft_cooldown_days"]
            ) and days_since_peak >= int(archive_cfg["soft_cooldown_days"]):
                soft_reasons.append(f"连续降频观察 {profile_cooldown_streaks[profile_id]} 日无起色")

            archive_triggered = (len(hard_reasons) >= 1) or (
                len(soft_reasons) >= int(archive_cfg["soft_min_triggers"])
            )

            if archive_triggered:
                action = "ARCHIVED_FROZEN"
                reasons = hard_reasons + soft_reasons
            elif cooldown_triggered:
                action = "COOLDOWN_WEEKLY"
                reasons = cooldown_reasons
            else:
                action = "KEEP_ACTIVE"
                reasons = []

            profile_results[profile_id] = {
                "profile_id": profile_id,
                "profile_cn": PROFILE_CN[profile_id],
                "action": action,
                "action_cn": ACTION_CN[action],
                "cooldown_triggered": cooldown_triggered,
                "archive_triggered": archive_triggered,
                "hard_a_kill": hard_a_kill,
                "cooldown_triggers": cooldown_reasons,
                "archive_hard_triggers": hard_reasons,
                "archive_soft_triggers": soft_reasons,
                "reasons": reasons,
            }

        sensitive_action = profile_results["SENSITIVE"]["action"]
        balanced_action = profile_results["BALANCED"]["action"]
        conservative_action = profile_results["CONSERVATIVE"]["action"]
        balanced_hard = bool(profile_results["BALANCED"]["hard_a_kill"])

        if conservative_action == "ARCHIVED_FROZEN" or (
            balanced_action == "ARCHIVED_FROZEN" and balanced_hard
        ):
            ebb_severity = "SEVERE_WASH"
        elif balanced_action in {"COOLDOWN_WEEKLY", "ARCHIVED_FROZEN"}:
            ebb_severity = "MODERATE_EBB"
        elif sensitive_action in {"COOLDOWN_WEEKLY", "ARCHIVED_FROZEN"}:
            ebb_severity = "MILD_COOLING"
        else:
            ebb_severity = "NONE"

        cond1_wash = (days_since_peak >= wave2_min_days) and (
            had_ground_vol_since_peak or had_ma_squeeze_since_peak
        )
        price_restart = (above_ma20_streak >= int(wave2_cfg["above_ma20_confirm_days"])) or (
            ma20 is not None
            and close > ma20
            and (
                (ret1 is not None and ret1 >= float(wave2_cfg["big_restart_ret_min"]))
                or limit_up == 1
            )
        )
        vol_or_pattern_restart = (
            (vol_ratio is not None and vol_ratio >= float(wave2_cfg["restart_vol_ratio_min"]))
            or (one_word_lock == 1)
            or has_restart_pattern
        )
        cond2_restart = bool(price_restart and vol_or_pattern_restart)
        cond3_anti_deadcat = bool(
            (rs20 is not None and rs20 > 0)
            or (cohort_3d_strong >= int(wave2_cfg["cohort_strong_min_count"]))
        )
        raw_wave2_signal = bool(cond1_wash and cond2_restart and cond3_anti_deadcat)

        if lifecycle_state in wave2_eligible:
            wave2_alert = raw_wave2_signal
            wave2_status = "WAKEUP_ALERT" if wave2_alert else "WATCHING_SILENT"
        else:
            wave2_alert = False
            wave2_status = (
                "EXCLUDED_DISMISSED"
                if lifecycle_state == "DISMISSED_NO_VALUE"
                else "NOT_ARCHIVED_OR_COOLDOWN"
            )

        wave2_reasons: list[str] = []
        if cond1_wash:
            wash_kind = "地量洗盘" if had_ground_vol_since_peak else "均线粘合"
            wave2_reasons.append(f"洗盘充分(距前顶{days_since_peak}日·曾现{wash_kind})")
        if cond2_restart:
            wave2_reasons.append("右侧放量/形态重启站上MA20")
        if cond3_anti_deadcat:
            wave2_reasons.append(
                f"防死猫跳通过(RS20={rs20 * 100:+.1f}%)"
                if (rs20 is not None and rs20 > 0)
                else f"防死猫跳通过(同梯队{cohort_3d_strong}股3日同步放量转强)"
            )

        results.append(
            {
                "case_id": case_id,
                "trade_date": trade_date,
                "tempo_bucket": tempo_bucket,
                "tempo_cn": TEMPO_CN[tempo_bucket],
                "lifecycle_state": lifecycle_state,
                "lifecycle_state_cn": STATE_CN.get(lifecycle_state, lifecycle_state),
                "hfq_close": _r4(close),
                "peak_date": peak_date,
                "peak_close": _r4(peak_close),
                "days_since_peak": days_since_peak,
                "dd_from_peak": _r4(dd_from_peak),
                "giveback_ratio": _r4(giveback_ratio),
                "below_ma10_streak": below_ma10_streak,
                "below_ma20_streak": below_ma20_streak,
                "below_ma60_streak": below_ma60_streak,
                "vol_ratio": _r4(vol_ratio),
                "vol_vs_climax": _r4(vol_vs_climax),
                "rs20_hs300": _r4(rs20),
                "cohort_below_ma20_share": _r4(cohort_below_ma20_share),
                "distortion_flag": distortion_flag,
                "profiles": profile_results,
                "ebb_severity": ebb_severity,
                "ebb_severity_cn": SEVERITY_CN[ebb_severity],
                "wave2_radar": {
                    "eligible": lifecycle_state in wave2_eligible,
                    "status": wave2_status,
                    "alert": wave2_alert,
                    "raw_signal": raw_wave2_signal,
                    "cond1_wash": cond1_wash,
                    "cond2_restart": cond2_restart,
                    "cond3_anti_deadcat": cond3_anti_deadcat,
                    "reasons": wave2_reasons,
                },
            }
        )

    return results


def ensure_lifecycle_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(LIFECYCLE_SCHEMA_SQL)


def sync_default_lifecycle_states(
    conn: sqlite3.Connection,
    cases_rows: Sequence[Mapping[str, Any]],
    tax_by_case: Mapping[str, Mapping[str, Any]],
    config: Mapping[str, Any] | None = None,
) -> None:
    """Insert default ACTIVE_DAILY states without overwriting human decisions."""
    ensure_lifecycle_tables(conn)
    cfg = config if config is not None else load_lifecycle_config()
    now_iso = datetime.now(UTC).astimezone().isoformat(timespec="seconds")

    pair_lead_tempo: dict[str, str] = {}
    for case in cases_rows:
        if case["role"] == "POSITIVE":
            taxonomy = tax_by_case.get(str(case["case_id"])) or {}
            pair_lead_tempo[str(case["pair_id"])] = infer_tempo_bucket(
                str(taxonomy.get("tempo_rhythm"))
                if taxonomy.get("tempo_rhythm") is not None
                else None,
                cfg,
            )

    for case in cases_rows:
        case_id = str(case["case_id"])
        taxonomy = tax_by_case.get(case_id) or {}
        tempo_rhythm = (
            str(taxonomy["tempo_rhythm"]) if taxonomy.get("tempo_rhythm") is not None else None
        )
        bucket = pair_lead_tempo.get(str(case["pair_id"])) or infer_tempo_bucket(tempo_rhythm, cfg)
        conn.execute(
            """
            INSERT OR IGNORE INTO case_lifecycle_state
            (case_id, lifecycle_state, tempo_bucket, parent_wave_id, wave_number,
             last_human_decision_date, last_reviewed_at, updated_at)
            VALUES (?, 'ACTIVE_DAILY', ?, NULL, 1, NULL, NULL, ?)
            """,
            (case_id, bucket, now_iso),
        )
        conn.execute(
            "UPDATE case_lifecycle_state SET tempo_bucket = ? WHERE case_id = ?",
            (bucket, case_id),
        )


def _load_db_inputs(
    conn: sqlite3.Connection,
) -> tuple[
    dict[str, dict[str, Any]],
    dict[str, list[dict[str, Any]]],
    dict[str, list[dict[str, Any]]],
    dict[str, dict[str, Any]],
    dict[str, dict[str, Any]],
]:
    cases: dict[str, dict[str, Any]] = {}
    for row in conn.execute("SELECT * FROM cases ORDER BY case_id").fetchall():
        cases[str(row["case_id"])] = dict(row)

    daily_by_case: dict[str, list[dict[str, Any]]] = {case_id: [] for case_id in cases}
    for row in conn.execute(
        "SELECT * FROM case_daily_features ORDER BY case_id, trade_date ASC"
    ).fetchall():
        daily_by_case[str(row["case_id"])].append(dict(row))

    sigs_by_case: dict[str, list[dict[str, Any]]] = {case_id: [] for case_id in cases}
    for row in conn.execute(
        "SELECT * FROM case_tech_signals ORDER BY case_id, trade_date ASC"
    ).fetchall():
        sigs_by_case[str(row["case_id"])].append(dict(row))

    tax_by_case: dict[str, dict[str, Any]] = {}
    for row in conn.execute("SELECT * FROM case_taxonomy").fetchall():
        tax_by_case[str(row["case_id"])] = dict(row)

    ensure_lifecycle_tables(conn)
    sync_default_lifecycle_states(conn, list(cases.values()), tax_by_case)

    state_by_case: dict[str, dict[str, Any]] = {}
    for row in conn.execute("SELECT * FROM case_lifecycle_state").fetchall():
        state_by_case[str(row["case_id"])] = dict(row)

    return cases, daily_by_case, sigs_by_case, tax_by_case, state_by_case


def _cohort_map_for_case(
    case_id: str,
    cases: Mapping[str, Mapping[str, Any]],
    daily_by_case: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, Sequence[Mapping[str, Any]]]:
    pair_id = str(cases[case_id]["pair_id"])
    return {
        str(cid): daily_by_case[cid]
        for cid, case in cases.items()
        if str(case["pair_id"]) == pair_id and case["role"] in {"POSITIVE", "SYMPATHY_POSITIVE"}
    }


def _evaluate_horizon_outcome(
    *,
    decision_idx: int,
    to_state: str,
    daily_bars: Sequence[Mapping[str, Any]],
    series_eval: Sequence[Mapping[str, Any]],
    horizon: int,
    cfg: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Evaluate T+horizon outcome once that many forward bars exist."""
    if decision_idx + horizon >= len(daily_bars):
        return None
    start_close = float(daily_bars[decision_idx]["hfq_close"])
    if start_close <= 0:
        return None
    forward_bars = daily_bars[decision_idx + 1 : decision_idx + horizon + 1]
    forward_closes = [float(bar["hfq_close"]) for bar in forward_bars]
    end_close = forward_closes[-1]
    ret_end = end_close / start_close - 1.0
    max_rebound = max(forward_closes) / start_close - 1.0
    max_drawdown = min(forward_closes) / start_close - 1.0
    wave2_fired = any(
        bool(series_eval[index]["wave2_radar"]["raw_signal"])
        for index in range(decision_idx + 1, decision_idx + horizon + 1)
    )

    post_eval = cfg["post_eval_rules"]
    exited = to_state in {
        "COOLDOWN_WEEKLY",
        "ARCHIVED_FROZEN",
        "DISMISSED_NO_VALUE",
    }
    if exited:
        if max_rebound >= float(post_eval["missed_wave2_rebound_min"]) or wave2_fired:
            verdict = "MISSED_WAVE2"
        elif ret_end <= float(post_eval["good_exit_max_rebound"]):
            verdict = "GOOD_EXIT"
        else:
            verdict = "EARLY_MILD_REBOUND"
    elif max_drawdown <= float(post_eval["stubborn_hold_drawdown_max"]):
        verdict = "STUBBORN_HOLD"
    elif ret_end > 0:
        verdict = "GOOD_HOLD"
    else:
        verdict = "FLAT_HOLD"

    return {
        "horizon_days": horizon,
        "eval_date": str(daily_bars[decision_idx + horizon]["trade_date"]),
        "ret_at_horizon": _r4(ret_end),
        "max_rebound_in_horizon": _r4(max_rebound),
        "max_dd_in_horizon": _r4(max_drawdown),
        "wave2_raw_fired": wave2_fired,
        "verdict": verdict,
        "verdict_cn": OUTCOME_CN[verdict],
    }


def record_human_decision(
    db_path: Path,
    *,
    case_id: str,
    to_state: str,
    decision_date: str,
    human_reason: str,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Append an immutable human lifecycle decision and update current state."""
    if to_state not in VALID_STATES:
        raise ValueError(f"Invalid lifecycle state: {to_state}")
    cfg = config if config is not None else load_lifecycle_config()
    now_iso = datetime.now(UTC).astimezone().isoformat(timespec="seconds")

    decision_id = ""
    from_state = ""
    effective_date = ""
    recommended_profiles: dict[str, dict[str, Any]] = {}
    snapshot_payload: dict[str, Any] = {}

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        cases, daily_by_case, sigs_by_case, _, state_by_case = _load_db_inputs(conn)
        if case_id not in cases:
            raise KeyError(f"Unknown case_id: {case_id}")
        current_state_row = state_by_case[case_id]
        from_state = str(current_state_row["lifecycle_state"])
        tempo_bucket = str(current_state_row["tempo_bucket"])

        cohort_map = _cohort_map_for_case(case_id, cases, daily_by_case)
        point_in_time_series = evaluate_lifecycle_series(
            case_id=case_id,
            tempo_bucket=tempo_bucket,
            daily_bars=daily_by_case[case_id],
            tech_signals=sigs_by_case[case_id],
            cohort_bars_by_case=cohort_map,
            lifecycle_state=from_state,
            config=cfg,
            as_of_date=decision_date,
        )
        if not point_in_time_series:
            raise ValueError(f"No daily bars <= {decision_date} for {case_id}")
        snapshot = point_in_time_series[-1]
        effective_date = str(snapshot["trade_date"])

        recommended_profiles = {
            profile_id: {
                "action": snapshot["profiles"][profile_id]["action"],
                "action_cn": snapshot["profiles"][profile_id]["action_cn"],
                "reasons": snapshot["profiles"][profile_id]["reasons"],
            }
            for profile_id in PROFILE_ORDER
        }
        snapshot_payload = {
            "as_of_date": effective_date,
            "hfq_close": snapshot["hfq_close"],
            "peak_date": snapshot["peak_date"],
            "peak_close": snapshot["peak_close"],
            "days_since_peak": snapshot["days_since_peak"],
            "dd_from_peak": snapshot["dd_from_peak"],
            "giveback_ratio": snapshot["giveback_ratio"],
            "vol_ratio": snapshot["vol_ratio"],
            "vol_vs_climax": snapshot["vol_vs_climax"],
            "rs20_hs300": snapshot["rs20_hs300"],
            "ebb_severity": snapshot["ebb_severity"],
            "ebb_severity_cn": snapshot["ebb_severity_cn"],
            "wave2_radar": snapshot["wave2_radar"],
        }

        decision_id = f"DEC-{case_id}-{effective_date}-{uuid.uuid4().hex[:8]}"
        conn.execute(
            """
            INSERT INTO case_lifecycle_decisions
            (decision_id, case_id, decision_date, from_state, to_state, human_reason,
             recommended_by_profiles_json, snapshot_json, eval_t20_json, eval_t60_json,
             created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?)
            """,
            (
                decision_id,
                case_id,
                effective_date,
                from_state,
                to_state,
                human_reason,
                json.dumps(recommended_profiles, ensure_ascii=False),
                json.dumps(snapshot_payload, ensure_ascii=False),
                now_iso,
            ),
        )

        wave_number = int(current_state_row["wave_number"])
        parent_wave_id = current_state_row["parent_wave_id"]
        if to_state == "REVIVED_WAVE2":
            parent_wave_id = f"{case_id}_W{wave_number}"
            wave_number += 1

        conn.execute(
            """
            UPDATE case_lifecycle_state
            SET lifecycle_state = ?,
                parent_wave_id = ?,
                wave_number = ?,
                last_human_decision_date = ?,
                updated_at = ?
            WHERE case_id = ?
            """,
            (
                to_state,
                parent_wave_id,
                wave_number,
                effective_date,
                now_iso,
                case_id,
            ),
        )
        conn.commit()
    finally:
        conn.close()

    backfill_decision_evaluations(db_path, config=cfg)
    return {
        "decision_id": decision_id,
        "case_id": case_id,
        "decision_date": effective_date,
        "from_state": from_state,
        "to_state": to_state,
        "human_reason": human_reason,
        "recommended_by_profiles": recommended_profiles,
        "snapshot": snapshot_payload,
    }


def backfill_decision_evaluations(
    db_path: Path,
    *,
    config: Mapping[str, Any] | None = None,
) -> int:
    """Backfill only eval_t20_json and eval_t60_json; never touch snapshot_json."""
    cfg = config if config is not None else load_lifecycle_config()
    updated = 0
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        cases, daily_by_case, sigs_by_case, _, state_by_case = _load_db_inputs(conn)
        rows = conn.execute(
            "SELECT * FROM case_lifecycle_decisions "
            "WHERE eval_t20_json IS NULL OR eval_t60_json IS NULL"
        ).fetchall()
        if not rows:
            return 0

        eval_cache: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            case_id = str(row["case_id"])
            if case_id not in cases:
                continue
            bars = daily_by_case[case_id]
            date_index = {str(bar["trade_date"]): index for index, bar in enumerate(bars)}
            decision_index = date_index.get(str(row["decision_date"]))
            if decision_index is None:
                continue
            if case_id not in eval_cache:
                eval_cache[case_id] = evaluate_lifecycle_series(
                    case_id=case_id,
                    tempo_bucket=str(state_by_case[case_id]["tempo_bucket"]),
                    daily_bars=bars,
                    tech_signals=sigs_by_case[case_id],
                    cohort_bars_by_case=_cohort_map_for_case(case_id, cases, daily_by_case),
                    lifecycle_state=str(state_by_case[case_id]["lifecycle_state"]),
                    config=cfg,
                )
            eval_t20: Any = (
                json.loads(row["eval_t20_json"])
                if row["eval_t20_json"]
                else _evaluate_horizon_outcome(
                    decision_idx=decision_index,
                    to_state=str(row["to_state"]),
                    daily_bars=bars,
                    series_eval=eval_cache[case_id],
                    horizon=20,
                    cfg=cfg,
                )
            )
            eval_t60: Any = (
                json.loads(row["eval_t60_json"])
                if row["eval_t60_json"]
                else _evaluate_horizon_outcome(
                    decision_idx=decision_index,
                    to_state=str(row["to_state"]),
                    daily_bars=bars,
                    series_eval=eval_cache[case_id],
                    horizon=60,
                    cfg=cfg,
                )
            )
            if (eval_t20 is not None and row["eval_t20_json"] is None) or (
                eval_t60 is not None and row["eval_t60_json"] is None
            ):
                conn.execute(
                    """
                    UPDATE case_lifecycle_decisions
                    SET eval_t20_json = ?, eval_t60_json = ?
                    WHERE decision_id = ?
                    """,
                    (
                        json.dumps(eval_t20, ensure_ascii=False) if eval_t20 is not None else None,
                        json.dumps(eval_t60, ensure_ascii=False) if eval_t60 is not None else None,
                        row["decision_id"],
                    ),
                )
                updated += 1
        conn.commit()
    finally:
        conn.close()
    return updated


def compute_profile_scoreboard(
    *,
    cases: Mapping[str, Mapping[str, Any]],
    daily_by_case: Mapping[str, Sequence[Mapping[str, Any]]],
    series_by_case: Mapping[str, Sequence[Mapping[str, Any]]],
    live_decisions: Sequence[Mapping[str, Any]],
    breakout_dates: Mapping[str, str] | None = None,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute the exploratory three-profile scoreboard with live-sample guard."""
    cfg = config if config is not None else load_lifecycle_config()
    min_runup = float(cfg.get("min_runup_for_sim_ebb", 0.15))
    min_live = int(cfg["post_eval_rules"]["min_live_decisions_for_weighting"])
    insufficient_label = str(cfg["post_eval_rules"]["insufficient_sample_label"])

    board: dict[str, dict[str, Any]] = {}
    for profile_id in PROFILE_ORDER:
        board[profile_id] = {
            "profile_id": profile_id,
            "profile_cn": PROFILE_CN[profile_id],
            "cooldown_triggers": 0,
            "archive_triggers": 0,
            "cases_triggered": 0,
            "lag_days_from_true_peak": [],
            "t20": {
                "evaluated": 0,
                "GOOD_EXIT": 0,
                "MISSED_WAVE2": 0,
                "EARLY_MILD_REBOUND": 0,
                "STUBBORN_HOLD": 0,
            },
            "t60": {
                "evaluated": 0,
                "GOOD_EXIT": 0,
                "MISSED_WAVE2": 0,
                "EARLY_MILD_REBOUND": 0,
                "STUBBORN_HOLD": 0,
            },
            "sim_events": [],
        }

    for case_id, case in sorted(cases.items()):
        bars = daily_by_case[case_id]
        series = series_by_case[case_id]
        if not bars or not series:
            continue
        true_peak_index = max(range(len(bars)), key=lambda index: float(bars[index]["hfq_close"]))
        start_after = (breakout_dates or {}).get(case_id) or str(bars[0]["trade_date"])

        for profile_id in PROFILE_ORDER:
            first_cooldown_index: int | None = None
            first_archive_index: int | None = None
            wave_low: float | None = None
            wave_peak: float | None = None
            wave_peak_index = -1
            for index, row in enumerate(series):
                trade_date = str(bars[index]["trade_date"])
                close = float(bars[index]["hfq_close"])
                if trade_date < start_after:
                    continue
                if wave_low is None or close < wave_low:
                    wave_low = close
                if wave_peak is None or close > wave_peak:
                    wave_peak = close
                    wave_peak_index = index
                runup_ok = (
                    wave_low is not None
                    and wave_low > 0
                    and wave_peak is not None
                    and (wave_peak / wave_low - 1.0) >= min_runup
                    and index > wave_peak_index
                )
                if not runup_ok:
                    continue
                action = row["profiles"][profile_id]["action"]
                if first_cooldown_index is None and action in {
                    "COOLDOWN_WEEKLY",
                    "ARCHIVED_FROZEN",
                }:
                    first_cooldown_index = index
                if first_archive_index is None and action == "ARCHIVED_FROZEN":
                    first_archive_index = index

            if first_cooldown_index is not None:
                board[profile_id]["cooldown_triggers"] += 1
                board[profile_id]["cases_triggered"] += 1
                board[profile_id]["lag_days_from_true_peak"].append(
                    first_cooldown_index - true_peak_index
                )
            if first_archive_index is not None:
                board[profile_id]["archive_triggers"] += 1

            eval_index = (
                first_archive_index if first_archive_index is not None else first_cooldown_index
            )
            if eval_index is not None:
                trigger_action = (
                    "ARCHIVED_FROZEN" if first_archive_index is not None else "COOLDOWN_WEEKLY"
                )
                eval_t20 = _evaluate_horizon_outcome(
                    decision_idx=eval_index,
                    to_state=trigger_action,
                    daily_bars=bars,
                    series_eval=series,
                    horizon=20,
                    cfg=cfg,
                )
                eval_t60 = _evaluate_horizon_outcome(
                    decision_idx=eval_index,
                    to_state=trigger_action,
                    daily_bars=bars,
                    series_eval=series,
                    horizon=60,
                    cfg=cfg,
                )
                if eval_t20 is not None:
                    board[profile_id]["t20"]["evaluated"] += 1
                    verdict20 = str(eval_t20["verdict"])
                    board[profile_id]["t20"][verdict20] = (
                        board[profile_id]["t20"].get(verdict20, 0) + 1
                    )
                if eval_t60 is not None:
                    board[profile_id]["t60"]["evaluated"] += 1
                    verdict60 = str(eval_t60["verdict"])
                    board[profile_id]["t60"][verdict60] = (
                        board[profile_id]["t60"].get(verdict60, 0) + 1
                    )
                board[profile_id]["sim_events"].append(
                    {
                        "case_id": case_id,
                        "name": case["name"],
                        "trigger_date": str(bars[eval_index]["trade_date"]),
                        "trigger_action": trigger_action,
                        "eval_t20": eval_t20,
                        "eval_t60": eval_t60,
                    }
                )
            else:
                eval_t20_hold = _evaluate_horizon_outcome(
                    decision_idx=true_peak_index,
                    to_state="ACTIVE_DAILY",
                    daily_bars=bars,
                    series_eval=series,
                    horizon=20,
                    cfg=cfg,
                )
                eval_t60_hold = _evaluate_horizon_outcome(
                    decision_idx=true_peak_index,
                    to_state="ACTIVE_DAILY",
                    daily_bars=bars,
                    series_eval=series,
                    horizon=60,
                    cfg=cfg,
                )
                if eval_t20_hold is not None and eval_t20_hold["verdict"] == "STUBBORN_HOLD":
                    board[profile_id]["t20"]["STUBBORN_HOLD"] += 1
                if eval_t60_hold is not None and eval_t60_hold["verdict"] == "STUBBORN_HOLD":
                    board[profile_id]["t60"]["STUBBORN_HOLD"] += 1

    rows_out: list[dict[str, Any]] = []
    for profile_id in PROFILE_ORDER:
        profile_board = board[profile_id]
        lags = profile_board["lag_days_from_true_peak"]
        average_lag = round(sum(lags) / len(lags), 1) if lags else None
        t20_count = int(profile_board["t20"]["evaluated"])
        t60_count = int(profile_board["t60"]["evaluated"])
        rows_out.append(
            {
                "profile_id": profile_id,
                "profile_cn": profile_board["profile_cn"],
                "cases_triggered": profile_board["cases_triggered"],
                "cooldown_triggers": profile_board["cooldown_triggers"],
                "archive_triggers": profile_board["archive_triggers"],
                "avg_days_from_true_peak": average_lag,
                "t20": {
                    **profile_board["t20"],
                    "good_exit_rate": _r4(profile_board["t20"]["GOOD_EXIT"] / t20_count)
                    if t20_count > 0
                    else None,
                    "missed_wave2_rate": _r4(profile_board["t20"]["MISSED_WAVE2"] / t20_count)
                    if t20_count > 0
                    else None,
                },
                "t60": {
                    **profile_board["t60"],
                    "good_exit_rate": _r4(profile_board["t60"]["GOOD_EXIT"] / t60_count)
                    if t60_count > 0
                    else None,
                    "missed_wave2_rate": _r4(profile_board["t60"]["MISSED_WAVE2"] / t60_count)
                    if t60_count > 0
                    else None,
                },
                "sim_events": profile_board["sim_events"],
            }
        )

    live_count = len(live_decisions)
    weight_note = (
        insufficient_label if live_count < min_live else "ELIGIBLE_FOR_HUMAN_WEIGHT_CALIBRATION"
    )
    weight_note_cn = (
        f"当前真实人工决策仅 {live_count} 笔（不足 {min_live} 笔门槛），"
        "暂保持三档等权参考，绝不拿 12 案例样本内回测强行拟合权重"
        if live_count < min_live
        else f"已积累 {live_count} 笔真实人工决策，可结合 T+60 胜率与漏二波率由人工复核调权"
    )
    return {
        "sample_scope": "IN_SAMPLE_12_CASES_EXPLORATORY",
        "live_decision_count": live_count,
        "min_live_decisions_required": min_live,
        "suggested_weight_note": weight_note,
        "suggested_weight_note_cn": weight_note_cn,
        "profiles": rows_out,
    }


def sample_archived_for_review(
    db_path: Path,
    *,
    n: int = 3,
    seed: int = 20261221,
    config: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Return a deterministic weighted blind-sampling queue for review."""
    cfg = config if config is not None else load_lifecycle_config()
    rng = random.Random(seed)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        cases, daily_by_case, sigs_by_case, _, state_by_case = _load_db_inputs(conn)
        live_decisions = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM case_lifecycle_decisions "
                "ORDER BY decision_date DESC, created_at DESC"
            ).fetchall()
        ]
        breakout_map = {
            str(row["case_id"]): str(row["slice_date"])
            for row in conn.execute(
                "SELECT case_id, slice_date FROM case_phase_slices "
                "WHERE phase_id = 'BREAKOUT_START'"
            ).fetchall()
        }
    finally:
        conn.close()

    candidates: list[dict[str, Any]] = []
    latest_decision_by_case: dict[str, dict[str, Any]] = {}
    for live_decision in live_decisions:
        case_id = str(live_decision["case_id"])
        latest_decision_by_case.setdefault(case_id, live_decision)

    for case_id, state in sorted(state_by_case.items()):
        if state["lifecycle_state"] in {"ARCHIVED_FROZEN", "COOLDOWN_WEEKLY"}:
            decision = latest_decision_by_case.get(case_id)
            raw_decision_date = (
                decision["decision_date"]
                if decision is not None
                else state["last_human_decision_date"]
            )
            decision_date = str(raw_decision_date or daily_by_case[case_id][-1]["trade_date"])
            bars = daily_by_case[case_id]
            decision_index = next(
                (
                    index
                    for index, bar in enumerate(bars)
                    if str(bar["trade_date"]) >= decision_date
                ),
                len(bars) - 1,
            )
            elapsed = max(0, len(bars) - 1 - decision_index)
            unreviewed = state["last_reviewed_at"] is None
            weight = 1.0
            if elapsed >= 60:
                weight *= 4.0
            if unreviewed:
                weight *= 3.0
            candidates.append(
                {
                    "case_id": case_id,
                    "pair_id": cases[case_id]["pair_id"],
                    "code": cases[case_id]["code"],
                    "name": cases[case_id]["name"],
                    "source_type": "LIVE_HUMAN_ARCHIVED",
                    "source_type_cn": "真实人工归档/降频",
                    "lifecycle_state": state["lifecycle_state"],
                    "lifecycle_state_cn": STATE_CN[str(state["lifecycle_state"])],
                    "blind_as_of_date": decision_date,
                    "days_elapsed_since_decision": elapsed,
                    "t60_ready": elapsed >= 60,
                    "unreviewed": unreviewed,
                    "priority_weight": weight,
                }
            )

    if not candidates:
        for case_id, case in sorted(cases.items()):
            bars = daily_by_case[case_id]
            series = evaluate_lifecycle_series(
                case_id=case_id,
                tempo_bucket=str(state_by_case[case_id]["tempo_bucket"]),
                daily_bars=bars,
                tech_signals=sigs_by_case[case_id],
                cohort_bars_by_case=_cohort_map_for_case(case_id, cases, daily_by_case),
                lifecycle_state="ACTIVE_DAILY",
                config=cfg,
            )
            breakout_date = breakout_map.get(case_id, "0000-00-00")
            archive_index = next(
                (
                    index
                    for index, row in enumerate(series)
                    if str(row["trade_date"]) >= breakout_date
                    and row["profiles"]["BALANCED"]["action"] == "ARCHIVED_FROZEN"
                ),
                None,
            )
            if archive_index is None:
                archive_index = next(
                    (
                        index
                        for index, row in enumerate(series)
                        if str(row["trade_date"]) >= breakout_date
                        and row["profiles"]["BALANCED"]["action"] == "COOLDOWN_WEEKLY"
                    ),
                    None,
                )
            if archive_index is None:
                continue
            decision_date = str(bars[archive_index]["trade_date"])
            elapsed = max(0, len(bars) - 1 - archive_index)
            unreviewed = state_by_case[case_id]["last_reviewed_at"] is None
            weight = (4.0 if elapsed >= 60 else 1.0) * (3.0 if unreviewed else 1.0)
            candidates.append(
                {
                    "case_id": case_id,
                    "pair_id": case["pair_id"],
                    "code": case["code"],
                    "name": case["name"],
                    "source_type": "SIMULATED_ARCHIVE_CANDIDATE",
                    "source_type_cn": "历史模拟退潮样本（待人工建档）",
                    "lifecycle_state": state_by_case[case_id]["lifecycle_state"],
                    "lifecycle_state_cn": STATE_CN[str(state_by_case[case_id]["lifecycle_state"])],
                    "blind_as_of_date": decision_date,
                    "days_elapsed_since_decision": elapsed,
                    "t60_ready": elapsed >= 60,
                    "unreviewed": unreviewed,
                    "priority_weight": weight,
                }
            )

    pool = list(candidates)
    picked: list[dict[str, Any]] = []
    for _ in range(min(n, len(pool))):
        total_weight = sum(float(item["priority_weight"]) for item in pool)
        threshold = rng.uniform(0.0, total_weight)
        accumulated = 0.0
        chosen_index = len(pool) - 1
        for index, item in enumerate(pool):
            accumulated += float(item["priority_weight"])
            if threshold <= accumulated:
                chosen_index = index
                break
        picked.append(pool.pop(chosen_index))
    return picked


def build_lifecycle_summary(
    db_path: Path,
    *,
    config: Mapping[str, Any] | None = None,
    as_of_date: str | None = None,
    sample_seed: int = 20261221,
) -> dict[str, Any]:
    """Compute the lifecycle monitoring summary for all cases in SQLite."""
    cfg = config if config is not None else load_lifecycle_config()
    if as_of_date is None:
        backfill_decision_evaluations(db_path, config=cfg)

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        cases, daily_by_case, sigs_by_case, _, state_by_case = _load_db_inputs(conn)
        live_decisions = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM case_lifecycle_decisions ORDER BY decision_date ASC, created_at ASC"
            ).fetchall()
        ]
        breakout_dates = {
            str(row["case_id"]): str(row["slice_date"])
            for row in conn.execute(
                "SELECT case_id, slice_date FROM case_phase_slices "
                "WHERE phase_id = 'BREAKOUT_START'"
            ).fetchall()
        }
    finally:
        conn.close()

    if as_of_date is not None:
        daily_by_case = {
            case_id: [bar for bar in bars if str(bar["trade_date"]) <= as_of_date]
            for case_id, bars in daily_by_case.items()
        }
        sigs_by_case = {
            case_id: [signal for signal in signals if str(signal["trade_date"]) <= as_of_date]
            for case_id, signals in sigs_by_case.items()
        }
        live_decisions = [
            decision for decision in live_decisions if str(decision["decision_date"]) <= as_of_date
        ]

    series_by_case: dict[str, list[dict[str, Any]]] = {}
    latest_rows: list[dict[str, Any]] = []
    wakeup_alerts: list[dict[str, Any]] = []

    for case_id, case in sorted(cases.items()):
        state = state_by_case[case_id]
        series = evaluate_lifecycle_series(
            case_id=case_id,
            tempo_bucket=str(state["tempo_bucket"]),
            daily_bars=daily_by_case[case_id],
            tech_signals=sigs_by_case[case_id],
            cohort_bars_by_case=_cohort_map_for_case(case_id, cases, daily_by_case),
            lifecycle_state=str(state["lifecycle_state"]),
            config=cfg,
            as_of_date=as_of_date,
        )
        series_by_case[case_id] = series
        if not series:
            continue
        last = series[-1]
        role = str(case["role"])
        role_cn = (
            "核心正例"
            if role == "POSITIVE"
            else ("同题材助攻" if role == "SYMPATHY_POSITIVE" else "同期反例")
        )
        tempo_bucket = str(state["tempo_bucket"])
        lifecycle_state = str(state["lifecycle_state"])
        item = {
            "case_id": case_id,
            "pair_id": case["pair_id"],
            "code": case["code"],
            "name": case["name"],
            "role": role,
            "role_cn": role_cn,
            "tempo_bucket": tempo_bucket,
            "tempo_cn": TEMPO_CN[tempo_bucket],
            "lifecycle_state": lifecycle_state,
            "lifecycle_state_cn": STATE_CN[lifecycle_state],
            "wave_number": state["wave_number"],
            "parent_wave_id": state["parent_wave_id"],
            "as_of_date": last["trade_date"],
            "hfq_close": last["hfq_close"],
            "peak_date": last["peak_date"],
            "peak_close": last["peak_close"],
            "days_since_peak": last["days_since_peak"],
            "dd_from_peak": last["dd_from_peak"],
            "giveback_ratio": last["giveback_ratio"],
            "rs20_hs300": last["rs20_hs300"],
            "vol_vs_climax": last["vol_vs_climax"],
            "ebb_severity": last["ebb_severity"],
            "ebb_severity_cn": last["ebb_severity_cn"],
            "profiles": last["profiles"],
            "wave2_radar": last["wave2_radar"],
        }
        latest_rows.append(item)
        if last["wave2_radar"]["alert"] or last["wave2_radar"]["raw_signal"]:
            wakeup_alerts.append(
                {
                    "case_id": case_id,
                    "pair_id": case["pair_id"],
                    "code": case["code"],
                    "name": case["name"],
                    "trade_date": last["trade_date"],
                    "lifecycle_state": lifecycle_state,
                    "lifecycle_state_cn": STATE_CN[lifecycle_state],
                    "alert": last["wave2_radar"]["alert"],
                    "raw_signal": last["wave2_radar"]["raw_signal"],
                    "status": last["wave2_radar"]["status"],
                    "reasons": last["wave2_radar"]["reasons"],
                }
            )

    scoreboard = compute_profile_scoreboard(
        cases=cases,
        daily_by_case=daily_by_case,
        series_by_case=series_by_case,
        live_decisions=live_decisions,
        breakout_dates=breakout_dates,
        config=cfg,
    )
    blind_sample = sample_archived_for_review(db_path, n=3, seed=sample_seed, config=cfg)

    daily_compact: dict[str, list[dict[str, Any]]] = {}
    for case_id, series in series_by_case.items():
        daily_compact[case_id] = [
            {
                "trade_date": row["trade_date"],
                "dd_from_peak": row["dd_from_peak"],
                "days_since_peak": row["days_since_peak"],
                "ebb_severity": row["ebb_severity"],
                "ebb_severity_cn": row["ebb_severity_cn"],
                "s_act": row["profiles"]["SENSITIVE"]["action_cn"],
                "b_act": row["profiles"]["BALANCED"]["action_cn"],
                "c_act": row["profiles"]["CONSERVATIVE"]["action_cn"],
                "b_reasons": row["profiles"]["BALANCED"]["reasons"],
                "w2_alert": row["wave2_radar"]["alert"],
                "w2_raw": row["wave2_radar"]["raw_signal"],
                "w2_reasons": row["wave2_radar"]["reasons"],
            }
            for row in series
        ]

    formatted_decisions: list[dict[str, Any]] = []
    for decision in live_decisions:
        eval_t20 = json.loads(decision["eval_t20_json"]) if decision["eval_t20_json"] else None
        eval_t60 = json.loads(decision["eval_t60_json"]) if decision["eval_t60_json"] else None
        if as_of_date is not None:
            if eval_t20 is not None and str(eval_t20.get("eval_date", "9999")) > as_of_date:
                eval_t20 = None
            if eval_t60 is not None and str(eval_t60.get("eval_date", "9999")) > as_of_date:
                eval_t60 = None
        case_id = str(decision["case_id"])
        formatted_decisions.append(
            {
                "decision_id": decision["decision_id"],
                "case_id": case_id,
                "name": cases[case_id]["name"] if case_id in cases else case_id,
                "decision_date": decision["decision_date"],
                "from_state_cn": STATE_CN.get(
                    str(decision["from_state"]), str(decision["from_state"])
                ),
                "to_state_cn": STATE_CN.get(str(decision["to_state"]), str(decision["to_state"])),
                "human_reason": decision["human_reason"],
                "eval_t20": eval_t20,
                "eval_t60": eval_t60,
            }
        )

    latest_date = max((str(row["as_of_date"]) for row in latest_rows), default="UNKNOWN")
    return {
        "schema": "idea012.lifecycle-summary@0.1",
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "param_status": "V1_CANDIDATE_UNCALIBRATED",
        "human_decision_required": True,
        "latest_date": latest_date,
        "total_cases": len(latest_rows),
        "cases": latest_rows,
        "wakeup_alerts": wakeup_alerts,
        "profile_scoreboard": scoreboard,
        "blind_review_sample": blind_sample,
        "live_decisions": formatted_decisions,
        "daily_compact": daily_compact,
    }


def render_lifecycle_monitor_markdown(summary: Mapping[str, Any]) -> str:
    """Render the all-Chinese lifecycle monitoring, scoreboard, and sampling report."""

    def _fp(value: float | None) -> str:
        return "—" if value is None else f"{value * 100:+.1f}%"

    def _fr(value: float | None) -> str:
        return "—" if value is None else f"{value * 100:.0f}%"

    lines = [
        f"# IDEA-012 生命周期与退潮退出监测报告（截至 {summary['latest_date']}）",
        "",
        "> **治理声明**：`status=PROPOSED` · `authority=False` · `investment_value=UNKNOWN` · "
        "`param_status=V1_CANDIDATE_UNCALIBRATED` · `human_decision_required=True`。"
        "三档灵敏度方案并行输出辅助建议，所有降频、归档、重启与废弃切换均须人工最终决策。",
        "",
        "## 一、12 案例三档退潮监测全表",
        "",
        "| 梯队/配对 | 案例 | 角色 | 节奏分档 | 当前状态 | 峰值日 / 距峰天数 | "
        "峰值回撤 | 敏锐预警档 | 标准均衡档 | 耐心确认档 | 退潮烈度 |",
        "|---|---|---|---|---|---:|---:|---|---|---|---|",
    ]
    for case in summary["cases"]:
        profiles = case["profiles"]
        lines.append(
            f"| {case['pair_id']} | {case['code']} {case['name']} | {case['role_cn']} | "
            f"{case['tempo_cn']} | {case['lifecycle_state_cn']} | "
            f"{case['peak_date']} ({case['days_since_peak']}日) | "
            f"{_fp(case['dd_from_peak'])} | "
            f"{profiles['SENSITIVE']['action_cn']} | "
            f"{profiles['BALANCED']['action_cn']} | "
            f"{profiles['CONSERVATIVE']['action_cn']} | "
            f"**{case['ebb_severity_cn']}** |"
        )

    pair_cases = [case for case in summary["cases"] if case["pair_id"] == "PAIR-01"]
    lines.extend(
        [
            "",
            "## 二、重点梯队点评：`PAIR-01` 国产算力替代（延展至 `2026-12-21` 三档分化）",
            "",
        ]
    )
    for case in pair_cases:
        profiles = case["profiles"]
        balanced_why = (
            "；".join(profiles["BALANCED"]["reasons"])
            if profiles["BALANCED"]["reasons"]
            else "尚无退潮触发"
        )
        sensitive_why = (
            "；".join(profiles["SENSITIVE"]["reasons"])
            if profiles["SENSITIVE"]["reasons"]
            else "尚无退潮触发"
        )
        lines.append(
            f"- **{case['name']}（{case['code']}·{case['role_cn']}）**："
            f"截至 `{case['as_of_date']}` 较峰值回撤 **{_fp(case['dd_from_peak'])}**"
            f"（距峰 {case['days_since_peak']} 日）→ 烈度 **{case['ebb_severity_cn']}**。"
            f"三档建议：敏锐档【{profiles['SENSITIVE']['action_cn']}】 / "
            f"标准档【{profiles['BALANCED']['action_cn']}】 / "
            f"耐心档【{profiles['CONSERVATIVE']['action_cn']}】。"
            f"标准档依据：{balanced_why}（敏锐档补充：{sensitive_why}）。"
        )

    lines.extend(["", "## 三、全量自动「二波唤醒雷达」扫描结果", ""])
    alerts = summary.get("wakeup_alerts") or []
    active_alerts = [alert for alert in alerts if alert["alert"]]
    raw_only = [alert for alert in alerts if alert["raw_signal"] and not alert["alert"]]
    if active_alerts:
        for alert in active_alerts:
            lines.append(
                f"- **唤醒提醒**：{alert['code']} {alert['name']}"
                f"（当前：{alert['lifecycle_state_cn']}，日期 `{alert['trade_date']}`）"
                f"— {'；'.join(alert['reasons'])}"
            )
    else:
        lines.append(
            "- 当前已归档/降频池中**暂无触发二波唤醒提醒的标的**（彻底废弃标的自动排除扫描）。"
        )
    if raw_only:
        lines.append("")
        lines.append("（附：以下处于日频跟踪状态的标的当日亦满足二波三条件结构，供观察：）")
        for alert in raw_only:
            lines.append(
                f"- {alert['code']} {alert['name']}（{alert['lifecycle_state_cn']}）："
                f"{'；'.join(alert['reasons'])}"
            )

    scoreboard = summary["profile_scoreboard"]
    lines.extend(
        [
            "",
            f"## 四、三档方案历史回测记分牌（`{scoreboard['sample_scope']}`）",
            "",
            f"> **权重诚实声明**：`{scoreboard['suggested_weight_note']}` — "
            f"{scoreboard['suggested_weight_note_cn']}。",
            "",
            "| 方案档位 | 触发案例数 | 降频 / 归档次数 | 首次预警距真峰均距(日) | "
            "T+20 有效退出率 / 漏二波率 | T+60 有效退出率 / 漏二波率 | "
            "未退死扛深套(T+60) |",
            "|---|---:|---:|---:|---|---|---:|",
        ]
    )
    for profile in scoreboard["profiles"]:
        lag = (
            "—"
            if profile["avg_days_from_true_peak"] is None
            else f"{profile['avg_days_from_true_peak']:+.1f}"
        )
        t20 = profile["t20"]
        t60 = profile["t60"]
        lines.append(
            f"| {profile['profile_cn']} | "
            f"{profile['cases_triggered']}/{summary['total_cases']} | "
            f"{profile['cooldown_triggers']} / {profile['archive_triggers']} | "
            f"{lag} | "
            f"{_fr(t20['good_exit_rate'])} / {_fr(t20['missed_wave2_rate'])} "
            f"(n={t20['evaluated']}) | "
            f"{_fr(t60['good_exit_rate'])} / {_fr(t60['missed_wave2_rate'])} "
            f"(n={t60['evaluated']}) | {t60['STUBBORN_HOLD']} |"
        )

    lines.extend(["", "## 五、随机盲抽回访队列（固定随机种子可复现）", ""])
    sample = summary.get("blind_review_sample") or []
    if sample:
        lines.append(
            "| 案例 | 来源类型 | 当前状态 | 盲看截止日 (`as_of_date`) | 已过交易日 | 是否满 T+60 |"
        )
        lines.append("|---|---|---|---|---:|---|")
        for item in sample:
            lines.append(
                f"| {item['code']} {item['name']} ({item['case_id']}) | "
                f"{item['source_type_cn']} | {item['lifecycle_state_cn']} | "
                f"`{item['blind_as_of_date']}` | "
                f"{item['days_elapsed_since_decision']} | "
                f"{'已满 T+60' if item['t60_ready'] else '观察中'} |"
            )
    else:
        lines.append("- 暂无可抽样归档案例。")

    lines.extend(
        [
            "",
            "## 六、人工决策台账与操作命令",
            "",
            f"- 当前已记录人工状态决策：**{len(summary.get('live_decisions') or [])}** 笔"
            "（只追加审计表 `case_lifecycle_decisions`，永不篡改决策当刻快照）。",
            "- 人工记录决策命令示例：`python scripts/manage_lifecycle.py --case CASE-001 "
            "--action COOLDOWN_WEEKLY --date 2026-12-21 --reason "
            '"华胜天成跌破20日线且回撤超25%，降频周观"`',
            "- 随机盲抽命令示例：`python scripts/manage_lifecycle.py --random-sample 3 "
            "--seed 20261221`",
            "",
        ]
    )
    return "\n".join(lines)
