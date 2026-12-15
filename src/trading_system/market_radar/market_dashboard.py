"""Market environment dashboard engine (PROPOSED; offline, deterministic).

All thresholds come from the bundled ``configs/market_v1_default.json`` and
``configs/market_v1_1_tuned.json``; nothing here is calibrated or an
investment rule. Every output is PROPOSED with authority=False and
investment_value=UNKNOWN.
"""

from __future__ import annotations

import bisect
import json
import math
import statistics
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal

from trading_system.market_radar.market_engine import (
    BreadthSnapshot,
    Idea007Config,
    Metric,
)

STATUS = "PROPOSED"
AUTHORITY = False
INVESTMENT_VALUE = "UNKNOWN"
PARAM_STATUS = "V1_1_CANDIDATE_UNCALIBRATED"
SURVIVOR_LABEL = "TDX_SURVIVOR_SNAPSHOT_2021_2026"
_CONFIG_DIR = Path(__file__).resolve().parent / "configs"


def load_market_config(
    profile: Literal["v1_default", "v1_1_tuned"] = "v1_1_tuned",
) -> dict[str, Any]:
    """Load a bundled market-radar config profile (PROPOSED, uncalibrated)."""
    if profile not in ("v1_default", "v1_1_tuned"):
        raise ValueError(f"unsupported market config profile: {profile!r}")
    path = _CONFIG_DIR / f"market_{profile}.json"
    raw: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"market config {path.name} must be a JSON object")
    return {str(key): value for key, value in raw.items()}


@dataclass(frozen=True)
class BarRow:
    trade_date: date
    close: float | None
    amount: float | None = None


def _valid_close(value: float | None) -> bool:
    return value is not None and math.isfinite(value) and value > 0


def _valid_amount(value: float | None) -> bool:
    return value is not None and math.isfinite(value) and value >= 0


class Series:
    """Sorted price/amount series with O(1) date lookup."""

    def __init__(self, code: str, bars: Sequence[BarRow]) -> None:
        ordered = tuple(sorted(bars, key=lambda bar: bar.trade_date))
        dates = tuple(bar.trade_date for bar in ordered)
        if len(set(dates)) != len(dates):
            raise ValueError(f"duplicate dates in series {code}")
        self.code = code
        self.bars = ordered
        self.dates = dates
        self.closes = tuple(bar.close for bar in ordered)
        self.amounts = tuple(bar.amount for bar in ordered)
        self._index = {d: i for i, d in enumerate(dates)}

    def index_of(self, t: date) -> int | None:
        return self._index.get(t)

    def close_at(self, t: date) -> float | None:
        i = self._index.get(t)
        return None if i is None else self.closes[i]

    def amount_at(self, t: date) -> float | None:
        i = self._index.get(t)
        return None if i is None else self.amounts[i]


# ---------------------------------------------------------------------------
# Indicators
# ---------------------------------------------------------------------------
def ret_at(series: Series, i: int | None, w: int) -> float | None:
    if i is None or i < w or i >= len(series.bars):
        return None
    p0, p1 = series.closes[i - w], series.closes[i]
    if not _valid_close(p0) or not _valid_close(p1):
        return None
    return p1 / p0 - 1.0  # type: ignore[operator]


def ma_at(series: Series, i: int | None, w: int) -> float | None:
    if i is None or i < w - 1 or i >= len(series.bars):
        return None
    window = series.closes[i - w + 1 : i + 1]
    if any(not _valid_close(c) for c in window):
        return None
    return sum(window) / w  # type: ignore[arg-type]


def amount_mean(series: Series, i: int | None, w: int) -> float | None:
    if i is None or i < w - 1 or i >= len(series.bars):
        return None
    window = series.amounts[i - w + 1 : i + 1]
    if any(not _valid_amount(a) for a in window):
        return None
    return sum(window) / w  # type: ignore[arg-type]


