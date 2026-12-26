"""Comparative relative strength engine (IDEA-008 M2C port, pure offline).

Sector and individual-stock comparative strength share one kernel.  The engine
evaluates four time-progressive dimensions (downside resilience -> lead speed
-> upside elasticity -> relative-strength curve structure), combines them with
an externally configured resonance confidence multiplier, and classifies the
result into a stage bucket with Chinese labels.

Design guarantees:

* Strict causality — both series are truncated to ``as_of`` and aligned on the
  intersection of trading dates before any calculation.  Running on a prefix
  gives exactly the same result as running the full series at that date.
* One-word limit board isolation — days where ``abs(high - low) < 1e-9`` are
  flagged as distorted and cannot trigger RS early-new-high or lead signals.
* All weights, thresholds and resonance multipliers live in
  ``configs/v1_relative_strength_rules.json``.
* Individual stocks must be fed post-adjusted (HFQ) series; unadjusted, forward
  adjusted or unmarked stock bars are rejected.  Index/sector daily lines are
  accepted for sector-level analysis.
* Governance labels stay ``PROPOSED`` / ``authority=False`` /
  ``investment_value=UNKNOWN`` / ``V1_CANDIDATE_UNCALIBRATED`` /
  ``live_execution_blocked=True`` / ``broker_connected=False``.  No actor
  attribution is emitted.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any

from trading_system.signal_contracts import adapt_relative_strength
from trading_system.supply_demand.config_paths import (
    DEFAULT_RELATIVE_STRENGTH_RULES_PATH,
)
from trading_system.supply_demand.governance import (
    OUTPUT_META_V1,
    assert_no_unsourced_actor_claims,
)

DEFAULT_CONFIG_PATH = DEFAULT_RELATIVE_STRENGTH_RULES_PATH

DIM_KEYS: tuple[str, ...] = (
    "dim1_downside_resilience",
    "dim2_lead_speed",
    "dim3_upside_elasticity",
    "dim4_rs_structure",
)

DIM_LABELS_CN: dict[str, str] = {
    "dim1_downside_resilience": "下行抗跌",
    "dim2_lead_speed": "先手速度",
    "dim3_upside_elasticity": "上行弹性",
    "dim4_rs_structure": "相对强弱结构",
}

GOVERNANCE_LABELS: dict[str, Any] = dict(OUTPUT_META_V1)

_CONFIG_GOVERNANCE_KEYS: tuple[str, ...] = (
    "status",
    "authority",
    "investment_value",
    "param_status",
    "live_execution_blocked",
)

_HFQ_BASIS_TOKENS = frozenset({"HFQ", "POST", "POST_ADJUSTED", "FQ_HFQ", "后复权"})
_NON_HFQ_BASIS_TOKENS = frozenset(
    {
        "UNADJUSTED",
        "RAW",
        "NONE",
        "UNKNOWN",
        "DAY",
        "BFQ",
        "QFQ",
        "PRE",
        "PRE_ADJUSTED",
        "NO_ADJUST",
        "ADJUSTED_DERIVED",
        "不复权",
        "未复权",
        "前复权",
    }
)
_BASIS_KEYS: tuple[str, ...] = ("price_basis", "adjust", "adjustment", "fq", "price_adjust")

_EPS = 1e-9


# ---------------------------------------------------------------------------
# Config helpers
# ---------------------------------------------------------------------------


def validate_relative_strength_config(config: Mapping[str, Any]) -> dict[str, Any]:
    """Validate an external relative-strength configuration mapping."""

    cfg = dict(config)
    for key in _CONFIG_GOVERNANCE_KEYS:
        if cfg.get(key) != GOVERNANCE_LABELS[key]:
            raise ValueError(f"config governance label mismatch for {key}")
    weights = cfg.get("dimension_weights")
    if not isinstance(weights, Mapping):
        raise ValueError("dimension_weights missing")
    for key in DIM_KEYS:
        if key not in weights:
            raise ValueError(f"dimension weight missing: {key}")
        if float(weights[key]) < 0:
            raise ValueError(f"dimension weight negative: {key}")
    total = sum(float(weights[key]) for key in DIM_KEYS)
    if abs(total - 1.0) > 1e-6:
        raise ValueError(f"dimension weights must sum to 1.0, got {total}")
    for key in ("dim_pass_threshold", "resonance_confidence", "guardrails", "windows", "scoring"):
        if key not in cfg:
            raise ValueError(f"config section missing: {key}")
    for level in ("0", "1", "2", "3", "4"):
        entry = cfg["resonance_confidence"].get(level)
        if not isinstance(entry, Mapping):
            raise ValueError(f"resonance_confidence missing level {level}")
        for field in ("multiplier", "confidence_code", "confidence_cn"):
            if field not in entry:
                raise ValueError(f"resonance_confidence[{level}] missing {field}")
    for key in ("stage_labels", "dual_layer_labels"):
        if key not in cfg:
            raise ValueError(f"config section missing: {key}")
        labels = cfg[key]
        if not isinstance(labels, Mapping):
            raise ValueError(f"config section invalid: {key}")
        for label in labels.values():
            assert_no_unsourced_actor_claims(str(label))
    return cfg


def load_relative_strength_config(
    path: str | Path | None = None,
) -> dict[str, Any]:
    config_path = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    with config_path.open("r", encoding="utf-8") as handle:
        raw = json.load(handle)
    return validate_relative_strength_config(raw)


@lru_cache(maxsize=1)
def _default_config() -> dict[str, Any]:
    return load_relative_strength_config(DEFAULT_CONFIG_PATH)


# ---------------------------------------------------------------------------
# Price-basis validation (stocks require HFQ; sector indices accept daily)
# ---------------------------------------------------------------------------


def _declared_price_basis(
    bars: Sequence[Mapping[str, Any]] | None,
    explicit: str | None,
) -> str | None:
    if explicit is not None and str(explicit).strip():
        return str(explicit).strip()
    if not bars:
        return None
    for raw in bars:
        if not isinstance(raw, Mapping):
            continue
        for key in _BASIS_KEYS:
            value = raw.get(key)
            if value is not None and str(value).strip():
                return str(value).strip()
    return None


def _normalize_price_basis_token(token: str) -> str:
    text = str(token).strip()
    upper = text.upper()
    if upper in _HFQ_BASIS_TOKENS or text in _HFQ_BASIS_TOKENS:
        return "HFQ"
    if upper in _NON_HFQ_BASIS_TOKENS or text in _NON_HFQ_BASIS_TOKENS:
        return "NON_HFQ"
    return "UNKNOWN"


def validate_price_basis(
    target_bars: Sequence[Mapping[str, Any]] | None,
    *,
    is_sector: bool,
    price_basis: str | None = None,
    config: Mapping[str, Any] | None = None,
) -> str:
    """Return the accepted price-basis code or raise for non-HFQ stock bars."""

    cfg = config if config is not None else _default_config()
    policy = cfg.get("data_policy")
    require_hfq = True
    if isinstance(policy, Mapping):
        require_hfq = bool(policy.get("stock_returns_require_hfq", True))
    declared = _declared_price_basis(target_bars, price_basis)
    if is_sector:
        if declared is not None and _normalize_price_basis_token(declared) == "HFQ":
            return "HFQ"
        return "SECTOR_INDEX_DIRECT"
    if not require_hfq:
        if declared is None:
            return "UNSPECIFIED"
        return _normalize_price_basis_token(declared)
    if declared is None:
        raise ValueError(
            "STOCK_HFQ_PRICE_BASIS_MISSING: 个股相对强弱必须显式提供后复权（HFQ）序列标记，"
            "禁止使用未复权或前复权序列。"
        )
    if _normalize_price_basis_token(declared) != "HFQ":
        raise ValueError(
            "STOCK_HFQ_PRICE_BASIS_REQUIRED: 个股相对强弱仅接受后复权（HFQ）序列，"
            f"实际标记为 {declared!r}。"
        )
    return "HFQ"


# ---------------------------------------------------------------------------
# Small numeric helpers
# ---------------------------------------------------------------------------


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        val = float(value)
        if math.isnan(val) or math.isinf(val):
            return None
        return val
    text = str(value).strip()
    if not text or text.upper() in {"NONE", "NAN", "NULL", "UNKNOWN"}:
        return None
    try:
        val = float(text)
    except ValueError:
        return None
    if math.isnan(val) or math.isinf(val):
        return None
    return val


def _interp(anchors: Sequence[Sequence[float]], x: float) -> float:
    """Piecewise-linear interpolation clipped to [0, 100]."""

    pts = sorted((float(a), float(b)) for a, b in anchors)
    if not pts:
        return 50.0
    if x <= pts[0][0]:
        value = pts[0][1]
    elif x >= pts[-1][0]:
        value = pts[-1][1]
    else:
        value = pts[-1][1]
        for (x0, y0), (x1, y1) in zip(pts, pts[1:], strict=False):
            if x0 <= x <= x1:
                if x1 == x0:
                    value = y1
                else:
                    t = (x - x0) / (x1 - x0)
                    value = y0 + t * (y1 - y0)
                break
    return max(0.0, min(100.0, value))


def _weighted_available(parts: Sequence[tuple[float | None, float]]) -> float:
    """Weighted average over available components; 50 when none available."""

    total_w = 0.0
    acc = 0.0
    for score, weight in parts:
        if score is None or weight <= 0:
            continue
        acc += float(score) * float(weight)
        total_w += float(weight)
    if total_w <= 0:
        return 50.0
    return max(0.0, min(100.0, acc / total_w))


def _rolling_mean(values: Sequence[float], window: int) -> list[float | None]:
    n = len(values)
    out: list[float | None] = [None] * n
    if window <= 0:
        return out
    running = 0.0
    for i, val in enumerate(values):
        running += val
        if i >= window:
            running -= values[i - window]
        if i >= window - 1:
            out[i] = running / window
    return out


def _governance_fields() -> dict[str, Any]:
    return {
        **GOVERNANCE_LABELS,
        "governance": dict(GOVERNANCE_LABELS),
    }


# ---------------------------------------------------------------------------
# Bar normalization and alignment (strict causality)
# ---------------------------------------------------------------------------


def normalize_bars(
    bars: Sequence[Mapping[str, Any]] | None,
    as_of: str | None = None,
) -> list[dict[str, Any]]:
    """Normalize bars to sorted dicts, truncated strictly to ``<= as_of``."""

    if not bars:
        return []
    by_date: dict[str, dict[str, Any]] = {}
    cutoff = str(as_of)[:10] if as_of else None
    for raw in bars:
        if not isinstance(raw, Mapping):
            continue
        date = str(raw.get("date", ""))[:10]
        if len(date) != 10:
            continue
        if cutoff is not None and date > cutoff:
            continue
        close = _to_float(raw.get("close"))
        if close is None:
            continue
        high_raw = _to_float(raw.get("high"))
        low_raw = _to_float(raw.get("low"))
        high = high_raw if high_raw is not None else close
        low = low_raw if low_raw is not None else close
        open_ = _to_float(raw.get("open"))
        if open_ is None:
            open_ = close
        one_word = bool(high_raw is not None and low_raw is not None and abs(high - low) < _EPS)
        volume = _to_float(raw.get("volume"))
        amount = _to_float(raw.get("amount"))
        by_date[date] = {
            "date": date,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
            "amount": amount,
            "one_word": one_word,
        }
    return [by_date[d] for d in sorted(by_date)]


def _align_series(
    target_bars: Sequence[Mapping[str, Any]],
    benchmark_bars: Sequence[Mapping[str, Any]],
    as_of: str | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    target = normalize_bars(target_bars, as_of)
    bench = normalize_bars(benchmark_bars, as_of)
    bench_by_date = {bar["date"]: bar for bar in bench}
    aligned_t: list[dict[str, Any]] = []
    aligned_b: list[dict[str, Any]] = []
    for bar in target:
        other = bench_by_date.get(bar["date"])
        if other is not None:
            aligned_t.append(bar)
            aligned_b.append(other)
    return aligned_t, aligned_b


# ---------------------------------------------------------------------------
# Drawdown wave detection (dim1 / dim2 shared)
# ---------------------------------------------------------------------------


def _drawdown_episodes(
    closes: Sequence[float],
    min_dd: float,
    min_days: int,
) -> list[dict[str, Any]]:
    """Return benchmark drawdown episodes with depth >= min_dd and length >= min_days."""

    n = len(closes)
    episodes: list[dict[str, Any]] = []
    if n < 2:
        return episodes
    peak = 0
    i = 1
    in_ep = False
    ep_peak = 0
    ep_trough = 0
    while i < n:
        if not in_ep:
            if closes[i] >= closes[peak]:
                peak = i
            elif closes[peak] > 0 and closes[i] / closes[peak] - 1.0 <= -min_dd:
                in_ep = True
                ep_peak = peak
                ep_trough = i
        else:
            if closes[i] < closes[ep_trough]:
                ep_trough = i
            if closes[i] >= closes[ep_peak]:
                if ep_trough - ep_peak >= min_days:
                    episodes.append(
                        {
                            "peak": ep_peak,
                            "trough": ep_trough,
                            "recovery": i,
                            "drawdown": closes[ep_trough] / closes[ep_peak] - 1.0,
                        }
                    )
                in_ep = False
                peak = i
        i += 1
    if in_ep and ep_trough - ep_peak >= min_days:
        episodes.append(
            {
                "peak": ep_peak,
                "trough": ep_trough,
                "recovery": None,
                "drawdown": closes[ep_trough] / closes[ep_peak] - 1.0,
            }
        )
    return episodes


def _largest_drawdown_segment(
    closes: Sequence[float],
    min_days: int,
) -> dict[str, Any] | None:
    """Largest peak-to-trough drawdown segment, used only when no >=5% wave exists."""

    n = len(closes)
    if n < 2:
        return None
    running_peak = 0
    best_peak = 0
    best_trough = 0
    best_dd = 0.0
    for i in range(1, n):
        if closes[i] >= closes[running_peak]:
            running_peak = i
            continue
        if closes[running_peak] > 0:
            dd = closes[i] / closes[running_peak] - 1.0
            if dd < best_dd:
                best_dd = dd
                best_peak = running_peak
                best_trough = i
    if best_trough - best_peak < min_days:
        return None
    return {
        "peak": best_peak,
        "trough": best_trough,
        "recovery": None,
        "drawdown": best_dd,
    }


# ---------------------------------------------------------------------------
# Dimension computations
# ---------------------------------------------------------------------------


def _compute_dim1(
    t_close: Sequence[float],
    b_close: Sequence[float],
    config: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any] | None, int]:
    """Downside resilience. Returns (dimension, selected_wave, window_start)."""

    windows = config["windows"]
    scoring = config["scoring"]["dim1"]
    lookback = int(windows["dim1_lookback_days"])
    n = len(t_close)
    start = max(0, n - lookback)
    tw = list(t_close[start:])
    bw = list(b_close[start:])
    min_dd = float(windows["dim1_min_wave_drawdown"])
    min_days = int(windows["dim1_min_wave_days"])

    episodes = _drawdown_episodes(bw, min_dd, min_days)
    if not episodes:
        fallback = _largest_drawdown_segment(bw, min_days)
        episodes = [fallback] if fallback is not None else []
    episodes_global = [
        {
            **ep,
            "peak": ep["peak"] + start,
            "trough": ep["trough"] + start,
        }
        for ep in episodes
    ]
    selected_wave = episodes_global[-1] if episodes_global else None

    captures: list[float] = []
    episode_details: list[dict[str, Any]] = []
    for ep in episodes:
        bret = bw[ep["trough"]] / bw[ep["peak"]] - 1.0
        tret = tw[ep["trough"]] / tw[ep["peak"]] - 1.0
        if bret < 0:
            cap = tret / bret
            captures.append(cap)
            episode_details.append(
                {
                    "peak_date_offset": int(ep["peak"]),
                    "trough_date_offset": int(ep["trough"]),
                    "benchmark_ret": round(bret, 6),
                    "target_ret": round(tret, 6),
                    "downside_capture": round(cap, 4),
                }
            )
    downside_capture = sum(captures) / len(captures) if captures else None
    capture_score = (
        _interp(scoring["capture_anchors"], downside_capture)
        if downside_capture is not None
        else None
    )

    crash_threshold = float(windows["dim1_crash_day_threshold"])
    crash_count = 0
    wins = 0
    excess_list: list[float] = []
    for i in range(1, len(tw)):
        if bw[i - 1] <= 0:
            continue
        bret = bw[i] / bw[i - 1] - 1.0
        if bret <= crash_threshold:
            crash_count += 1
            tret = tw[i] / tw[i - 1] - 1.0 if tw[i - 1] > 0 else 0.0
            excess = tret - bret
            excess_list.append(excess)
            if tret > bret:
                wins += 1
    crash_day_win_rate = wins / crash_count if crash_count > 0 else None
    crash_day_avg_excess = sum(excess_list) / len(excess_list) if excess_list else None
    crash_score: float | None = None
    if crash_day_win_rate is not None and crash_day_avg_excess is not None:
        win_component = crash_day_win_rate * 100.0
        excess_component = max(
            0.0,
            min(
                100.0,
                50.0 + crash_day_avg_excess * float(scoring["crash_excess_scale"]),
            ),
        )
        crash_score = (
            float(scoring["crash_win_weight"]) * win_component
            + float(scoring["crash_excess_weight"]) * excess_component
        )

    score = _weighted_available(
        [
            (capture_score, float(scoring["capture_weight"])),
            (crash_score, float(scoring["crash_weight"])),
        ]
    )
    threshold = float(config["dim_pass_threshold"])
    details = {
        "lookback_bars": len(tw),
        "episodes_count": len(episodes),
        "downside_capture": round(downside_capture, 4) if downside_capture is not None else None,
        "downside_capture_score": round(capture_score, 2) if capture_score is not None else None,
        "crash_days_count": crash_count,
        "crash_day_win_rate": round(crash_day_win_rate, 4)
        if crash_day_win_rate is not None
        else None,
        "crash_day_avg_excess": round(crash_day_avg_excess, 4)
        if crash_day_avg_excess is not None
        else None,
        "crash_day_score": round(crash_score, 2) if crash_score is not None else None,
        "episodes": episode_details,
        "selected_wave": {
            "peak_index": int(selected_wave["peak"]),
            "trough_index": int(selected_wave["trough"]),
            "drawdown": round(float(selected_wave["drawdown"]), 4),
        }
        if selected_wave is not None
        else None,
    }
    dim = {
        "score": round(score, 2),
        "pass": bool(score >= threshold),
        "weight": float(config["dimension_weights"]["dim1_downside_resilience"]),
        "details": details,
    }
    return dim, selected_wave, start


def _compute_dim2(
    t_close: Sequence[float],
    b_close: Sequence[float],
    t_one_word: Sequence[bool],
    t_ma20: Sequence[float | None],
    b_ma20: Sequence[float | None],
    selected_wave: Mapping[str, Any] | None,
    config: Mapping[str, Any],
) -> dict[str, Any]:
    """Lead speed: bottom lead, MA20 reclaim lead, recovery ratio difference."""

    windows = config["windows"]
    scoring = config["scoring"]["dim2"]
    lookback = int(windows["dim2_lookback_days"])
    min_bars = int(windows["dim2_min_bars"])
    n = len(t_close)
    start = max(0, n - lookback)
    window_bars = n - start
    threshold = float(config["dim_pass_threshold"])

    if window_bars < min_bars:
        return {
            "score": 50.0,
            "pass": False,
            "weight": float(config["dimension_weights"]["dim2_lead_speed"]),
            "details": {
                "insufficient_history": True,
                "window_bars": window_bars,
                "min_bars_required": min_bars,
            },
        }

    tw = t_close[start:]
    bw = b_close[start:]
    valid_t_idx = [j for j in range(len(tw)) if not t_one_word[start + j]]
    if not valid_t_idx:
        valid_t_idx = list(range(len(tw)))
    t_min_j = min(valid_t_idx, key=lambda j: (tw[j], j))
    b_min_j = min(range(len(bw)), key=lambda j: (bw[j], j))
    bottom_lead_days = int(b_min_j - t_min_j)

    def _streak(closes: Sequence[float], ma: Sequence[float | None]) -> int:
        streak = 0
        for i in range(len(closes) - 1, -1, -1):
            ma_val = ma[i]
            if ma_val is None:
                break
            if closes[i] > ma_val:
                streak += 1
            else:
                break
        return streak

    t_streak = _streak(t_close, t_ma20)
    b_streak = _streak(b_close, b_ma20)
    reclaim_ma20_lead_days = int(t_streak - b_streak)

    if selected_wave is not None:
        peak_idx = int(selected_wave["peak"])
        trough_idx = int(selected_wave["trough"])
        t_denom = t_close[peak_idx] - t_close[trough_idx]
        b_denom = b_close[peak_idx] - b_close[trough_idx]
        t_rec = (t_close[-1] - t_close[trough_idx]) / t_denom if t_denom > 0 else 0.0
        b_rec = (b_close[-1] - b_close[trough_idx]) / b_denom if b_denom > 0 else 0.0
    else:

        def _range_recovery(closes: Sequence[float]) -> float:
            lo = min(closes[start:])
            hi = max(closes[start:])
            if hi <= lo:
                return 0.0
            return (closes[-1] - lo) / (hi - lo)

        t_rec = _range_recovery(t_close)
        b_rec = _range_recovery(b_close)

    recovery_ratio_diff = float(t_rec - b_rec)

    bottom_score = _interp(scoring["bottom_lead_anchors"], float(bottom_lead_days))
    reclaim_score = _interp(scoring["reclaim_lead_anchors"], float(reclaim_ma20_lead_days))
    recovery_score = _interp(scoring["recovery_diff_anchors"], recovery_ratio_diff)
    score = _weighted_available(
        [
            (bottom_score, float(scoring["bottom_weight"])),
            (reclaim_score, float(scoring["reclaim_weight"])),
            (recovery_score, float(scoring["recovery_weight"])),
        ]
    )
    details = {
        "lookback_bars": window_bars,
        "bottom_lead_days": bottom_lead_days,
        "bottom_lead_score": round(bottom_score, 2),
        "reclaim_ma20_lead_days": reclaim_ma20_lead_days,
        "target_ma20_streak": int(t_streak),
        "benchmark_ma20_streak": int(b_streak),
        "reclaim_lead_score": round(reclaim_score, 2),
        "target_recovery_ratio": round(float(t_rec), 4),
        "benchmark_recovery_ratio": round(float(b_rec), 4),
        "recovery_ratio_diff": round(recovery_ratio_diff, 4),
        "recovery_diff_score": round(recovery_score, 2),
    }
    return {
        "score": round(score, 2),
        "pass": bool(score >= threshold),
        "weight": float(config["dimension_weights"]["dim2_lead_speed"]),
        "details": details,
    }


def _compute_dim3(
    t_close: Sequence[float],
    b_close: Sequence[float],
    config: Mapping[str, Any],
) -> dict[str, Any]:
    """Upside elasticity: upside capture plus 20d/60d excess returns."""

    windows = config["windows"]
    scoring = config["scoring"]["dim3"]
    lookback = int(windows["dim3_lookback_days"])
    min_gain = float(windows["dim3_min_benchmark_gain"])
    short_n = int(windows["dim3_excess_short_days"])
    long_n = int(windows["dim3_excess_long_days"])
    n = len(t_close)
    start = max(0, n - lookback)
    threshold = float(config["dim_pass_threshold"])

    bw = b_close[start:]
    b_low_j = min(range(len(bw)), key=lambda j: (bw[j], j))
    b_low_idx = start + b_low_j
    bench_ret = b_close[-1] / b_close[b_low_idx] - 1.0 if b_close[b_low_idx] > 0 else 0.0
    upside_capture: float | None = None
    capture_score: float | None = None
    if bench_ret >= min_gain and b_close[b_low_idx] > 0:
        target_ret = t_close[-1] / t_close[b_low_idx] - 1.0 if t_close[b_low_idx] > 0 else 0.0
        upside_capture = target_ret / bench_ret
        capture_score = _interp(scoring["capture_anchors"], upside_capture)

    def _excess(days: int) -> float | None:
        if n < days + 1:
            return None
        if t_close[-days - 1] <= 0 or b_close[-days - 1] <= 0:
            return None
        t_ret = t_close[-1] / t_close[-days - 1] - 1.0
        b_ret = b_close[-1] / b_close[-days - 1] - 1.0
        return t_ret - b_ret

    excess_short = _excess(short_n)
    excess_long = _excess(long_n)
    short_score = (
        _interp(scoring["excess_short_anchors"], excess_short) if excess_short is not None else None
    )
    long_score = (
        _interp(scoring["excess_long_anchors"], excess_long) if excess_long is not None else None
    )
    score = _weighted_available(
        [
            (capture_score, float(scoring["capture_weight"])),
            (short_score, float(scoring["excess_short_weight"])),
            (long_score, float(scoring["excess_long_weight"])),
        ]
    )
    details = {
        "lookback_bars": len(bw),
        "benchmark_low_date_offset": int(b_low_idx),
        "benchmark_rebound_ret": round(bench_ret, 6),
        "upside_capture": round(upside_capture, 4) if upside_capture is not None else None,
        "upside_capture_score": round(capture_score, 2) if capture_score is not None else None,
        "excess_20d": round(excess_short, 6) if excess_short is not None else None,
        "excess_20d_score": round(short_score, 2) if short_score is not None else None,
        "excess_60d": round(excess_long, 6) if excess_long is not None else None,
        "excess_60d_score": round(long_score, 2) if long_score is not None else None,
    }
    return {
        "score": round(score, 2),
        "pass": bool(score >= threshold),
        "weight": float(config["dimension_weights"]["dim3_upside_elasticity"]),
        "details": details,
    }


def _compute_dim4(
    dates: Sequence[str],
    t_bars: Sequence[Mapping[str, Any]],
    b_close: Sequence[float],
    config: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    """RS curve structure and early-new-high detection."""

    windows = config["windows"]
    scoring = config["scoring"]["dim4"]
    guard = config["guardrails"]
    n = len(dates)
    threshold = float(config["dim_pass_threshold"])
    short_n = int(windows["dim4_rs_high_short_days"])
    long_n = int(windows["dim4_rs_high_long_days"])
    scan_n = int(windows["dim4_early_scan_days"])
    recent_n = int(windows["dim4_early_recent_days"])
    ma_window = int(windows["ma20_window"])
    gap_min = float(guard["rs_early_price_gap_from_high_min"])
    gap_max = float(guard["rs_early_price_gap_from_high_max"])

    t_close = [float(bar["close"]) for bar in t_bars]
    t_high = [float(bar["high"]) for bar in t_bars]
    t_one_word = [bool(bar["one_word"]) for bar in t_bars]

    if n == 0 or t_close[0] <= 0 or b_close[0] <= 0:
        empty_metrics = {
            "rs_value": None,
            "rs_ma20_value": None,
            "rs_above_ma20": False,
            "rs_ma20_slope_up": False,
            "rs_new_high_60d": False,
            "rs_new_high_120d": False,
            "rs_early_new_high_today": False,
            "price_gap_from_high": None,
            "first_rs_early_high_date": None,
            "first_rs_early_high_lead_days": None,
            "rs_early_recent": False,
        }
        dim = {
            "score": 50.0,
            "pass": False,
            "weight": float(config["dimension_weights"]["dim4_rs_structure"]),
            "details": {"insufficient_history": True, **empty_metrics},
        }
        return dim, empty_metrics, []

    rs = [(t_close[i] / t_close[0]) / (b_close[i] / b_close[0]) * 100.0 for i in range(n)]
    rs_ma = _rolling_mean(rs, ma_window)

    rs_above_ma20 = bool(rs_ma[-1] is not None and rs[-1] > float(rs_ma[-1]))
    slope_up = False
    if len(rs_ma) >= 2 and rs_ma[-1] is not None:
        if len(rs_ma) >= 6 and rs_ma[-6] is not None:
            slope_up = bool(rs_ma[-1] > rs_ma[-6])
        elif rs_ma[-2] is not None:
            slope_up = bool(rs_ma[-1] > rs_ma[-2])

    def _rs_new_high(idx: int, look: int) -> bool:
        if idx <= 0:
            return False
        prior = rs[max(0, idx - look) : idx]
        if not prior:
            return False
        return bool(rs[idx] > max(prior) + _EPS)

    rs_new_high_60 = bool(n >= short_n and _rs_new_high(n - 1, short_n))
    rs_high_60 = max(rs[-short_n:]) if n >= short_n else None
    rs_new_high_120 = bool(n >= long_n and _rs_new_high(n - 1, long_n))

    def _price_gap(idx: int, look: int) -> float | None:
        if idx < look:
            return None
        prior_high = max(t_high[idx - look : idx])
        if prior_high <= 0:
            return None
        return t_close[idx] / prior_high - 1.0

    price_gap_today = _price_gap(n - 1, short_n)
    early_today = bool(
        rs_new_high_60
        and not t_one_word[-1]
        and price_gap_today is not None
        and gap_min <= price_gap_today < gap_max
    )

    first_idx: int | None = None
    scan_start = max(short_n, n - scan_n)
    for t in range(scan_start, n):
        if t_one_word[t]:
            continue
        if not _rs_new_high(t, short_n):
            continue
        gap_t = _price_gap(t, short_n)
        if gap_t is None:
            continue
        if gap_min <= gap_t < gap_max:
            first_idx = t
            break

    first_date: str | None = dates[first_idx] if first_idx is not None else None
    lead_days: int | None = None
    if first_idx is not None:
        lead_days = n - 1 - first_idx
        for j in range(first_idx + 1, n):
            if j < short_n:
                continue
            prior_high = max(t_high[j - short_n : j])
            if prior_high > 0 and t_close[j] >= prior_high - _EPS:
                lead_days = j - first_idx
                break

    early_recent = bool(early_today or (first_idx is not None and (n - 1 - first_idx) < recent_n))

    above_score = 100.0 if rs_above_ma20 else 25.0
    slope_score = 100.0 if slope_up else 30.0
    if rs_new_high_60:
        nh_short_score = 100.0
    elif rs_high_60 is not None and rs[-1] >= 0.95 * rs_high_60:
        nh_short_score = 60.0
    else:
        nh_short_score = 30.0
    nh_long_score = 100.0 if rs_new_high_120 else 40.0
    if early_today:
        early_score = 100.0
    elif first_idx is not None and (n - 1 - first_idx) < recent_n:
        early_score = 85.0
    elif first_idx is not None:
        early_score = 65.0
    else:
        early_score = 40.0

    score = _weighted_available(
        [
            (above_score, float(scoring["above_weight"])),
            (slope_score, float(scoring["slope_weight"])),
            (nh_short_score, float(scoring["nh_short_weight"])),
            (nh_long_score, float(scoring["nh_long_weight"])),
            (early_score, float(scoring["early_weight"])),
        ]
    )

    metrics = {
        "rs_value": round(float(rs[-1]), 4),
        "rs_ma20_value": round(float(rs_ma[-1]), 4) if rs_ma[-1] is not None else None,
        "rs_above_ma20": rs_above_ma20,
        "rs_ma20_slope_up": slope_up,
        "rs_new_high_60d": rs_new_high_60,
        "rs_new_high_120d": rs_new_high_120,
        "rs_early_new_high_today": early_today,
        "price_gap_from_high": round(price_gap_today, 6) if price_gap_today is not None else None,
        "first_rs_early_high_date": first_date,
        "first_rs_early_high_lead_days": int(lead_days) if lead_days is not None else None,
        "rs_early_recent": early_recent,
    }
    details = {
        "components": {
            "rs_above_ma20_score": above_score,
            "rs_ma20_slope_up_score": slope_score,
            "rs_new_high_60d_score": nh_short_score,
            "rs_new_high_120d_score": nh_long_score,
            "rs_early_score": early_score,
        },
        **metrics,
    }
    dim = {
        "score": round(score, 2),
        "pass": bool(score >= threshold),
        "weight": float(config["dimension_weights"]["dim4_rs_structure"]),
        "details": details,
    }

    tail_n = int(windows["rs_series_tail_days"])
    tail_start = max(0, n - tail_n)
    t0 = t_close[0]
    b0 = b_close[0]
    tail: list[dict[str, Any]] = []
    for i in range(tail_start, n):
        ma_val = rs_ma[i]
        tail.append(
            {
                "date": dates[i],
                "target_nav": round(t_close[i] / t0 * 100.0, 4),
                "benchmark_nav": round(b_close[i] / b0 * 100.0, 4),
                "rs_line": round(rs[i], 4),
                "rs_ma20": round(float(ma_val), 4) if ma_val is not None else None,
            }
        )
    return dim, metrics, tail


# ---------------------------------------------------------------------------
# Composite resonance, stage classification and public analysis API
# ---------------------------------------------------------------------------


def compute_composite(
    scores: Mapping[str, float],
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Combine four dimension scores with the resonance confidence multiplier."""

    cfg = config if config is not None else _default_config()
    weights = cfg["dimension_weights"]
    total_w = sum(float(weights[key]) for key in DIM_KEYS)
    if total_w <= 0:
        raise ValueError("dimension weights sum must be positive")
    base = sum(float(scores[key]) * float(weights[key]) for key in DIM_KEYS) / total_w
    threshold = float(cfg["dim_pass_threshold"])
    satisfied = sum(1 for key in DIM_KEYS if float(scores[key]) >= threshold)
    resonance = cfg["resonance_confidence"][str(satisfied)]
    multiplier = float(resonance["multiplier"])
    confidence_cn = str(resonance["confidence_cn"])
    assert_no_unsourced_actor_claims(confidence_cn)
    composite = min(100.0, round(base * multiplier, 2))
    return {
        "weighted_base_score": round(base, 2),
        "satisfied_dims_count": int(satisfied),
        "resonance": {
            "multiplier": multiplier,
            "confidence_code": str(resonance["confidence_code"]),
            "confidence_cn": confidence_cn,
        },
        "composite_score": composite,
    }


