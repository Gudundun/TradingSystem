"""Sector mainline radar, top-stagnation and tail-ebb warnings.

Pure, deterministic, offline computation ported from IDEA-006 for the
TradingSystem mainline market-radar module.  All thresholds come from the
bundled JSON configs; the curated stock proxy lists come from
``configs/pilot_proxies.json`` and are always labelled
``CURATED_PROXY_NOT_FULL_PIT``.

Critical PIT rule: the curated proxy list is NEVER fed into
:class:`sector_engine.MembershipBook`.  The engine's breadth metrics
(``ABOVE_MA20`` / ``DIFFUSION5``) therefore remain ``UNKNOWN`` with
``MEMBERSHIP_MISSING``; the proxy breadth/diffusion metrics live in a separate
radar layer and never claim to be full-PIT sector breadth.

Data guardrails preserved from the research audit:

* adjusted (HFQ) prices are required for ETFs and stocks; split-like daily
  drops below -22% are surfaced by :func:`audit_large_daily_drops`;
* block indices (880 series) and HFQ ETF series are computed on separate
  tracks and must never be concatenated into one MA60/RS60 series;
* missing ``amount`` stays ``None`` and yields ``UNKNOWN_*`` / ``MISSING``,
  never a fabricated zero;
* every calculation only uses data up to the evaluation index ``t``.
"""

from __future__ import annotations

import json
import math
import struct
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal, TypedDict, TypeGuard, cast

from trading_system.market_radar import sector_engine as eng

# ---------------------------------------------------------------------------
# Small numeric helpers
# ---------------------------------------------------------------------------


def _valid(value: float | None) -> TypeGuard[float]:
    return value is not None and isinstance(value, (int, float)) and math.isfinite(value)


def _valid_values(values: Sequence[float | None]) -> list[float] | None:
    out: list[float] = []
    for value in values:
        if not _valid(value):
            return None
        out.append(value)
    return out


def _all_valid_mean(values: Sequence[float | None], w: int) -> float | None:
    if len(values) != w:
        return None
    vals = _valid_values(values)
    if vals is None:
        return None
    return sum(vals) / w


def ret(closes: Sequence[float | None], i: int, w: int) -> float | None:
    if w <= 0 or i - w < 0:
        return None
    a, b = closes[i], closes[i - w]
    if not (_valid(a) and _valid(b)) or b == 0:
        return None
    return a / b - 1.0


def ma(closes: Sequence[float | None], i: int, w: int) -> float | None:
    if w <= 0 or i - w + 1 < 0:
        return None
    window = closes[i - w + 1 : i + 1]
    if len(window) != w:
        return None
    values = _valid_values(window)
    if values is None:
        return None
    return sum(values) / w


def dd(closes: Sequence[float | None], i: int, w: int) -> float | None:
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


def amount_rel_5_20(amounts: Sequence[float | None], i: int) -> float | None:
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


def relative_return(
    sector: Sequence[float | None],
    benchmark: Sequence[float | None],
    i: int,
    w: int,
) -> float | None:
    rs = ret(sector, i, w)
    rb = ret(benchmark, i, w)
    if rs is None or rb is None:
        return None
    denominator = 1.0 + rb
    if denominator <= 0:
        return None
    return (1.0 + rs) / denominator - 1.0


def percentile_rank(values: Sequence[float], current: float) -> float:
    """Share of window values <= current (0..1)."""
    if not values:
        return 0.0
    return sum(1 for v in values if v <= current) / len(values)


def audit_large_daily_drops(
    closes: Sequence[float | None],
    dates: Sequence[date],
    threshold: float = -0.22,
) -> list[dict[str, Any]]:
    """Return daily returns below ``threshold`` for a price series.

    Adjusted (HFQ) ETF/stock series and split-free block indices must yield an
    empty list.  Unadjusted TDX ETF/proxy series surface split-like gaps here.
    """
    if len(closes) != len(dates):
        raise ValueError("closes length must equal dates length")
    findings: list[dict[str, Any]] = []
    for i in range(1, len(closes)):
        prev = closes[i - 1]
        cur = closes[i]
        if not (_valid(prev) and _valid(cur)) or prev == 0:
            continue
        change = cur / prev - 1.0
        if change < threshold:
            findings.append(
                {
                    "date": dates[i].isoformat(),
                    "prev_date": dates[i - 1].isoformat(),
                    "return": change,
                    "threshold": threshold,
                }
            )
    return findings


# ---------------------------------------------------------------------------
# Config / data helpers
# ---------------------------------------------------------------------------

SECTOR_CONFIG_PROFILES: tuple[str, str] = ("v1_default", "v1_1_tuned")
_CONFIG_DIR = Path(__file__).resolve().parent / "configs"


def load_json(path: str | Path) -> dict[str, Any]:
    raw: Any = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"JSON object expected in {path}")
    return cast(dict[str, Any], raw)


def load_sector_config(
    profile: Literal["v1_default", "v1_1_tuned"] = "v1_1_tuned",
) -> dict[str, Any]:
    """Load a bundled sector-radar config profile from the package."""
    if profile not in SECTOR_CONFIG_PROFILES:
        raise ValueError(f"unknown sector config profile {profile!r}")
    return load_json(_CONFIG_DIR / f"sector_{profile}.json")


def load_pilot_proxies() -> dict[str, Any]:
    """Load the bundled curated pilot-proxy registry from the package."""
    return load_json(_CONFIG_DIR / "pilot_proxies.json")


def engine_config_from_dict(cfg: Mapping[str, Any]) -> eng.Idea006Config:
    engine = cfg["engine"]
    params: dict[str, Any] = {}
    params.update(engine.get("windows", {}))
    params.update(engine.get("thresholds", {}))
    return eng.Idea006Config(**params)


@dataclass(frozen=True)
class DailySeries:
    code: str
    dates: tuple[date, ...]
    close: tuple[float | None, ...]
    high: tuple[float | None, ...]
    low: tuple[float | None, ...]
    amount: tuple[float | None, ...]