def amount_rel_5_20(series: Series, i: int | None) -> dict[str, Any] | None:
    if i is None or i < 24 or i >= len(series.bars):
        return None
    recent = series.amounts[i - 4 : i + 1]
    base = series.amounts[i - 24 : i - 4]
    if any(not _valid_amount(a) for a in recent + base):
        return None
    recent_mean = sum(recent) / 5.0  # type: ignore[arg-type]
    base_mean = sum(base) / 20.0  # type: ignore[arg-type]
    if base_mean <= 0:
        return None
    return {
        "ratio": recent_mean / base_mean,
        "recent_mean": recent_mean,
        "base_mean": base_mean,
        "recent_dates": [series.dates[j].isoformat() for j in range(i - 4, i + 1)],
        "base_dates": [series.dates[j].isoformat() for j in range(i - 24, i - 4)],
    }


def relative_return(ret_a: float | None, ret_b: float | None) -> float | None:
    if ret_a is None or ret_b is None:
        return None
    denom = 1.0 + ret_b
    if denom <= 0:
        return None
    return (1.0 + ret_a) / denom - 1.0


# ---------------------------------------------------------------------------
# Weekly direction, annual line, defense ladder, breakdown
# ---------------------------------------------------------------------------
def weekly_closes(
    series: Series, calendar: Sequence[date] | None = None
) -> list[tuple[date, float]]:
    """Completed-week closes: last trading day of each ISO week in ``calendar``."""
    cal = list(calendar) if calendar is not None else list(series.dates)
    weeks: dict[tuple[int, int], list[date]] = defaultdict(list)
    for day in cal:
        iso = day.isocalendar()
        weeks[(iso[0], iso[1])].append(day)
    out: list[tuple[date, float]] = []
    for key in sorted(weeks):
        last_day = max(weeks[key])
        close = series.close_at(last_day)
        if _valid_close(close):
            out.append((last_day, close))  # type: ignore[arg-type]
    return out


def weekly_state(
    series: Series,
    t: date,
    config: Mapping[str, Any],
    calendar: Sequence[date] | None = None,
) -> dict[str, Any]:
    weeks_n = int(config["trend"]["weekly_ma_weeks"])
    weekly = weekly_closes(series, calendar)
    week_dates = [item[0] for item in weekly]
    idx = bisect.bisect_right(week_dates, t) - 1
    if idx < 0:
        return {
            "weekly_close": None,
            "weekly_ma": None,
            "weekly_bull": None,
            "completed_week_date": None,
            "weeks_available": 0,
            "weeks_required": weeks_n,
        }
    weekly_close = weekly[idx][1]
    weeks_available = idx + 1
    weekly_ma = None
    if weeks_available >= weeks_n:
        window = weekly[idx - weeks_n + 1 : idx + 1]
        weekly_ma = sum(c for _, c in window) / weeks_n
    weekly_bull = weekly_close > weekly_ma if weekly_ma is not None and weekly_ma > 0 else None
    return {
        "weekly_close": weekly_close,
        "weekly_ma": weekly_ma,
        "weekly_bull": weekly_bull,
        "completed_week_date": weekly[idx][0].isoformat(),
        "weeks_available": weeks_available,
        "weeks_required": weeks_n,
    }


def trend_state(
    series: Series,
    t: date,
    config: Mapping[str, Any],
    calendar: Sequence[date] | None = None,
) -> dict[str, Any]:
    weekly = weekly_state(series, t, config, calendar)
    i = series.index_of(t)
    ma250 = ma_at(series, i, int(config["trend"]["ma250_window"]))
    close = series.close_at(t)
    above_ma250 = (
        close > ma250
        if close is not None and ma250 is not None and _valid_close(close) and _valid_close(ma250)
        else None
    )
    if weekly["weekly_bull"] is None or above_ma250 is None:
        state = "UNKNOWN"
    elif weekly["weekly_bull"] and above_ma250:
        state = "BULL_BIAS"
    elif not weekly["weekly_bull"] and not above_ma250:
        state = "BEAR_BIAS"
    else:
        state = "MIXED"
    return {
        "state": state,
        "weekly": weekly,
        "ma250": ma250,
        "above_ma250": above_ma250,
        "close": close,
    }