def is_low_activity_stock(
    *,
    is_sector: bool,
    avg20_amount_cny: float | None,
    dim1_pass: bool,
    satisfied_dims_count: int,
    dim3_score: float,
    config: Mapping[str, Any] | None = None,
) -> bool:
    """Cold/illiquid pseudo-resilience guardrail (stocks only).

    Fires only when the stock actually carries turnover data and its 20-day
    average amount is below ``min_avg20_amount_cny``.  Liquid stocks that merely
    defend without upside elasticity are classified separately as
    ``DEFENSIVE_NO_ELASTICITY`` rather than being mislabelled as "cold".
    """

    if is_sector:
        return False
    cfg = config if config is not None else _default_config()
    guard = cfg["guardrails"]
    if avg20_amount_cny is None:
        return False
    return float(avg20_amount_cny) < float(guard["min_avg20_amount_cny"])


def classify_stage(
    *,
    dim_scores: Mapping[str, float],
    satisfied_dims_count: int,
    weighted_base_score: float,
    above_ma20: bool,
    bias_ma20: float | None,
    early_high_recent: bool,
    is_sector: bool,
    low_activity: bool,
    config: Mapping[str, Any] | None = None,
) -> str:
    """Return the RS stage code for a computed set of dimension scores."""

    cfg = config if config is not None else _default_config()
    rules = cfg["stage_rules"]
    guard = cfg["guardrails"]
    threshold = float(cfg["dim_pass_threshold"])
    early_max_bias = float(guard["early_leader_max_bias_ma20"])

    if low_activity:
        return "LOW_ACTIVITY_PSEUDO_RESILIENCE"

    dim1_pass = float(dim_scores["dim1_downside_resilience"]) >= threshold
    dim2_pass = float(dim_scores["dim2_lead_speed"]) >= threshold
    dim3_pass = float(dim_scores["dim3_upside_elasticity"]) >= threshold
    dim4_pass = float(dim_scores["dim4_rs_structure"]) >= threshold
    # Liquid (or amount-unknown) stock that only defends on dim1 with weak
    # upside elasticity is "defensive", not "cold/illiquid".
    if (
        not is_sector
        and dim1_pass
        and not dim2_pass
        and not dim3_pass
        and not dim4_pass
        and float(dim_scores["dim3_upside_elasticity"])
        < float(rules["pseudo_resilience_max_dim3_score"])
    ):
        return "DEFENSIVE_NO_ELASTICITY"
    min_dims = int(rules["early_leader_min_dims"])
    min_dims_early = int(rules["early_leader_min_dims_with_early_high"])
    extended_dims = int(rules["extended_leader_min_dims"])

    early_combo = satisfied_dims_count >= min_dims or (
        satisfied_dims_count >= min_dims_early and bool(early_high_recent)
    )
    if early_combo:
        if above_ma20 and bias_ma20 is not None and float(bias_ma20) < early_max_bias:
            return "RS_EARLY_LEADER"
        if (
            satisfied_dims_count >= extended_dims
            and bias_ma20 is not None
            and float(bias_ma20) >= early_max_bias
        ):
            return "RS_EXTENDED_LEADER"
        if (dim1_pass or dim2_pass) and not above_ma20:
            return "RS_LEFT_SIDE_RESILIENT"
    if (dim1_pass or dim2_pass) and not above_ma20:
        return "RS_LEFT_SIDE_RESILIENT"
    if float(weighted_base_score) < float(rules["laggard_base_score_below"]):
        return "RS_LAGGARD"
    return "RS_NEUTRAL"