def _date_from_int(day_int: int) -> date | None:
    try:
        return date(day_int // 10000, day_int // 100 % 100, day_int % 100)
    except ValueError:
        return None


def read_tdx_series(path: str | Path, divisor: float = 100.0) -> DailySeries:
    """Read a TDX .day file read-only into aligned tuples."""
    record = struct.Struct("<IIIIIfII")
    p = Path(path)
    raw = p.read_bytes()
    dates: list[date] = []
    closes: list[float | None] = []
    highs: list[float | None] = []
    lows: list[float | None] = []
    amounts: list[float | None] = []
    for offset in range(0, len(raw), record.size):
        values = record.unpack_from(raw, offset)
        d = _date_from_int(int(values[0]))
        if d is None:
            continue
        close_int = int(values[4])
        dates.append(d)
        if close_int <= 0:
            closes.append(None)
            highs.append(None)
            lows.append(None)
            amounts.append(None)
            continue
        closes.append(close_int / divisor)
        highs.append(int(values[2]) / divisor)
        lows.append(int(values[3]) / divisor)
        amount_f = float(values[5])
        amounts.append(amount_f if amount_f >= 0 else None)
    return DailySeries(
        code=p.stem,
        dates=tuple(dates),
        close=tuple(closes),
        high=tuple(highs),
        low=tuple(lows),
        amount=tuple(amounts),
    )


def align_series(
    series: Mapping[date, tuple[float | None, float | None, float | None, float | None]],
    dates: Sequence[date],
) -> tuple[tuple[float | None, ...], ...]:
    closes = tuple(series.get(d, (None, None, None, None))[0] for d in dates)
    highs = tuple(series.get(d, (None, None, None, None))[1] for d in dates)
    lows = tuple(series.get(d, (None, None, None, None))[2] for d in dates)
    amounts = tuple(series.get(d, (None, None, None, None))[3] for d in dates)
    return closes, highs, lows, amounts


# ---------------------------------------------------------------------------
# 1. Mainline vs sideline radar (30 881 level-1 indices)
# ---------------------------------------------------------------------------


def build_radar_daily(
    industries: Mapping[str, Mapping[str, Any]],
    benchmark_closes: Sequence[float | None],
    dates: Sequence[date],
    cfg: Mapping[str, Any],
    start_index: int = 0,
    end_index: int | None = None,
) -> list[dict[str, Any]]:
    """Compute daily 30-industry radar rows for ``[start_index, end_index)``.

    ``industries`` maps code -> ``{"name", "close", "amount"}`` with sequences
    aligned to ``dates``.  Only backward-looking rolling windows are used.
    """
    radar_cfg = cfg["radar"]
    top_n = int(radar_cfg["top_n"])
    window_days = int(radar_cfg["window_days"])
    mainline_days_min = int(radar_cfg["mainline_days_min"])
    sideline_min = int(radar_cfg["sideline_days_min"])
    sideline_max = int(radar_cfg["sideline_days_max"])
    short_pulse_max = int(radar_cfg["short_pulse_days_max"])
    rs60_min = float(radar_cfg["rs60_min"])
    share_window = int(radar_cfg["share_window"])
    share_pct_min = float(radar_cfg["share_percentile_min"])
    amount_rel_min = float(radar_cfg["amount_rel_min"])
    top5_n = int(radar_cfg["top5_n"])
    top5_window = int(radar_cfg["top5_window"])

    n = len(dates)
    codes = list(industries)
    if end_index is None:
        end_index = n
    end_index = min(end_index, n)

    # Precompute per-industry backward-looking series.
    rs20: dict[str, list[float | None]] = {c: [None] * n for c in codes}
    rs60: dict[str, list[float | None]] = {c: [None] * n for c in codes}
    ret5: dict[str, list[float | None]] = {c: [None] * n for c in codes}
    ret20: dict[str, list[float | None]] = {c: [None] * n for c in codes}
    ret60: dict[str, list[float | None]] = {c: [None] * n for c in codes}
    amt_rel: dict[str, list[float | None]] = {c: [None] * n for c in codes}
    share5: dict[str, list[float | None]] = {c: [None] * n for c in codes}

    amounts_by_code: dict[str, Sequence[float | None]] = {}
    for code in codes:
        closes: Sequence[float | None] = industries[code]["close"]
        amounts: Sequence[float | None] = industries[code]["amount"]
        amounts_by_code[code] = amounts
        for i in range(n):
            rs20[code][i] = relative_return(closes, benchmark_closes, i, 20)
            rs60[code][i] = relative_return(closes, benchmark_closes, i, 60)
            ret5[code][i] = ret(closes, i, 5)
            ret20[code][i] = ret(closes, i, 20)
            ret60[code][i] = ret(closes, i, 60)
            amt_rel[code][i] = amount_rel_5_20(amounts, i)

    # Daily 5-day sector amount share across all 30 industries.
    for i in range(4, n):
        totals: list[float] = []
        per_code: dict[str, float | None] = {}
        for code in codes:
            amounts = amounts_by_code[code]
            window = _valid_values(amounts[i - 4 : i + 1])
            if window is None or len(window) != 5:
                per_code[code] = None
                continue
            total = sum(window)
            per_code[code] = total
            if total > 0:
                totals.append(total)
        denominator = sum(totals)
        for code in codes:
            value = per_code[code]
            if value is None or denominator <= 0:
                share5[code][i] = None
            else:
                share5[code][i] = value / denominator

    # Daily ranks by RS20.
    top_sets: list[set[str]] = [set() for _ in range(n)]
    ranks: list[dict[str, int | None]] = [{} for _ in range(n)]
    for i in range(n):
        valid_pairs: list[tuple[float, str]] = []
        for code in codes:
            value = rs20[code][i]
            if value is not None:
                valid_pairs.append((value, code))
        valid_pairs.sort(key=lambda pair: pair[0], reverse=True)
        valid_codes = [code for _, code in valid_pairs]
        for rank, code in enumerate(valid_codes, start=1):
            ranks[i][code] = rank
        top_sets[i] = set(valid_codes[:top_n])

    # Rolling mainline_days_20 and share percentile 120.
    mainline_days: dict[str, list[int | None]] = {c: [None] * n for c in codes}
    share_pct: dict[str, list[float | None]] = {c: [None] * n for c in codes}
    for code in codes:
        for i in range(n):
            if i - window_days + 1 >= 0:
                mainline_days[code][i] = sum(
                    1 for d in range(i - window_days + 1, i + 1) if code in top_sets[d]
                )
            start = max(0, i - share_window + 1)
            share_window_values: list[float] = []
            for value in share5[code][start : i + 1]:
                if value is not None:
                    share_window_values.append(value)
            share_value = share5[code][i]
            if share_value is not None and len(share_window_values) >= 2:
                share_pct[code][i] = percentile_rank(share_window_values, share_value)

    daily: list[dict[str, Any]] = []
    for i in range(start_index, end_index):
        rows: list[dict[str, Any]] = []
        for code in codes:
            md = mainline_days[code][i]
            sp = share_pct[code][i]
            ar = amt_rel[code][i]
            rs60_v = rs60[code][i]
            persistence_ok = (
                md is not None
                and md >= mainline_days_min
                and rs60_v is not None
                and rs60_v > rs60_min
            )
            fund_ok = (
                sp is not None and sp >= share_pct_min and ar is not None and ar >= amount_rel_min
            )
            if md is None:
                classification = "UNKNOWN"
                classification_detail = "UNKNOWN"
            elif persistence_ok and fund_ok:
                classification = "MAINLINE_CANDIDATE"
                classification_detail = "PERSISTENCE_AND_FUND"
            elif persistence_ok:
                classification = "SIDELINE_ROTATION"
                classification_detail = "PERSISTENCE_ONLY"
            elif fund_ok:
                classification = "SIDELINE_ROTATION"
                classification_detail = "FUND_ONLY"
            elif sideline_min <= md <= short_pulse_max:
                classification = "SIDELINE_ROTATION"
                classification_detail = "SHORT_PULSE"
            elif short_pulse_max < md <= sideline_max:
                classification = "SIDELINE_ROTATION"
                classification_detail = "TRANSITION"
            else:
                classification = "NON_MAINLINE"
                classification_detail = "NONE"
            rows.append(
                {
                    "code": code,
                    "name": str(industries[code]["name"]),
                    "rank": ranks[i].get(code),
                    "rs20": rs20[code][i],
                    "rs60": rs60_v,
                    "ret5": ret5[code][i],
                    "ret20": ret20[code][i],
                    "ret60": ret60[code][i],
                    "amount_rel_5_20": ar,
                    "share_5d": share5[code][i],
                    "share_percentile_120": sp,
                    "mainline_days_20": md,
                    "persistence_ok": persistence_ok,
                    "fund_ok": fund_ok,
                    "classification": classification,
                    "classification_detail": classification_detail,
                    "top6_today": code in top_sets[i],
                }
            )
        rows.sort(
            key=lambda r: (
                r["rank"] is None,
                int(r["rank"]) if r["rank"] is not None else 10**9,
            )
        )

        # top5_stay: Top5 by mean RS20 over recent 5d vs previous 5d.
        recent_means: dict[str, float] = {}
        prev_means: dict[str, float] = {}
        if i - 2 * top5_window + 1 >= 0:
            for code in codes:
                recent = _all_valid_mean(rs20[code][i - top5_window + 1 : i + 1], top5_window)
                prev = _all_valid_mean(
                    rs20[code][i - 2 * top5_window + 1 : i - top5_window + 1],
                    top5_window,
                )
                if recent is not None and prev is not None:
                    recent_means[code] = recent
                    prev_means[code] = prev
        top5_recent = sorted(recent_means, key=lambda code: recent_means[code], reverse=True)[
            :top5_n
        ]
        top5_prev = sorted(prev_means, key=lambda code: prev_means[code], reverse=True)[:top5_n]
        top5_stay = (
            len(set(top5_recent) & set(top5_prev)) / top5_n
            if len(top5_recent) == top5_n and len(top5_prev) == top5_n
            else None
        )
        top6_codes = [c for c in codes if c in top_sets[i]]
        class_counts: dict[str, int] = {
            "MAINLINE_CANDIDATE": 0,
            "SIDELINE_ROTATION": 0,
            "NON_MAINLINE": 0,
            "UNKNOWN": 0,
        }
        for row in rows:
            class_counts[str(row["classification"])] += 1
        daily.append(
            {
                "date": dates[i].isoformat(),
                "top5_stay": top5_stay,
                "top5": top5_recent,
                "top5_prev": top5_prev,
                "top6": top6_codes,
                "classification_counts": class_counts,
                "rows": rows,
            }
        )
    return daily


# ---------------------------------------------------------------------------
# 2. TOP_STAGNATION (high-level volume stagnation / double-top volume divergence)
# ---------------------------------------------------------------------------


def detect_top_stagnation(
    highs: Sequence[float | None],
    lows: Sequence[float | None],
    closes: Sequence[float | None],
    amounts: Sequence[float | None],
    t: int,
    cfg: Mapping[str, Any],
) -> dict[str, Any]:
    """Detect TOP_STAGNATION at index ``t`` using data up to ``t`` only."""
    p = cfg["top_stagnation"]
    lookback = int(p["lookback_days"])
    gain_min = float(p["gain_from_low_min"])
    prior_window = int(p["prior_amount_window"])
    vol_ratio_min = float(p["volume_ratio_min"])
    daily_ret_max = float(p["daily_return_max"])
    first_min = int(p["first_peak_min_days"])
    first_max = int(p["first_peak_max_days"])
    band = float(p["second_peak_band"])
    second_vol_ratio = float(p["second_peak_volume_ratio_max"])
    pullback_min = float(p["pullback_min"])
    second_recent = int(p["second_peak_recent_days"])
    ma_short = int(p["ma_short"])
    ma_mid = int(p["ma_mid"])

    need = max(lookback, prior_window, first_max, ma_mid)
    if t < need - 1:
        return {
            "available": False,
            "triggered": False,
            "reasons": [],
            "reason": "INSUFFICIENT_HISTORY",
        }

    # Precondition: >= 20% up from the 60-day low.
    lows_window = lows[t - lookback + 1 : t + 1]
    valid_lows = [v for v in lows_window if _valid(v)]
    close_t = closes[t]
    if not valid_lows or not _valid(close_t):
        return {"available": False, "triggered": False, "reasons": [], "reason": "INVALID_PRICE"}
    low_60 = min(valid_lows)
    gain = close_t / low_60 - 1.0
    precondition = gain >= gain_min

    # A. Volume stagnation: amount >= 1.8 * prior 20d avg and daily return < 0.8%.
    prior = amounts[t - prior_window : t]
    prior_values = _valid_values(prior)
    prior_mean = (
        sum(prior_values) / prior_window
        if len(prior) == prior_window and prior_values is not None
        else None
    )
    amount_t = amounts[t]
    ret1 = ret(closes, t, 1)
    vol_ratio: float | None = None
    if prior_mean is not None and prior_mean > 0 and _valid(amount_t):
        vol_ratio = amount_t / prior_mean
    vol_stag = (
        precondition
        and vol_ratio is not None
        and vol_ratio >= vol_ratio_min
        and ret1 is not None
        and ret1 < daily_ret_max
    )

    # B. Double-top volume divergence.
    first_start = max(0, t - first_max)
    first_end = t - first_min
    double_details: dict[str, Any] = {
        "triggered": False,
        "first_peak_index": None,
        "first_peak_price": None,
        "first_peak_amount": None,
        "second_peak_index": None,
        "second_peak_price": None,
        "second_peak_amount": None,
        "volume_ratio": None,
        "ma_short": ma(closes, t, ma_short),
        "ma_mid": ma(closes, t, ma_mid),
    }
    if precondition and first_end >= first_start and first_end >= 0:
        segment_highs = highs[first_start : first_end + 1]
        if any(_valid(x) for x in segment_highs):
            best_idx = first_start
            best_val = -math.inf
            for offset, value in enumerate(segment_highs):
                if _valid(value) and value > best_val:
                    best_val = value
                    best_idx = first_start + offset
            first_idx = best_idx
            peak_price = highs[first_idx]
            peak_amount = amounts[first_idx]
            if _valid(peak_price) and _valid(peak_amount) and peak_amount > 0:
                after = closes[first_idx + 1 : t + 1]
                valid_after = [v for v in after if _valid(v)]
                pullback_ok = bool(valid_after) and min(valid_after) <= peak_price * (
                    1.0 - pullback_min
                )
                q_start = max(first_idx + 1, t - second_recent)
                q_end = t - 1
                second_idx: int | None = None
                if q_start <= q_end:
                    for q in range(q_end, q_start - 1, -1):
                        hq = highs[q]
                        cq = closes[q]
                        near = False
                        if _valid(hq) and abs(hq / peak_price - 1.0) <= band:
                            near = True
                        elif _valid(cq) and abs(cq / peak_price - 1.0) <= band:
                            near = True
                        if near:
                            second_idx = q
                            break
                if pullback_ok and second_idx is not None:
                    vol3 = ma(amounts, second_idx, 3)
                    amount_q = amounts[second_idx]
                    second_vol: float | None = None
                    if _valid(amount_q) and vol3 is not None:
                        second_vol = min(amount_q, vol3)
                    elif _valid(amount_q):
                        second_vol = amount_q
                    vol_ok = second_vol is not None and second_vol < peak_amount * second_vol_ratio
                    ma_s = ma(closes, t, ma_short)
                    ma_m = ma(closes, t, ma_mid)
                    breakdown = (ma_s is not None and close_t < ma_s) or (
                        ma_m is not None and close_t < ma_m
                    )
                    double_details.update(
                        {
                            "first_peak_index": first_idx,
                            "first_peak_price": peak_price,
                            "first_peak_amount": peak_amount,
                            "second_peak_index": second_idx,
                            "second_peak_price": highs[second_idx],
                            "second_peak_amount": second_vol,
                            "volume_ratio": (
                                second_vol / peak_amount if second_vol is not None else None
                            ),
                            "pullback_ok": pullback_ok,
                            "volume_divergence": vol_ok,
                            "breakdown": breakdown,
                            "triggered": bool(vol_ok and breakdown),
                        }
                    )

    reasons: list[str] = []
    if vol_stag:
        reasons.append("VOLUME_STAGNATION")
    if double_details["triggered"]:
        reasons.append("DOUBLE_TOP_VOLUME_DIVERGENCE")
    return {
        "available": True,
        "triggered": bool(precondition and reasons),
        "precondition_extended": precondition,
        "reasons": reasons if precondition else [],
        "gain_from_low": gain,
        "low_60": low_60,
        "volume_stagnation": {
            "triggered": bool(vol_stag),
            "amount": amount_t,
            "prior20_avg_amount": prior_mean,
            "volume_ratio": vol_ratio,
            "daily_return": ret1,
        },
        "double_top": double_details,
    }


# ---------------------------------------------------------------------------
# 3. Curated proxy metrics + TAIL_EBB_WARNING
# ---------------------------------------------------------------------------


class _ProxyGroupStats(TypedDict):
    rows: dict[str, dict[str, float | None]]
    valid_ret20: int
    mean_ret20: float | None
    valid_ret5: int
    mean_ret5: float | None
    valid_above: int
    above_ma20: int


def _proxy_breadth_at(
    proxy_closes: Mapping[str, Sequence[float | None]],
    symbols: Sequence[str],
    t: int,
    ma_window: int,
) -> tuple[float | None, int, int]:
    valid = 0
    above = 0
    for symbol in symbols:
        closes = proxy_closes[symbol]
        m = ma(closes, t, ma_window)
        close_t = closes[t]
        if m is None or not _valid(close_t):
            continue
        valid += 1
        if close_t > m:
            above += 1
    if valid == 0:
        return None, 0, 0
    return above / valid, above, valid


def compute_proxy_metrics(
    proxy_closes: Mapping[str, Sequence[float | None]],
    proxy_amounts: Mapping[str, Sequence[float | None]],
    front: Sequence[str],
    tail: Sequence[str],
    sector_closes: Sequence[float | None],
    t: int,
    cfg: Mapping[str, Any],
) -> dict[str, Any]:
    """Front/tail proxy metrics + TAIL_EBB_WARNING at index ``t``.

    ``sector_closes`` must be the split-free sector price series (880 block
    index), never the unadjusted TDX ETF series.
    """
    ebb = cfg["tail_ebb"]
    ma_window = int(ebb["ma_window"])
    ret_window = int(ebb["ret_window"])
    short_window = int(ebb["short_ret_window"])
    tail_below_min = float(ebb["tail_below_ma20_share_min"])
    tail_under_min = float(ebb["tail_underperform_5d_min"])
    front_above_min = float(ebb["front_above_ma20_share_min"])
    eig = engine_config_from_dict(cfg)
    min_coverage = eig.min_coverage if eig.min_coverage is not None else 0.80
    # Proxy-pool concentration uses its own k/threshold when configured; this
    # keeps the full-market topk_k/theta_conc semantics untouched and remains
    # fully backward compatible with v1_default (proxy_* = None).
    topk_k = (
        int(eig.proxy_topk_k)
        if eig.proxy_topk_k is not None
        else (int(eig.topk_k) if eig.topk_k is not None else 5)
    )
    concentration_threshold: float | None = (
        eig.proxy_theta_conc if eig.proxy_theta_conc is not None else eig.theta_conc
    )
    prior_amount_window = int(cfg["top_stagnation"]["prior_amount_window"])

    all_symbols = list(front) + list(tail)
    need = max(ret_window, ma_window, short_window) - 1
    if t < need:
        return {
            "available": False,
            "proxy_status": "CURATED_PROXY_NOT_FULL_PIT",
            "reason": "INSUFFICIENT_HISTORY",
            "tail_ebb_warning": False,
            "tail_ebb_available": False,
        }

    def stats(symbols: Sequence[str]) -> _ProxyGroupStats:
        row_map: dict[str, dict[str, float | None]] = {}
        for symbol in symbols:
            closes = proxy_closes[symbol]
            row_map[symbol] = {
                "ret20": ret(closes, t, ret_window),
                "ret5": ret(closes, t, short_window),
                "ma20": ma(closes, t, ma_window),
                "close": closes[t],
            }
        valid_ret20: list[float] = []
        valid_ret5: list[float] = []
        valid_above = 0
        above_ma20 = 0
        for row in row_map.values():
            v20 = row["ret20"]
            if v20 is not None:
                valid_ret20.append(v20)
            v5 = row["ret5"]
            if v5 is not None:
                valid_ret5.append(v5)
            ma20_v = row["ma20"]
            close_v = row["close"]
            if ma20_v is not None and _valid(close_v):
                valid_above += 1
                if close_v > ma20_v:
                    above_ma20 += 1
        return {
            "rows": row_map,
            "valid_ret20": len(valid_ret20),
            "mean_ret20": (sum(valid_ret20) / len(valid_ret20) if valid_ret20 else None),
            "valid_ret5": len(valid_ret5),
            "mean_ret5": sum(valid_ret5) / len(valid_ret5) if valid_ret5 else None,
            "valid_above": valid_above,
            "above_ma20": above_ma20,
        }

    front_stats = stats(front)
    tail_stats = stats(tail)
    total_valid = front_stats["valid_above"] + tail_stats["valid_above"]
    total_above = front_stats["above_ma20"] + tail_stats["above_ma20"]
    total_count = len(all_symbols)
    proxy_coverage: float | None = total_valid / total_count if total_count else None
    proxy_above_share: float | None = total_above / total_valid if total_valid else None

    share_t, _, _ = _proxy_breadth_at(proxy_closes, all_symbols, t, ma_window)
    if t - 5 >= 0:
        share_t5, _, _ = _proxy_breadth_at(proxy_closes, all_symbols, t - 5, ma_window)
    else:
        share_t5 = None
    proxy_diffusion: float | None = None
    if (
        proxy_above_share is not None
        and share_t is not None
        and share_t5 is not None
        and proxy_coverage is not None
        and proxy_coverage >= min_coverage
    ):
        proxy_diffusion = share_t - share_t5

    # Causal top-k concentration: top-k by prior-20d average amount (excluding t).
    prior_avg: dict[str, float] = {}
    if t - prior_amount_window >= 0:
        for symbol in all_symbols:
            window = _valid_values(proxy_amounts[symbol][t - prior_amount_window : t])
            if window is not None and len(window) == prior_amount_window:
                prior_avg[symbol] = sum(window) / prior_amount_window
    topk = sorted(prior_avg, key=lambda symbol: prior_avg[symbol], reverse=True)[:topk_k]
    total_amount_t = 0.0
    top_amount_t = 0.0
    for symbol in all_symbols:
        a = proxy_amounts[symbol][t]
        if not _valid(a):
            continue
        total_amount_t += a
        if symbol in topk:
            top_amount_t += a
    proxy_concentration: float | None = (
        top_amount_t / total_amount_t if total_amount_t > 0 else None
    )
    concentration_status = "COMPUTED" if proxy_concentration is not None else "UNKNOWN_NO_AMOUNT"

    sector_ma20 = ma(sector_closes, t, ma_window)
    sector_close = sector_closes[t]
    sector_above: bool | None = None
    if sector_ma20 is not None and _valid(sector_close):
        sector_above = sector_close > sector_ma20

    front_ret20 = front_stats["mean_ret20"]
    tail_ret20 = tail_stats["mean_ret20"]
    proxy_leader_gap20 = (
        front_ret20 - tail_ret20 if front_ret20 is not None and tail_ret20 is not None else None
    )
    front_ret5 = front_stats["mean_ret5"]
    tail_ret5 = tail_stats["mean_ret5"]
    tail_underperform_5d = (
        front_ret5 - tail_ret5 if front_ret5 is not None and tail_ret5 is not None else None
    )
    tail_below_share = (
        1.0 - tail_stats["above_ma20"] / tail_stats["valid_above"]
        if tail_stats["valid_above"]
        else None
    )
    front_above_share = (
        front_stats["above_ma20"] / front_stats["valid_above"]
        if front_stats["valid_above"]
        else None
    )

    tail_ebb_available = (
        tail_stats["valid_above"] >= 2
        and front_stats["valid_above"] >= 1
        and sector_above is not None
        and tail_below_share is not None
        and tail_underperform_5d is not None
        and front_above_share is not None
    )
    tail_ebb_warning = bool(
        tail_ebb_available
        and tail_below_share is not None
        and tail_underperform_5d is not None
        and front_above_share is not None
        and tail_below_share >= tail_below_min
        and tail_underperform_5d >= tail_under_min
        and (bool(sector_above) or front_above_share >= front_above_min)
    )

    return {
        "available": True,
        "proxy_status": "CURATED_PROXY_NOT_FULL_PIT",
        "proxy_coverage": proxy_coverage,
        "proxy_above_ma20_share": proxy_above_share,
        "proxy_diffusion5": proxy_diffusion,
        "proxy_leader_gap20": proxy_leader_gap20,
        "front_ret20_mean": front_ret20,
        "tail_ret20_mean": tail_ret20,
        "front_ret5_mean": front_ret5,
        "tail_ret5_mean": tail_ret5,
        "tail_underperform_5d": tail_underperform_5d,
        "tail_below_ma20_share": tail_below_share,
        "front_above_ma20_share": front_above_share,
        "tail_valid_above": tail_stats["valid_above"],
        "tail_above_ma20": tail_stats["above_ma20"],
        "front_valid_above": front_stats["valid_above"],
        "front_above_ma20": front_stats["above_ma20"],
        "proxy_concentration": proxy_concentration,
        "proxy_concentration_status": concentration_status,
        "proxy_concentration_k": topk_k,
        "proxy_concentration_threshold": concentration_threshold,
        "proxy_topk_symbols": topk,
        "sector_ma20": sector_ma20,
        "sector_above_ma20": sector_above,
        "tail_ebb_available": tail_ebb_available,
        "tail_ebb_warning": tail_ebb_warning,
        "tail_ebb_components": {
            "tail_below_ma20_share": tail_below_share,
            "tail_below_ma20_share_min": tail_below_min,
            "tail_underperform_5d": tail_underperform_5d,
            "tail_underperform_5d_min": tail_under_min,
            "sector_above_ma20": sector_above,
            "front_above_ma20_share": front_above_share,
            "front_above_ma20_share_min": front_above_min,
        },
    }


def compute_prior_adjustment(
    closes: Sequence[float | None], t: int, cfg: Mapping[str, Any]
) -> eng.Tri:
    eig = engine_config_from_dict(cfg)
    theta_pb = eig.theta_pb
    if theta_pb is None:
        return eng.Tri.UNKNOWN
    lookback = int(eig.restart_lookback)
    if t - lookback < 0:
        return eng.Tri.UNKNOWN
    for j in range(t - lookback, t):
        value = dd(closes, j, eig.dd_w)
        if value is None:
            return eng.Tri.UNKNOWN
        if value <= -theta_pb:
            return eng.Tri.TRUE
    return eng.Tri.FALSE


def compute_proxy_stages(
    engine_conditions: Mapping[str, eng.Tri],
    proxy: Mapping[str, Any],
    prior_adjustment: eng.Tri,
    cfg: Mapping[str, Any],
) -> dict[str, Any]:
    """Enrich engine stages with explicitly-labelled proxy breadth/gap inputs."""
    eig = engine_config_from_dict(cfg)
    coverage = proxy.get("proxy_coverage")
    if coverage is None or eig.min_coverage is None:
        coverage_ok = eng.Tri.UNKNOWN
    else:
        coverage_ok = eng.Tri.TRUE if float(coverage) >= eig.min_coverage else eng.Tri.FALSE
    proxy_spread = eng.tri_and(
        eng.tri_cmp(proxy.get("proxy_diffusion5"), ">", eig.theta_spread),
        coverage_ok,
    )
    proxy_narrow = eng.tri_and(
        eng.tri_cmp(proxy.get("proxy_leader_gap20"), ">", eig.theta_gap),
        eng.tri_not(proxy_spread),
    )
    # Fundamental axis is NOT_EVALUATED_YET; do not turn missing human input
    # into a conflict.  Divergence uses price/volume + proxy structure only.
    proxy_divergence = eng.tri_or(proxy_narrow, engine_conditions["price_volume_conflict"])
    proxy_restart = eng.tri_and(
        prior_adjustment,
        engine_conditions["breakout"],
        proxy_spread,
    )
    raw_threshold = proxy.get("proxy_concentration_threshold")
    concentration_threshold: float | None = (
        float(raw_threshold)
        if raw_threshold is not None
        else (eig.proxy_theta_conc if eig.proxy_theta_conc is not None else eig.theta_conc)
    )
    proxy_conditions: dict[str, eng.Tri] = dict(engine_conditions)
    proxy_conditions.update(
        {
            "spread": proxy_spread,
            "narrow": proxy_narrow,
            "divergence": proxy_divergence,
            "restart": proxy_restart,
            "concentration_extreme": eng.tri_cmp(
                proxy.get("proxy_concentration"), ">=", concentration_threshold
            ),
        }
    )
    stages = eng.evaluate_stages(proxy_conditions, eig)
    candidates = tuple(label for label in eng.STAGE_LABELS if stages[label] is eng.Tri.TRUE)
    unknowns = tuple(label for label in eng.STAGE_LABELS if stages[label] is eng.Tri.UNKNOWN)
    return {
        "proxy_status": "CURATED_PROXY_NOT_FULL_PIT",
        "conditions": {k: v.value for k, v in proxy_conditions.items()},
        "stage_states": {k: v.value for k, v in stages.items()},
        "stage_candidates": list(candidates),
        "stage_unknowns": list(unknowns),
        "four_state_baseline": eng.four_state_baseline(proxy_conditions),
    }


# ---------------------------------------------------------------------------
# 4. Three-scenario dynamic plan card (continue / healthy divergence / breakdown)
# ---------------------------------------------------------------------------


def _scenario_condition(
    metric_ref: str,
    operator: str,
    threshold: float | None,
    observed: float | None,
    param_ref: str,
    window: int | None = None,
) -> dict[str, Any]:
    return {
        "metric_ref": metric_ref,
        "operator": operator,
        "threshold": threshold,
        "observed": observed,
        "param_ref": param_ref,
        "confirmation_window_days": window,
        "state": eng.tri_cmp(observed, operator, threshold).value,
    }


def _lv(value: float | None) -> str:
    if value is None:
        return "NA"
    return f"{value:.3f}"


def build_scenario_card(
    close: float | None,
    ma5: float | None,
    ma10: float | None,
    ma20: float | None,
    ma60: float | None,
    rs20: float | None,
    amount_rel: float | None,
    pullback_depth: float | None,
    support_low: float | None,
    breakout_level: float | None,
    tail_ebb_warning: bool,
    top_stagnation: bool,
    cfg: Mapping[str, Any],
    *,
    continue_confirmed: bool | None = None,
    healthy_confirmed: bool | None = None,
    breakdown_confirmed: bool | None = None,
) -> list[dict[str, Any]]:
    """Three dynamic scenario cards for one pilot sector on one day.

    All numeric thresholds come from the config; no calibrated rule is hidden
    in this function.  Status is evaluated with Kleene three-valued logic.
    """
    eig = engine_config_from_dict(cfg)
    sc = cfg["scenarios"]
    k_confirm = int(sc["confirm_days"])
    theta_rs = eig.theta_rs
    theta_exit = eig.theta_rs_exit
    theta_pb = eig.theta_pb
    theta_v = eig.theta_v

    tail_flag = 1.0 if tail_ebb_warning else 0.0
    top_flag = 1.0 if top_stagnation else 0.0

    def tri_of(conditions: Sequence[Mapping[str, Any]], logic: str) -> eng.Tri:
        states = [eng.Tri(c["state"]) for c in conditions]
        return eng.tri_and(*states) if logic == "AND" else eng.tri_or(*states)

    def status(trigger: eng.Tri, confirm: eng.Tri, invalidate: eng.Tri) -> str:
        if invalidate is eng.Tri.TRUE:
            return "INVALIDATED"
        if trigger is eng.Tri.TRUE:
            if confirm is eng.Tri.TRUE:
                return "CONFIRMED"
            return "ACTIVE"
        return "UNTRIGGERED"

    # 1) Continue strength: AND(close>MA20, RS20>theta_rs, breakout OR volume).
    breakout_or_volume = (
        1.0
        if (
            (breakout_level is not None and close is not None and close > breakout_level)
            or (theta_v is not None and amount_rel is not None and amount_rel >= theta_v)
        )
        else 0.0
    )
    t1 = [
        _scenario_condition("CLOSE", ">", ma20, close, "MA20", k_confirm),
        _scenario_condition("SECTOR_RS20", ">", theta_rs, rs20, "theta_rs", k_confirm),
        _scenario_condition(
            "BREAKOUT_OR_VOLUME",
            "==",
            1.0,
            breakout_or_volume,
            "breakout|theta_v",
            k_confirm,
        ),
    ]
    c1 = [
        _scenario_condition("CLOSE", ">=", ma20, close, "MA20", k_confirm),
        _scenario_condition("SECTOR_RS20", ">=", theta_rs, rs20, "theta_rs", k_confirm),
    ]
    inv1 = [
        _scenario_condition("CLOSE", "<", ma20, close, "MA20"),
        _scenario_condition("SECTOR_RS20", "<", theta_exit, rs20, "theta_rs_exit"),
    ]

    def confirm_state(value: bool | None, fallback: eng.Tri) -> eng.Tri:
        if value is None:
            return fallback
        return eng.Tri.TRUE if value else eng.Tri.FALSE

    s1 = status(
        tri_of(t1, "AND"),
        confirm_state(continue_confirmed, tri_of(c1, "AND")),
        tri_of(inv1, "OR"),
    )

    # 2) Healthy divergence: AND(pullback OR close<MA5, close>=MA20, RS20>exit).
    pullback_or_below_ma5 = (
        1.0
        if (
            (theta_pb is not None and pullback_depth is not None and pullback_depth <= -theta_pb)
            or (ma5 is not None and close is not None and close < ma5)
        )
        else 0.0
    )
    t2 = [
        _scenario_condition(
            "PULLBACK_OR_BELOW_MA5",
            "==",
            1.0,
            pullback_or_below_ma5,
            "-theta_pb|MA5",
            k_confirm,
        ),
        _scenario_condition("CLOSE", ">=", ma20, close, "MA20", k_confirm),
        _scenario_condition("SECTOR_RS20", ">", theta_exit, rs20, "theta_rs_exit", k_confirm),
    ]
    c2 = [
        _scenario_condition("CLOSE", ">=", ma20, close, "MA20", k_confirm),
        _scenario_condition("SECTOR_RS20", ">=", theta_rs, rs20, "theta_rs", k_confirm),
        _scenario_condition("AMOUNT_REL_5_20", ">=", theta_v, amount_rel, "theta_v", k_confirm),
    ]
    inv2 = [
        _scenario_condition("CLOSE", "<", ma20, close, "MA20"),
        _scenario_condition("SECTOR_RS20", "<", theta_exit, rs20, "theta_rs_exit"),
        _scenario_condition("TAIL_EBB_WARNING", "==", 1.0, tail_flag, "tail_ebb"),
    ]
    s2 = status(
        tri_of(t2, "AND"),
        confirm_state(healthy_confirmed, tri_of(c2, "AND")),
        tri_of(inv2, "OR"),
    )

    # 3) Breakdown / ebb: OR of three paths.
    p1 = [
        _scenario_condition("CLOSE", "<", ma20, close, "MA20", k_confirm),
        _scenario_condition("SECTOR_RS20", "<", theta_exit, rs20, "theta_rs_exit", k_confirm),
    ]
    p2 = [
        _scenario_condition("TAIL_EBB_WARNING", "==", 1.0, tail_flag, "tail_ebb", k_confirm),
        _scenario_condition("CLOSE", "<", ma10, close, "MA10", k_confirm),
    ]
    p3 = [
        _scenario_condition("TOP_STAGNATION", "==", 1.0, top_flag, "top_stagnation", k_confirm),
        _scenario_condition("CLOSE", "<", ma5, close, "MA5", k_confirm),
    ]
    trigger_paths = [p1, p2, p3]
    t3 = p1 + p2 + p3
    c3 = [
        _scenario_condition("CLOSE", "<", ma20, close, "MA20", k_confirm),
        _scenario_condition("SECTOR_RS20", "<", theta_exit, rs20, "theta_rs_exit", k_confirm),
    ]
    inv3 = [
        _scenario_condition("CLOSE", ">=", ma20, close, "MA20"),
        _scenario_condition("SECTOR_RS20", ">=", theta_rs, rs20, "theta_rs"),
    ]
    s3_trigger = eng.tri_or(*(tri_of(path, "AND") for path in trigger_paths))
    s3 = status(
        s3_trigger,
        confirm_state(breakdown_confirmed, tri_of(c3, "AND")),
        tri_of(inv3, "AND"),
    )

    return [
        {
            "scenario_id": "continue_strength",
            "label": "继续走强",
            "status": s1,
            "confirmation_observed": continue_confirmed,
            "trigger_logic": "AND",
            "trigger": t1,
            "trigger_paths": [t1],
            "confirmation_logic": "AND",
            "confirmation": c1,
            "invalidate_logic": "OR",
            "invalidate": inv1,
            "levels": {
                "close": close,
                "ma5": ma5,
                "ma10": ma10,
                "ma20": ma20,
                "ma60": ma60,
                "breakout_level": breakout_level,
                "rs20": rs20,
                "amount_rel_5_20": amount_rel,
                "theta_rs": theta_rs,
                "theta_v": theta_v,
                "theta_rs_exit": theta_exit,
            },
            "summary": (
                f"触发：收盘>{_lv(ma20)} (MA20) 且 "
                f"RS20>{theta_rs} 且 (突破{_lv(breakout_level)} 或 量能>={theta_v})；"
                f"确认：{k_confirm}日内收盘守MA20且RS20>={theta_rs}；"
                f"失效：收盘<MA20 或 RS20<{theta_exit}。"
            ),
        },
        {
            "scenario_id": "healthy_divergence",
            "label": "健康分歧",
            "status": s2,
            "confirmation_observed": healthy_confirmed,
            "trigger_logic": "AND",
            "trigger": t2,
            "trigger_paths": [t2],
            "confirmation_logic": "AND",
            "confirmation": c2,
            "invalidate_logic": "OR",
            "invalidate": inv2,
            "levels": {
                "close": close,
                "ma5": ma5,
                "ma10": ma10,
                "ma20": ma20,
                "ma60": ma60,
                "support_low": support_low,
                "pullback_depth": pullback_depth,
                "rs20": rs20,
                "amount_rel_5_20": amount_rel,
                "theta_pb": theta_pb,
                "theta_rs": theta_rs,
                "theta_rs_exit": theta_exit,
            },
            "summary": (
                f"触发：回撤<=-{theta_pb} 或 收盘<MA5({_lv(ma5)})，"
                f"但收盘>=MA20({_lv(ma20)}) 且 RS20>{theta_exit}；"
                f"确认：{k_confirm}日内守MA20且RS20回升>={theta_rs}且量能>={theta_v}；"
                f"失效：跌破MA20/RS20<{theta_exit}/TAIL_EBB_WARNING。"
            ),
        },
        {
            "scenario_id": "breakdown_ebb",
            "label": "破位退潮",
            "status": s3,
            "confirmation_observed": breakdown_confirmed,
            "trigger_logic": "OR_OF_PATHS",
            "trigger": t3,
            "trigger_paths": trigger_paths,
            "confirmation_logic": "AND",
            "confirmation": c3,
            "invalidate_logic": "AND",
            "invalidate": inv3,
            "levels": {
                "close": close,
                "ma5": ma5,
                "ma10": ma10,
                "ma20": ma20,
                "ma60": ma60,
                "support_low": support_low,
                "rs20": rs20,
                "amount_rel_5_20": amount_rel,
                "theta_rs": theta_rs,
                "theta_rs_exit": theta_exit,
                "tail_ebb_warning": tail_ebb_warning,
                "top_stagnation": top_stagnation,
            },
            "summary": (
                f"触发：(收盘<MA20({_lv(ma20)}) 且 RS20<{theta_exit}) "
                f"或 (TAIL_EBB_WARNING 且 收盘<MA10({_lv(ma10)})) "
                f"或 (TOP_STAGNATION 且 收盘<MA5({_lv(ma5)}))；"
                f"确认：{k_confirm}日内持续<MA20且RS20<{theta_exit}；"
                f"失效：收复MA20且RS20>={theta_rs}。"
            ),
        },
    ]


def scenario_states_from_card(card: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    states: dict[str, str] = {}
    for item in card:
        states[str(item["scenario_id"])] = str(item["status"])
    return states