def defense_ladder(series: Series, t: date, config: Mapping[str, Any]) -> dict[str, Any]:
    windows = [int(w) for w in config["trend"]["ladder_windows"]]
    i = series.index_of(t)
    close = series.close_at(t)
    mas = {w: ma_at(series, i, w) for w in windows}
    if not _valid_close(close) or any(
        not _valid_close(mas[w]) for w in (5, 10, 20, 60) if w in mas
    ):
        return {
            "layer": "UNKNOWN",
            "close": close,
            "mas": {str(k): v for k, v in mas.items()},
            "distance_to_ma20": None,
            "alignment": "UNKNOWN",
            "ma_spread": None,
            "ma_convergence": None,
        }
    ma5, ma10, ma20, ma60 = mas[5], mas[10], mas[20], mas[60]
    if close > ma5:  # type: ignore[operator]
        layer = "ABOVE_MA5"
    elif close > ma10:  # type: ignore[operator]
        layer = "MA5_MA10"
    elif close > ma20:  # type: ignore[operator]
        layer = "MA10_MA20"
    elif close > ma60:  # type: ignore[operator]
        layer = "MA20_MA60"
    else:
        layer = "BELOW_MA60"
    if ma5 > ma10 > ma20 > ma60:  # type: ignore[operator]
        alignment = "BULL_ALIGNMENT"
    elif ma5 < ma10 < ma20 < ma60:  # type: ignore[operator]
        alignment = "BEAR_ALIGNMENT"
    else:
        alignment = "MIXED"
    values = [ma5, ma10, ma20, ma60]
    assert all(v is not None and v > 0 for v in values)
    ma_spread = (max(values) - min(values)) / ma20  # type: ignore[operator,type-var]
    return {
        "layer": layer,
        "close": close,
        "mas": {str(k): v for k, v in mas.items()},
        "distance_to_ma20": close / ma20 - 1.0,  # type: ignore[operator]
        "alignment": alignment,
        "ma_spread": ma_spread,
        "ma_convergence": ma_spread < float(config["trend"]["ma_spread_threshold"]),
    }


def breakdown_states(series: Series, config: Mapping[str, Any]) -> dict[date, dict[str, Any]]:
    """Causal BREAKDOWN_ALERT -> RECOVERED / CONFIRMED state machine."""
    cfg = config["breakdown"]
    thresholds = cfg["drop_thresholds"]
    threshold = thresholds.get(series.code)
    out: dict[date, dict[str, Any]] = {
        d: {
            "state": "NONE",
            "alert_date": None,
            "recovery_date": None,
            "confirmed_date": None,
        }
        for d in series.dates
    }
    if threshold is None:
        return out
    volume_ratio = float(cfg["volume_ratio"])
    recovery_volume_ratio = float(cfg["recovery_volume_ratio"])
    recovery_days = int(cfg["recovery_days"])
    recovery_window = int(cfg["recovery_window"])
    tracking = False
    alert_i: int | None = None
    standback_i: int | None = None
    recovery_streak = 0
    for i in range(1, len(series.bars)):
        t = series.dates[i]
        close = series.closes[i]
        if close is None or not _valid_close(close):
            continue
        r = ret_at(series, i, 1)
        ma20 = ma_at(series, i, 20)
        prev20 = amount_mean(series, i - 1, 20)
        amount = series.amounts[i]
        if not tracking:
            if (
                r is not None
                and ma20 is not None
                and prev20 is not None
                and amount is not None
                and _valid_amount(amount)
                and r <= threshold
                and amount >= volume_ratio * prev20
                and close < ma20
            ):
                tracking = True
                alert_i = i
                standback_i = None
                recovery_streak = 0
                out[t] = {
                    "state": "ALERT",
                    "alert_date": t.isoformat(),
                    "recovery_date": None,
                    "confirmed_date": None,
                }
            continue
        assert alert_i is not None
        days_since = i - alert_i
        recovered = False
        if standback_i is not None:
            if ma20 is not None and close > ma20:
                recovery_streak += 1
                if recovery_streak >= recovery_days:
                    out[t] = {
                        "state": "RECOVERED",
                        "alert_date": series.dates[alert_i].isoformat(),
                        "recovery_date": t.isoformat(),
                        "confirmed_date": None,
                    }
                    tracking = False
                    recovered = True
            else:
                standback_i = None
                recovery_streak = 0
        if recovered:
            continue
        if standback_i is None:
            if (
                ma20 is not None
                and close > ma20
                and prev20 is not None
                and amount is not None
                and _valid_amount(amount)
                and amount >= recovery_volume_ratio * prev20
            ):
                standback_i = i
                recovery_streak = 1
        if days_since >= recovery_window:
            out[t] = {
                "state": "CONFIRMED",
                "alert_date": series.dates[alert_i].isoformat(),
                "recovery_date": None,
                "confirmed_date": t.isoformat(),
            }
            tracking = False
        else:
            out[t] = {
                "state": "ALERT",
                "alert_date": series.dates[alert_i].isoformat(),
                "recovery_date": None,
                "confirmed_date": None,
            }
    return out