def _avg20_amount(
    bars: Sequence[Mapping[str, Any]],
    window: int,
    min_obs: int,
    is_sector: bool,
) -> tuple[float | None, str]:
    recent = list(bars[-window:]) if window > 0 else []
    values = [float(bar["amount"]) for bar in recent if bar.get("amount") is not None]
    if len(values) >= min_obs:
        status = "COMPUTED_SECTOR_INDEX_TURNOVER" if is_sector else "COMPUTED"
        return sum(values) / len(values), status
    return None, "AMOUNT_NOT_PROVIDED"


def analyze_relative_strength(
    target_bars: Sequence[Mapping[str, Any]],
    benchmark_bars: Sequence[Mapping[str, Any]],
    *,
    as_of: str | None = None,
    config: Mapping[str, Any] | None = None,
    is_sector: bool = False,
    symbol: str = "",
    name: str = "",
    benchmark_code: str = "",
    benchmark_name: str = "",
    price_basis: str | None = None,
) -> dict[str, Any]:
    """Run the four-dimension comparative relative strength analysis."""

    cfg = config if config is not None else _default_config()
    if cfg is _default_config():
        validated = cfg
    else:
        validated = validate_relative_strength_config(cfg)
    windows = validated["windows"]
    resolved_basis = validate_price_basis(
        target_bars,
        is_sector=is_sector,
        price_basis=price_basis,
        config=validated,
    )

    aligned_t, aligned_b = _align_series(target_bars, benchmark_bars, as_of)
    n = len(aligned_t)
    stage_labels = validated["stage_labels"]
    if n < 2:
        insufficient_payload: dict[str, Any] = {
            **_governance_fields(),
            "symbol": symbol,
            "name": name,
            "is_sector": bool(is_sector),
            "benchmark_code": benchmark_code,
            "benchmark_name": benchmark_name,
            "as_of": str(as_of)[:10] if as_of else None,
            "price_basis": resolved_basis,
            "bars_aligned": n,
            "aligned_start": aligned_t[0]["date"] if aligned_t else None,
            "aligned_end": aligned_t[-1]["date"] if aligned_t else None,
            "insufficient_data": True,
            "dimensions": {},
            "weighted_base_score": 0.0,
            "satisfied_dims_count": 0,
            "resonance": {
                "multiplier": float(validated["resonance_confidence"]["0"]["multiplier"]),
                "confidence_code": str(validated["resonance_confidence"]["0"]["confidence_code"]),
                "confidence_cn": str(validated["resonance_confidence"]["0"]["confidence_cn"]),
            },
            "composite_score": 0.0,
            "rs_stage": "RS_LAGGARD",
            "rs_stage_cn": stage_labels["RS_LAGGARD"],
            "rs_metrics": {},
            "rs_series_tail": [],
        }
        insufficient_payload["signal_vector"] = adapt_relative_strength(
            insufficient_payload
        ).to_dict()
        return insufficient_payload

    dates = [bar["date"] for bar in aligned_t]
    t_close = [float(bar["close"]) for bar in aligned_t]
    b_close = [float(bar["close"]) for bar in aligned_b]
    t_one_word = [bool(bar["one_word"]) for bar in aligned_t]
    ma_window = int(windows["ma20_window"])
    t_ma20 = _rolling_mean(t_close, ma_window)
    b_ma20 = _rolling_mean(b_close, ma_window)

    dim1, selected_wave, _ = _compute_dim1(t_close, b_close, validated)
    dim2 = _compute_dim2(t_close, b_close, t_one_word, t_ma20, b_ma20, selected_wave, validated)
    dim3 = _compute_dim3(t_close, b_close, validated)
    dim4, rs_metrics, rs_tail = _compute_dim4(dates, aligned_t, b_close, validated)

    dimensions = {
        "dim1_downside_resilience": dim1,
        "dim2_lead_speed": dim2,
        "dim3_upside_elasticity": dim3,
        "dim4_rs_structure": dim4,
    }
    dim_scores = {key: float(dimensions[key]["score"]) for key in DIM_KEYS}
    composite = compute_composite(dim_scores, validated)

    avg20_amount, amount_status = _avg20_amount(
        aligned_t,
        int(windows["amount_window_days"]),
        int(windows["amount_min_obs"]),
        is_sector,
    )
    low_activity = is_low_activity_stock(
        is_sector=is_sector,
        avg20_amount_cny=avg20_amount,
        dim1_pass=bool(dim1["pass"]),
        satisfied_dims_count=int(composite["satisfied_dims_count"]),
        dim3_score=float(dim3["score"]),
        config=validated,
    )

    last_ma20 = t_ma20[-1]
    bias_ma20 = (
        t_close[-1] / float(last_ma20) - 1.0
        if last_ma20 is not None and float(last_ma20) > 0
        else None
    )
    above_ma20 = bool(last_ma20 is not None and t_close[-1] > float(last_ma20))

    stage = classify_stage(
        dim_scores=dim_scores,
        satisfied_dims_count=int(composite["satisfied_dims_count"]),
        weighted_base_score=float(composite["weighted_base_score"]),
        above_ma20=above_ma20,
        bias_ma20=bias_ma20,
        early_high_recent=bool(rs_metrics.get("rs_early_recent")),
        is_sector=is_sector,
        low_activity=low_activity,
        config=validated,
    )
    stage_cn = str(stage_labels[stage])
    assert_no_unsourced_actor_claims(stage_cn)

    lookback_120 = int(windows["dim1_lookback_days"])
    one_word_recent = sum(1 for flag in t_one_word[-lookback_120:] if flag)
    one_word_total = sum(1 for flag in t_one_word if flag)

    result: dict[str, Any] = {
        **_governance_fields(),
        "symbol": symbol,
        "name": name,
        "is_sector": bool(is_sector),
        "benchmark_code": benchmark_code,
        "benchmark_name": benchmark_name,
        "as_of": dates[-1],
        "price_basis": resolved_basis,
        "aligned_start": dates[0],
        "aligned_end": dates[-1],
        "bars_aligned": n,
        "insufficient_data": False,
        "close": round(float(t_close[-1]), 4),
        "ma20": round(float(last_ma20), 4) if last_ma20 is not None else None,
        "bias_ma20": round(float(bias_ma20), 6) if bias_ma20 is not None else None,
        "above_ma20": above_ma20,
        "avg20_amount_cny": round(float(avg20_amount), 2) if avg20_amount is not None else None,
        "amount_status": amount_status,
        "low_activity_flag": bool(low_activity),
        "one_word_days_count": int(one_word_recent),
        "one_word_days_total": int(one_word_total),
        "dimensions": dimensions,
        "dimension_labels_cn": dict(DIM_LABELS_CN),
        "weighted_base_score": composite["weighted_base_score"],
        "satisfied_dims_count": composite["satisfied_dims_count"],
        "resonance": composite["resonance"],
        "composite_score": composite["composite_score"],
        "rs_stage": stage,
        "rs_stage_cn": stage_cn,
        "rs_metrics": rs_metrics,
        "rs_series_tail": rs_tail,
    }
    result["signal_vector"] = adapt_relative_strength(result).to_dict()
    return result