# ---------------------------------------------------------------------------
# Three lights
# ---------------------------------------------------------------------------
def evaluate_volume_light(
    amount_series: Series,
    price_series: Series,
    t: date,
    config: Mapping[str, Any],
) -> dict[str, Any]:
    w = config["windows"]
    short = int(w["short"])
    mid = int(w["mid"])
    lookback = int(w["amount_high_lookback"])
    cfg = config["volume_light"]
    i_amt = amount_series.index_of(t)
    detail = amount_rel_5_20(amount_series, i_amt)
    amount_rel = detail["ratio"] if detail else None
    mean5 = amount_mean(amount_series, i_amt, short)
    max5 = None
    ground = None
    # V1.1 renamed the key to ground_volume_peak_ratio; keep the old key as a
    # fallback so v1_default.json remains fully backward compatible.
    peak_ratio = float(cfg.get("ground_volume_peak_ratio", cfg.get("ground_volume_ratio", 0.35)))
    if i_amt is not None and i_amt + 1 >= lookback:
        means = []
        for j in range(i_amt - lookback + 1, i_amt + 1):
            m = amount_mean(amount_series, j, short)
            if m is not None:
                means.append(m)
        if means:
            max5 = max(means)
            if mean5 is not None and max5 > 0:
                ground = mean5 <= peak_ratio * max5
    amount_t = amount_series.amounts[i_amt] if i_amt is not None else None
    ma20_amount = amount_mean(amount_series, i_amt, mid)
    i_price = price_series.index_of(t)
    price_ret = ret_at(price_series, i_price, 1)
    climax = None
    if (
        amount_t is not None
        and _valid_amount(amount_t)
        and ma20_amount is not None
        and ma20_amount > 0
        and price_ret is not None
    ):
        climax = amount_t >= float(cfg["climax_volume_ratio"]) * ma20_amount and price_ret < float(
            cfg["climax_return_max"]
        )
    if amount_rel is None:
        light = "UNKNOWN"
    elif amount_rel >= float(cfg["amount_rel_green"]):
        light = "GREEN"
    elif amount_rel < float(cfg["amount_rel_red"]):
        light = "RED"
    else:
        light = "YELLOW"
    return {
        "light": light,
        "amount_rel": amount_rel,
        "mean5_amount": mean5,
        "max5_120_amount": max5,
        "ground_volume": ground,
        "climax_stagnation": climax,
        "amount": amount_t,
        "ma20_amount": ma20_amount,
        "price_daily_return": price_ret,
        "amount_rel_detail": detail,
    }


def _ret5_by_industry(industries: Mapping[str, Series], t: date) -> dict[str, float]:
    out: dict[str, float] = {}
    for code, series in industries.items():
        i = series.index_of(t)
        r = ret_at(series, i, 5)
        if r is not None:
            out[code] = r
    return out


def evaluate_leadership_light(
    industries: Mapping[str, Series],
    t: date,
    prev_t: date | None,
    config: Mapping[str, Any],
) -> dict[str, Any]:
    cfg = config["leadership_light"]
    top_n = int(cfg["top_n"])
    min_count = int(cfg["min_industries"])
    ret5 = _ret5_by_industry(industries, t)
    if len(ret5) < min_count:
        return {
            "light": "UNKNOWN",
            "top5": [],
            "top5_prev": [],
            "top5_stay": None,
            "top5_spread": None,
            "median_ret5": None,
            "industry_count": len(ret5),
            "reason": "insufficient industry RET5 coverage",
        }
    ranked = sorted(ret5.items(), key=lambda kv: (-kv[1], kv[0]))
    top5 = [code for code, _ in ranked[:top_n]]
    top5_mean = sum(value for _, value in ranked[:top_n]) / top_n
    median_ret5 = statistics.median(ret5.values())
    spread = top5_mean - median_ret5
    stay = None
    top5_prev: list[str] = []
    if prev_t is not None:
        prev_ret5 = _ret5_by_industry(industries, prev_t)
        if len(prev_ret5) >= min_count:
            prev_ranked = sorted(prev_ret5.items(), key=lambda kv: (-kv[1], kv[0]))
            top5_prev = [code for code, _ in prev_ranked[:top_n]]
            stay = len(set(top5) & set(top5_prev)) / top_n
    if stay is None:
        light = "UNKNOWN"
    elif stay >= float(cfg["green_stay"]) and spread >= float(cfg["green_spread"]):
        light = "GREEN"
    elif stay < float(cfg["red_stay"]) or spread < float(cfg["red_spread"]):
        light = "RED"
    else:
        light = "YELLOW"
    return {
        "light": light,
        "top5": top5,
        "top5_prev": top5_prev,
        "top5_stay": stay,
        "top5_spread": spread,
        "median_ret5": median_ret5,
        "industry_count": len(ret5),
        "top5_mean_ret5": top5_mean,
    }


def evaluate_profit_light(
    breadth_day: Mapping[str, Any] | None, config: Mapping[str, Any]
) -> dict[str, Any]:
    cfg = config["profit_light"]
    if breadth_day is None:
        above = premium = median_ret = decline_ratio = None
    else:
        above = breadth_day.get("above_ma20")
        premium = breadth_day.get("next_day_premium")
        median_ret = breadth_day.get("median_return")
        decline_ratio = breadth_day.get("decline_ratio")
    nuclear = premium is not None and premium <= float(cfg["next_day_premium_nuclear"])
    if above is None:
        light = "UNKNOWN"
    elif above < float(cfg["above_ma20_red"]) or nuclear:
        light = "RED"
    elif above >= float(cfg["above_ma20_green"]) and not nuclear:
        light = "GREEN"
    else:
        light = "YELLOW"
    return {
        "light": light,
        "above_ma20": above,
        "next_day_premium": premium,
        "median_return": median_ret,
        "decline_ratio": decline_ratio,
        "nuclear_button_risk": nuclear,
        "survivorship_label": SURVIVOR_LABEL,
    }


def aggregate_tradability(
    lights: Mapping[str, str], nuclear: bool, config: Mapping[str, Any]
) -> dict[str, Any]:
    rule = config["tradability"]
    green = sum(1 for value in lights.values() if value == "GREEN")
    red = sum(1 for value in lights.values() if value == "RED")
    unknown = sum(1 for value in lights.values() if value == "UNKNOWN")
    if red >= int(rule["defensive_min_red"]) or (bool(rule["defensive_on_nuclear"]) and nuclear):
        rating = "DEFENSIVE"
    elif (
        green >= int(rule["active_min_green"])
        and red <= int(rule["active_max_red"])
        and unknown <= int(rule["active_max_unknown"])
    ):
        rating = "ACTIVE"
    else:
        rating = "NEUTRAL"
    return {
        "rating": rating,
        "green": green,
        "red": red,
        "unknown": unknown,
        "nuclear_button_risk": nuclear,
    }