# ---------------------------------------------------------------------------
# Peer ranking and dual-layer combination
# ---------------------------------------------------------------------------


def rank_peer_group(results: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Attach cross-sectional percentile rank (0-100) to a peer group."""

    items = [dict(r) for r in results]
    n = len(items)
    if n == 0:
        return []
    scores = [float(r.get("composite_score") or 0.0) for r in items]
    for item, score in zip(items, scores, strict=True):
        greater = sum(1 for s in scores if s > score + _EPS)
        rank = 1 + greater
        if n == 1:
            percentile = 50.0
        else:
            percentile = (n - rank) / (n - 1) * 100.0
        item["peer_rank"] = int(rank)
        item["peer_count"] = int(n)
        item["peer_percentile"] = round(percentile, 2)
    items.sort(key=lambda r: (-float(r.get("composite_score") or 0.0), str(r.get("symbol", ""))))
    for idx, item in enumerate(items, start=1):
        item["peer_order"] = idx
    return items


def combine_sector_and_stock_rs(
    stock_vs_market: Mapping[str, Any],
    stock_vs_sector: Mapping[str, Any],
    sector_vs_market: Mapping[str, Any],
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Combine sector-vs-market and stock-vs-sector layers into one label."""

    cfg = config if config is not None else _default_config()
    labels = cfg["dual_layer_labels"]
    threshold = float(cfg["dim_pass_threshold"])
    weak_threshold = float(cfg.get("dual_layer_weak_threshold", 40.0))
    weak_stages = {"RS_LAGGARD", "LOW_ACTIVITY_PSEUDO_RESILIENCE"}
    non_strong_stages = weak_stages | {"DEFENSIVE_NO_ELASTICITY"}

    def _score(res: Mapping[str, Any]) -> float:
        return float(res.get("composite_score") or 0.0)

    def _stage(res: Mapping[str, Any]) -> str:
        return str(res.get("rs_stage") or "")

    def _strong(res: Mapping[str, Any]) -> bool:
        return _score(res) >= threshold and _stage(res) not in non_strong_stages

    def _weak(res: Mapping[str, Any]) -> bool:
        return _score(res) < weak_threshold or _stage(res) in weak_stages

    sector_score = _score(sector_vs_market)
    stock_sector_score = _score(stock_vs_sector)
    stock_market_score = _score(stock_vs_market)
    sector_strong = _strong(sector_vs_market)
    sector_weak = _weak(sector_vs_market)
    stock_sector_strong = _strong(stock_vs_sector)
    stock_market_strong = _strong(stock_vs_market)
    stock_sector_weak = _weak(stock_vs_sector)
    stock_market_weak = _weak(stock_vs_market)

    if sector_strong and stock_sector_strong:
        code = "DUAL_STRONG_RESONANCE"
        rationale = "板块相对全A走强，个股相对板块同步走强，双层共振。"
    elif (not sector_strong) and stock_market_strong and not stock_sector_weak:
        code = "INDEPENDENT_STRONG_IN_WEAK_SECTOR"
        rationale = "板块相对全A未走强，但个股相对全A与板块均不弱，呈独立走强。"
    elif sector_strong and stock_sector_weak:
        code = "LAGGARD_IN_STRONG_SECTOR"
        rationale = "板块相对全A走强，但个股相对板块偏弱，属板块内后排。"
    elif sector_weak and stock_market_weak:
        code = "DUAL_WEAK"
        rationale = "板块与个股相对基准均偏弱。"
    else:
        code = "NEUTRAL"
        rationale = "板块与个股相对强弱信号不一致或处于中性区间，继续观察。"

    label_cn = str(labels[code])
    assert_no_unsourced_actor_claims(label_cn)
    assert_no_unsourced_actor_claims(rationale)

    return {
        "label": code,
        "label_cn": label_cn,
        "sector_vs_market_score": round(sector_score, 2),
        "stock_vs_sector_score": round(stock_sector_score, 2),
        "stock_vs_market_score": round(stock_market_score, 2),
        "flags": {
            "sector_strong": bool(sector_strong),
            "sector_weak": bool(sector_weak),
            "stock_vs_sector_strong": bool(stock_sector_strong),
            "stock_vs_sector_weak": bool(stock_sector_weak),
            "stock_vs_market_strong": bool(stock_market_strong),
            "stock_vs_market_weak": bool(stock_market_weak),
        },
        "rationale_cn": rationale,
    }


__all__ = [
    "DEFAULT_CONFIG_PATH",
    "DIM_KEYS",
    "DIM_LABELS_CN",
    "GOVERNANCE_LABELS",
    "analyze_relative_strength",
    "classify_stage",
    "combine_sector_and_stock_rs",
    "compute_composite",
    "is_low_activity_stock",
    "load_relative_strength_config",
    "normalize_bars",
    "rank_peer_group",
    "validate_price_basis",
    "validate_relative_strength_config",
]