# ---------------------------------------------------------------------------
# Style and finance siphon
# ---------------------------------------------------------------------------
def evaluate_style(
    series: Mapping[str, Series],
    t: date,
    amount_rel: float | None,
    decline_ratio: float | None,
    config: Mapping[str, Any],
) -> dict[str, Any]:
    cfg = config["style"]
    window = int(cfg["rs_window"])
    threshold = float(cfg["rs_threshold"])
    ret20: dict[str, float | None] = {}
    for code, s in series.items():
        ret20[code] = ret_at(s, s.index_of(t), window)

    def rr(a_code: str, b_code: str) -> float | None:
        return relative_return(ret20.get(a_code), ret20.get(b_code))

    size_rs20 = rr(cfg["size_large"], cfg["size_small"])
    size_mid_rs20 = rr(cfg["size_large"], cfg["size_mid"])
    growth_values = [ret20.get(code) for code in cfg["growth"]]
    defensive_values = [ret20.get(code) for code in cfg["defensive"]]
    growth_mean = (
        sum(growth_values) / len(growth_values)  # type: ignore[arg-type]
        if growth_values and all(v is not None for v in growth_values)
        else None
    )
    defensive_mean = (
        sum(defensive_values) / len(defensive_values)  # type: ignore[arg-type]
        if defensive_values and all(v is not None for v in defensive_values)
        else None
    )
    growth_vs_defensive = relative_return(growth_mean, defensive_mean)
    pairwise = {f"{g}_vs_{d}": rr(g, d) for g in cfg["growth"] for d in cfg["defensive"]}
    if size_rs20 is None:
        size_bias = "UNKNOWN"
    elif size_rs20 > threshold:
        size_bias = "LARGE"
    elif size_rs20 < -threshold:
        size_bias = "SMALL"
    else:
        size_bias = "BALANCED"
    if growth_vs_defensive is None:
        style_bias = "UNKNOWN"
    elif growth_vs_defensive > threshold:
        style_bias = "GROWTH"
    elif growth_vs_defensive < -threshold:
        style_bias = "DEFENSIVE"
    else:
        style_bias = "BALANCED"
    finance_3d: dict[str, float | None] = {}
    for code in cfg["finance"]:
        finance_series = series.get(code)
        finance_3d[code] = (
            ret_at(finance_series, finance_series.index_of(t), 3)
            if finance_series is not None
            else None
        )
    finance_hot = any(
        value is not None and value >= float(cfg["finance_3d_threshold"])
        for value in finance_3d.values()
    )
    siphon = bool(
        finance_hot
        and amount_rel is not None
        and amount_rel < float(cfg["siphon_amount_rel_max"])
        and decline_ratio is not None
        and decline_ratio >= float(cfg["siphon_decline_ratio_min"])
    )
    return {
        "size_rs20": size_rs20,
        "size_mid_rs20": size_mid_rs20,
        "growth_vs_defensive": growth_vs_defensive,
        "pairwise": pairwise,
        "growth_mean_ret20": growth_mean,
        "defensive_mean_ret20": defensive_mean,
        "size_bias": size_bias,
        "style_bias": style_bias,
        "finance_3d": finance_3d,
        "finance_hot": finance_hot,
        "finance_siphon_warning": siphon,
        "conditions": {
            "amount_rel": amount_rel,
            "amount_rel_max": float(cfg["siphon_amount_rel_max"]),
            "decline_ratio": decline_ratio,
            "decline_ratio_min": float(cfg["siphon_decline_ratio_min"]),
            "finance_3d_threshold": float(cfg["finance_3d_threshold"]),
        },
    }


# ---------------------------------------------------------------------------
# Bottom-engine breadth bridge
# ---------------------------------------------------------------------------
def unknown_breadth_snapshot(t: date, reason: str = "NO_TDX_BREADTH_FOR_DATE") -> BreadthSnapshot:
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


def build_breadth_snapshot(
    t: date,
    breadth_day: Mapping[str, Any] | None,
    engine_config: Idea007Config,
) -> BreadthSnapshot:
    if breadth_day is None:
        return unknown_breadth_snapshot(t)
    universe = int(breadth_day.get("universe_count", 0))
    valid_return = int(breadth_day.get("valid_return_count", 0))
    valid_ma20 = int(breadth_day.get("valid_ma20_count", 0))
    up = int(breadth_day.get("up_count", 0))
    down = int(breadth_day.get("down_count", 0))
    above = int(breadth_day.get("above_ma20_count", 0))
    coverage_return = valid_return / universe if universe > 0 else None
    coverage_ma20 = valid_ma20 / universe if universe > 0 else None
    min_cov = engine_config.min_coverage

    def _gate(value: float | None, coverage: float | None, metric_id: str, n_valid: int) -> Metric:
        detail = {
            "survivorship": SURVIVOR_LABEL,
            "n_valid": n_valid,
            "n_universe": universe,
        }
        if value is None:
            return Metric(metric_id, None, "UNDEFINED", "zero valid observations", coverage, detail)
        if coverage is not None and coverage < min_cov:
            return Metric(
                metric_id,
                None,
                "UNKNOWN",
                f"coverage {coverage:.4f} < min_coverage {min_cov:.4f}",
                coverage,
                detail,
            )
        return Metric(metric_id, value, "COMPUTED", coverage=coverage, detail=detail)

    above_value = above / valid_ma20 if valid_ma20 > 0 else None
    adv_value = up / valid_return if valid_return > 0 else None
    down_value = down / valid_return if valid_return > 0 else None
    above_metric = _gate(above_value, coverage_ma20, "ABOVE_MA20", valid_ma20)
    adv_metric = _gate(adv_value, coverage_return, "ADV_SHARE", valid_return)
    down_metric = _gate(down_value, coverage_return, "DOWN_BREADTH", valid_return)
    statuses = {above_metric.status, adv_metric.status}
    if statuses <= {"COMPUTED"}:
        status = "OK"
    elif "COMPUTED" in statuses:
        status = "PARTIAL"
    else:
        status = "UNKNOWN"
    return BreadthSnapshot(
        as_of=t,
        status=status,
        n_listed=universe,
        n_traded=valid_return,
        n_suspended=0,
        n_no_data=max(0, universe - valid_return),
        n_valid_return=valid_return,
        n_return_eligible=universe,
        n_valid_ma20=valid_ma20,
        n_ma20_eligible=universe,
        coverage_return=coverage_return,
        coverage_ma20=coverage_ma20,
        adv_share=adv_metric,
        above_ma20=above_metric,
        down_breadth=down_metric,
        reason=None,
    )


# ---------------------------------------------------------------------------
# Per-day dashboard record
# ---------------------------------------------------------------------------
def compute_day(
    t: date,
    *,
    series: Mapping[str, Series],
    industries: Mapping[str, Series],
    market_amount: Series,
    breadth_day: Mapping[str, Any] | None,
    config: Mapping[str, Any],
    calendar: Sequence[date],
    breakdown_by_code: Mapping[str, Mapping[date, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    cal = list(calendar)
    idx = bisect.bisect_left(cal, t)
    if idx >= len(cal) or cal[idx] != t:
        raise ValueError(f"date {t.isoformat()} is not in the dashboard calendar")
    lookback = int(config["leadership_light"]["lookback_days"])
    prev_t = cal[idx - lookback] if idx >= lookback else None
    volume = evaluate_volume_light(
        market_amount,
        series[config["data"]["volume_light_price_index"]],
        t,
        config,
    )
    leadership = evaluate_leadership_light(industries, t, prev_t, config)
    profit = evaluate_profit_light(breadth_day, config)
    tradability = aggregate_tradability(
        {
            "volume": volume["light"],
            "leadership": leadership["light"],
            "profit": profit["light"],
        },
        profit["nuclear_button_risk"],
        config,
    )
    style = evaluate_style(
        series,
        t,
        volume["amount_rel"],
        breadth_day.get("decline_ratio") if breadth_day else None,
        config,
    )
    trends: dict[str, Any] = {}
    for code in config["data"]["chart_indices"]:
        s = series.get(code)
        if s is None:
            continue
        trends[code] = {
            "trend": trend_state(s, t, config, calendar=cal),
            "ladder": defense_ladder(s, t, config),
            "breakdown": (
                breakdown_by_code[code].get(t)
                if breakdown_by_code and code in breakdown_by_code
                else None
            ),
        }
    return {
        "date": t.isoformat(),
        "three_lights": {
            "volume": volume,
            "leadership": leadership,
            "profit": profit,
        },
        "tradability": tradability,
        "style": style,
        "trends": trends,
        "breadth": dict(breadth_day) if breadth_day is not None else None,
        "labels": {
            "status": STATUS,
            "authority": AUTHORITY,
            "investment_value": INVESTMENT_VALUE,
            "param_status": str(config.get("param_status", PARAM_STATUS)),
            "tdx_survivorship": SURVIVOR_LABEL,
        },
    }
