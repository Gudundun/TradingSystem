"""Mainline Module 2 technical pattern engine (ported from IDEA-012).

Quantifies 8 pattern families from 《趋势天哥投资战略》 Ch 5 (5.0-5.14) and
stop-loss rules from Ch 7.2 (explicitly excluding 5.11 order-book & 5.12 chip
distribution).

Hard invariants:
  * 100% strictly causal (Prefix-Invariance): at day ``t``, computations ONLY
    inspect ``bars[0..t]``.  Pivots (half-window L=3) are only confirmed and
    activated at ``t >= pivot_idx + L``.
  * All price geometry, gaps, MAs, trendlines, drawdowns, and stop prices use
    HFQ prices (never static QFQ).
  * Volume ratio uses aligned ``volume[t] / mean(volume[t-20:t])``; never
    fabricates ``amount`` after 2026-09-29.
  * One-word limit-lock guardrail: when ``one_word_lock_flag == 1``, never
    misclassifies tiny locked volume as healthy shrinking-volume pullback or
    no-volume fake breakout; propagates ``DISTORTED_BY_LIMIT_LOCK``.
  * Governance: ``PROPOSED / authority=False / V1_CANDIDATE_UNCALIBRATED``.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

_CONFIG_DIR = Path(__file__).resolve().parent / "configs"
DEFAULT_TECH_PATTERNS_CONFIG_PATH = _CONFIG_DIR / "v1_tech_patterns.json"
DEFAULT_PATTERNS_CONFIG = DEFAULT_TECH_PATTERNS_CONFIG_PATH

CORE_GROUP = "CORE"
EXTENDED_GROUP = "EXTENDED"

PATTERN_META: dict[str, tuple[str, str, str, str]] = {
    # pattern_id: (pattern_cn, pattern_group, signal_type, direction)
    "BIG_YANG_HOLD": ("大阳不破·守半缩量", CORE_GROUP, "BUY_SETUP", "BULL"),
    "BIG_YANG_WARN_1_3": ("大阳不破·破上1/3警惕", CORE_GROUP, "WARN", "NEUTRAL"),
    "BIG_YANG_FAIL": ("大阳不破·跌破起点失效", CORE_GROUP, "EXIT", "BEAR"),
    "HIGH_ENGULF_EXIT": ("大阳次日放量吞没离场", CORE_GROUP, "EXIT", "BEAR"),
    "PLATFORM_BREAKOUT": ("平台/洗脚盆放量突破", CORE_GROUP, "BUY_SETUP", "BULL"),
    "PLATFORM_PULLBACK_OK": ("平台突破·缩量回踩确认", CORE_GROUP, "CONFIRM", "BULL"),
    "PLATFORM_FAKE_BREAK": ("平台假突破·跌回箱体", CORE_GROUP, "EXIT", "BEAR"),
    "BREAKAWAY_GAP": ("向上突破缺口", CORE_GROUP, "BUY_SETUP", "BULL"),
    "GAP_HOLD": ("突破缺口不回补确认", CORE_GROUP, "CONFIRM", "BULL"),
    "GAP_FILLED_FAIL": ("突破缺口回补失效", CORE_GROUP, "EXIT", "BEAR"),
    "EXHAUSTION_GAP_WARN": ("高位放量衰竭缺口预警", CORE_GROUP, "WARN", "BEAR"),
    "UPTREND_PULLBACK": ("上升趋势线·缩量回踩", CORE_GROUP, "BUY_SETUP", "BULL"),
    "UPTREND_LIMIT_DOWN_EXIT": ("上升趋势线·跌停式破位", CORE_GROUP, "EXIT", "BEAR"),
    "UPTREND_BREAK_HALF": ("上升趋势线·放量破位减半", CORE_GROUP, "WARN", "BEAR"),
    "UPTREND_RECLAIM_2D": ("上升趋势线·放量收复站稳2日", CORE_GROUP, "CONFIRM", "BULL"),
    "UPTREND_BREAK_CLEAR": ("上升趋势线·反抽失败清仓", CORE_GROUP, "EXIT", "BEAR"),
    "DOWNTREND_BREAKOUT": ("下跌趋势线(锅盖)放量突破", CORE_GROUP, "BUY_SETUP", "BULL"),
    "DOWNTREND_CONFIRM": ("下跌趋势线·站稳确认", CORE_GROUP, "CONFIRM", "BULL"),
    "DOWNTREND_PULLBACK_BUY": ("下跌趋势线·缩量回踩买点", CORE_GROUP, "BUY_SETUP", "BULL"),
    "DOUBLE_TOP_WARN": ("高位双头/缩量假突破预警", CORE_GROUP, "WARN", "BEAR"),
    "DOUBLE_TOP_NECK_BREAK": ("高位双头·跌破颈线离场", CORE_GROUP, "EXIT", "BEAR"),
    "VOL_STAGNATION_TOP": ("高位放量滞涨预警", CORE_GROUP, "WARN", "BEAR"),
    "MA_SQUEEZE_UP": ("均线粘合·放量向上发散", EXTENDED_GROUP, "BUY_SETUP", "BULL"),
    "MA_SQUEEZE_DOWN": ("均线粘合·放量向下破位", EXTENDED_GROUP, "EXIT", "BEAR"),
    "INVERTED_HAMMER_WATCH": ("低位倒锤头·试盘观察", EXTENDED_GROUP, "WATCH", "BULL"),
    "INVERTED_HAMMER_CONFIRM": ("低位倒锤头·次日放量确认", EXTENDED_GROUP, "BUY_SETUP", "BULL"),
    "SHOOTING_STAR_TOP": ("高位射击之星·见顶预警", EXTENDED_GROUP, "WARN", "BEAR"),
    "WEEKLY_INVERTED_HAMMER": ("周线低位倒锤头·中线观察", EXTENDED_GROUP, "WATCH", "BULL"),
    "WEEKLY_SHOOTING_STAR": ("周线高位射击之星·中线预警", EXTENDED_GROUP, "WARN", "BEAR"),
    "CUP_AND_HANDLE_BREAKOUT": ("杯柄形态·缩量柄后放量突破", EXTENDED_GROUP, "BUY_SETUP", "BULL"),
}


def load_tech_patterns_config(
    path: Path | str | None = None,
) -> dict[str, Any]:
    """Load the packaged Ch-5 technical pattern rules."""
    cfg_path = Path(path) if path is not None else DEFAULT_TECH_PATTERNS_CONFIG_PATH
    raw: dict[str, Any] = json.loads(cfg_path.read_text(encoding="utf-8"))
    if raw.get("status") != "PROPOSED":
        raise ValueError("tech pattern rules must keep status=PROPOSED")
    if raw.get("authority") is not False:
        raise ValueError("tech pattern rules must enforce authority=false")
    if raw.get("investment_value") != "UNKNOWN":
        raise ValueError("tech pattern rules must keep investment_value=UNKNOWN")
    if raw.get("param_status") != "V1_CANDIDATE_UNCALIBRATED":
        raise ValueError("tech pattern rules must stay V1_CANDIDATE_UNCALIBRATED")
    return raw


def load_patterns_config(path: Path | None = None) -> dict[str, Any]:
    """Backward-compatible alias for :func:`load_tech_patterns_config`."""
    return load_tech_patterns_config(path)


def _r4(val: float | None) -> float | None:
    if val is None or math.isnan(val) or math.isinf(val):
        return None
    return round(float(val), 4)


def _mean(vals: Sequence[float]) -> float | None:
    return (sum(vals) / len(vals)) if vals else None


def _iso_week_key(ds: str) -> tuple[int, int]:
    d = date.fromisoformat(ds[:10])
    iso = d.isocalendar()
    return (iso.year, iso.week)


def _weekday(ds: str) -> int:
    return date.fromisoformat(ds[:10]).weekday()


def _make_signal(
    *,
    case_id: str,
    trade_date: str,
    pattern_id: str,
    ref_price: float | None,
    stop_price: float | None,
    vol_ratio: float | None,
    distortion_flag: str,
    reason_cn: str,
    detail: Mapping[str, Any],
) -> dict[str, Any]:
    cn, group, sig_type, direction = PATTERN_META[pattern_id]
    return {
        "case_id": case_id,
        "trade_date": trade_date,
        "pattern_id": pattern_id,
        "pattern_cn": cn,
        "pattern_group": group,
        "signal_type": sig_type,
        "direction": direction,
        "ref_price": _r4(ref_price),
        "stop_price": _r4(stop_price),
        "vol_ratio": _r4(vol_ratio),
        "distortion_flag": distortion_flag,
        "reason_cn": reason_cn,
        "detail_json": json.dumps(detail, ensure_ascii=False, sort_keys=True),
    }


def _bar_val(bar: Mapping[str, Any], *keys: str, default: float | None = None) -> float | None:
    for k in keys:
        if k in bar and bar[k] is not None:
            return float(bar[k])
    return default


def detect_patterns(
    bars: Sequence[Mapping[str, Any]],
    *,
    case_id: str = "SYNTHETIC",
    config: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Strictly causal single-pass detector for all 8 Ch-5 pattern families.

    Each element in ``bars`` must be ordered ascending by ``trade_date`` and
    contain HFQ OHLC + volume (keys ``hfq_open/high/low/close`` or
    ``open/high/low/close``, ``volume``, plus optional ``one_word_lock_flag``,
    ``limit_up_flag``, ``limit_down_flag``, ``tech_distortion_flag``).
    """
    cfg = config if config is not None else load_patterns_config()
    n = len(bars)
    if n == 0:
        return []

    vr_win = int(cfg.get("volume_ratio_window", 20))
    piv_L = int(cfg.get("pivot_half_window", 3))
    c_by = cfg["big_yang"]
    c_pl = cfg["platform"]
    c_gp = cfg["gap"]
    c_tl = cfg["trendline"]
    c_dt = cfg["double_top_stagnation"]
    c_ma = cfg["ma_squeeze"]
    c_hs = cfg["hammer_star"]
    c_ch = cfg["cup_handle"]

    # Causal arrays populated strictly up to t
    dates: list[str] = []
    opens: list[float] = []
    highs: list[float] = []
    lows: list[float] = []
    closes: list[float] = []
    vols: list[float] = []
    rets: list[float | None] = []
    vol_ratios: list[float | None] = []
    ma5s: list[float | None] = []
    ma10s: list[float | None] = []
    ma20s: list[float | None] = []
    ma60s: list[float | None] = []
    one_word_flags: list[int] = []
    limit_down_flags: list[int] = []
    dist_flags: list[str] = []

    # Causal confirmed pivots (added ONLY at t = p + piv_L)
    confirmed_lows: list[int] = []
    confirmed_highs: list[int] = []

    # Stateful trackers (updated strictly causally)
    big_yang_trackers: list[dict[str, Any]] = []
    platform_trackers: list[dict[str, Any]] = []
    last_platform_break_t = -999
    breakaway_gap_trackers: list[dict[str, Any]] = []
    exhaustion_gap_trackers: list[dict[str, Any]] = []

    active_uptrend: dict[str, Any] | None = None
    last_uptrend_pullback_t = -999
    active_downtrend: dict[str, Any] | None = None

    double_top_trackers: list[dict[str, Any]] = []
    warned_dt_p1: set[int] = set()
    last_stagnation_t = -999

    squeeze_streak = 0
    recent_squeeze_max = 0
    days_since_squeeze = 999
    last_ma_squeeze_t = -999

    pending_hammer: dict[str, Any] | None = None
    cur_week_key: tuple[int, int] | None = None
    cur_week_bars: list[dict[str, Any]] = []
    cur_week_emitted = False

    last_cup_t = -999
    signals: list[dict[str, Any]] = []

    for t in range(n):
        b = bars[t]
        d = str(b["trade_date"])
        o = float(_bar_val(b, "hfq_open", "open", default=0.0) or 0.0)
        h = float(_bar_val(b, "hfq_high", "high", default=0.0) or 0.0)
        low = float(_bar_val(b, "hfq_low", "low", default=0.0) or 0.0)
        c = float(_bar_val(b, "hfq_close", "close", default=0.0) or 0.0)
        v = float(_bar_val(b, "volume", default=0.0) or 0.0)

        ow = int(b.get("one_word_lock_flag") or 0)
        ld = int(b.get("limit_down_flag") or 0)
        df = str(b.get("tech_distortion_flag") or ("DISTORTED_BY_LIMIT_LOCK" if ow else "CLEAN"))

        ret = (c / closes[t - 1] - 1.0) if (t >= 1 and closes[t - 1] > 0) else None
        if t >= vr_win:
            v_base = _mean(vols[t - vr_win : t])
            vr = (v / v_base) if (v_base and v_base > 0) else None
        else:
            vr = None

        dates.append(d)
        opens.append(o)
        highs.append(h)
        lows.append(low)
        closes.append(c)
        vols.append(v)
        rets.append(ret)
        vol_ratios.append(vr)
        one_word_flags.append(ow)
        limit_down_flags.append(ld)
        dist_flags.append(df)

        ma5 = _mean(closes[t - 4 : t + 1]) if t >= 4 else None
        ma10 = _mean(closes[t - 9 : t + 1]) if t >= 9 else None
        ma20 = _mean(closes[t - 19 : t + 1]) if t >= 19 else None
        ma60 = _mean(closes[t - 59 : t + 1]) if t >= 59 else None
        ma5s.append(ma5)
        ma10s.append(ma10)
        ma20s.append(ma20)
        ma60s.append(ma60)

        bias20 = (c / ma20 - 1.0) if (ma20 and ma20 > 0) else None
        win60_closes = closes[max(0, t - 59) : t + 1]
        hi60 = max(win60_closes)
        lo60 = min(win60_closes)
        dd60 = (c / hi60 - 1.0) if hi60 > 0 else 0.0
        gain60 = (c / lo60 - 1.0) if lo60 > 0 else 0.0
        lo60_prev = min(closes[max(0, t - 60) : t]) if t >= 1 else c
        gain60_prev = (closes[t - 1] / lo60_prev - 1.0) if (t >= 1 and lo60_prev > 0) else 0.0
        lo120 = min(closes[max(0, t - 119) : t + 1])
        gain120 = (c / lo120 - 1.0) if lo120 > 0 else 0.0

        # ------------------------------------------------------------------ #
        # 0. Causal Pivot Confirmation (strictly at t = p + piv_L)
        # ------------------------------------------------------------------ #
        if t >= 2 * piv_L:
            p = t - piv_L
            win = closes[p - piv_L : p + piv_L + 1]
            cp = closes[p]
            if (
                cp == min(win)
                and min(closes[p - piv_L : p]) > cp
                and min(closes[p + 1 : p + piv_L + 1]) >= cp
            ):
                confirmed_lows.append(p)
            if (
                cp == max(win)
                and max(closes[p - piv_L : p]) < cp
                and max(closes[p + 1 : p + piv_L + 1]) <= cp
            ):
                confirmed_highs.append(p)

        # ------------------------------------------------------------------ #
        # 1. 大阳不破 (CORE, Ch 5.6)
        # ------------------------------------------------------------------ #
        next_by: list[dict[str, Any]] = []
        for tr in big_yang_trackers:
            days_since = t - tr["anchor_idx"]
            if days_since > int(c_by["max_track_days"]):
                # SIDEWAYS_EXPIRED after 10 trading days
                continue
            win_lbl = (
                "WASH_WINDOW" if days_since <= int(c_by["wash_window_days"]) else "EXTENDED_WINDOW"
            )
            a_open = tr["anchor_open"]
            a_close = tr["anchor_close"]
            half_lvl = tr["half_lvl"]
            up_third = tr["upper_third_lvl"]

            # Day 1 bearish engulfing
            if (
                days_since == 1
                and c < o
                and c <= a_open
                and o >= a_close * 0.995
                and vr is not None
                and vr >= float(c_by["engulf_min_vol_ratio"])
            ):
                signals.append(
                    _make_signal(
                        case_id=case_id,
                        trade_date=d,
                        pattern_id="HIGH_ENGULF_EXIT",
                        ref_price=c,
                        stop_price=a_open,
                        vol_ratio=vr,
                        distortion_flag=df,
                        reason_cn=f"放量大阳({tr['anchor_date']})次日放量阴线({vr:.2f}x)完全吞没大阳实体，按吞没离场",
                        detail={
                            "anchor_date": tr["anchor_date"],
                            "anchor_open": _r4(a_open),
                            "anchor_close": _r4(a_close),
                            "days_since": days_since,
                            "window_label": win_lbl,
                        },
                    )
                )
                continue

            # Breakdown below big yang open
            if c < a_open:
                signals.append(
                    _make_signal(
                        case_id=case_id,
                        trade_date=d,
                        pattern_id="BIG_YANG_FAIL",
                        ref_price=c,
                        stop_price=a_open,
                        vol_ratio=vr,
                        distortion_flag=df,
                        reason_cn=(
                            f"收盘跌破大阳({tr['anchor_date']})起点 {a_open:.2f}，"
                            "大阳不破形态失效离场"
                        ),
                        detail={
                            "anchor_date": tr["anchor_date"],
                            "anchor_open": _r4(a_open),
                            "half_lvl": _r4(half_lvl),
                            "days_since": days_since,
                            "window_label": win_lbl,
                        },
                    )
                )
                continue

            # One-word limit-lock MUST NOT be treated as shrinking-volume pullback
            if not ow:
                if not tr["warned_1_3"] and c >= half_lvl and low < up_third:
                    tr["warned_1_3"] = True
                    signals.append(
                        _make_signal(
                            case_id=case_id,
                            trade_date=d,
                            pattern_id="BIG_YANG_WARN_1_3",
                            ref_price=c,
                            stop_price=half_lvl,
                            vol_ratio=vr,
                            distortion_flag=df,
                            reason_cn=(
                                f"大阳({tr['anchor_date']})后第{days_since}日({win_lbl})回撤破实体上1/3({up_third:.2f})但守住1/2({half_lvl:.2f})，"
                                "警惕转弱，防守位=实体1/2，硬止损=大阳起点"
                            ),
                            detail={
                                "anchor_date": tr["anchor_date"],
                                "anchor_open": _r4(a_open),
                                "hard_stop": _r4(a_open),
                                "half_lvl": _r4(half_lvl),
                                "upper_third_lvl": _r4(up_third),
                                "days_since": days_since,
                                "window_label": win_lbl,
                            },
                        )
                    )
                elif (
                    not tr["held_emitted"]
                    and c >= half_lvl
                    and low <= a_close * 1.01
                    and vr is not None
                    and vr < float(c_by["shrink_vol_ratio_max"])
                    and v < tr["anchor_vol"] * 0.85
                ):
                    tr["held_emitted"] = True
                    signals.append(
                        _make_signal(
                            case_id=case_id,
                            trade_date=d,
                            pattern_id="BIG_YANG_HOLD",
                            ref_price=c,
                            stop_price=half_lvl,
                            vol_ratio=vr,
                            distortion_flag=df,
                            reason_cn=(
                                f"大阳({tr['anchor_date']})后第{days_since}日({win_lbl})缩量({vr:.2f}x)回踩守住实体1/2({half_lvl:.2f})，"
                                f"硬止损=大阳开盘价({a_open:.2f})"
                            ),
                            detail={
                                "anchor_date": tr["anchor_date"],
                                "anchor_open": _r4(a_open),
                                "hard_stop": _r4(a_open),
                                "half_lvl": _r4(half_lvl),
                                "days_since": days_since,
                                "window_label": win_lbl,
                            },
                        )
                    )
            next_by.append(tr)
        big_yang_trackers = next_by

        body_pct = ((c - o) / o) if o > 0 else 0.0
        if (
            not ow
            and ret is not None
            and ret >= float(c_by["min_ret_1d"])
            and body_pct >= float(c_by["min_body_pct"])
            and vr is not None
            and vr >= float(c_by["min_vol_ratio"])
        ):
            big_yang_trackers.append(
                {
                    "anchor_idx": t,
                    "anchor_date": d,
                    "anchor_open": o,
                    "anchor_close": c,
                    "anchor_vol": v,
                    "half_lvl": (o + c) / 2.0,
                    "upper_third_lvl": c - (c - o) / 3.0,
                    "held_emitted": False,
                    "warned_1_3": False,
                }
            )

        # ------------------------------------------------------------------ #
        # 2. 平台突破 / 洗脚盆箱体 (CORE, Ch 5.2 & 5.7)
        # ------------------------------------------------------------------ #
        next_pl: list[dict[str, Any]] = []
        for tr in platform_trackers:
            days_since = t - tr["break_idx"]
            if days_since > int(c_pl["track_days"]):
                continue
            bh = tr["box_high"]
            if c < bh * float(c_pl["fake_break_close_mult"]):
                signals.append(
                    _make_signal(
                        case_id=case_id,
                        trade_date=d,
                        pattern_id="PLATFORM_FAKE_BREAK",
                        ref_price=c,
                        stop_price=bh,
                        vol_ratio=vr,
                        distortion_flag=df,
                        reason_cn=f"突破箱体({tr['break_date']})后第{days_since}日收盘跌回箱体上沿({bh:.2f})下方，判定假突破",
                        detail={
                            "break_date": tr["break_date"],
                            "box_high": _r4(bh),
                            "box_low": _r4(tr["box_low"]),
                            "box_days": tr["box_days"],
                            "days_since": days_since,
                        },
                    )
                )
                continue
            if (
                not tr["pullback_ok"]
                and not ow
                and low <= bh * float(c_pl["pullback_low_mult"])
                and c >= bh * float(c_pl["pullback_close_mult"])
                and vr is not None
                and vr < float(c_pl["pullback_shrink_vol_max"])
            ):
                tr["pullback_ok"] = True
                signals.append(
                    _make_signal(
                        case_id=case_id,
                        trade_date=d,
                        pattern_id="PLATFORM_PULLBACK_OK",
                        ref_price=c,
                        stop_price=bh,
                        vol_ratio=vr,
                        distortion_flag=df,
                        reason_cn=f"平台突破({tr['break_date']})后第{days_since}日缩量({vr:.2f}x)回踩上沿({bh:.2f})不破，确认有效",
                        detail={
                            "break_date": tr["break_date"],
                            "box_high": _r4(bh),
                            "box_low": _r4(tr["box_low"]),
                            "box_days": tr["box_days"],
                            "days_since": days_since,
                        },
                    )
                )
            next_pl.append(tr)
        platform_trackers = next_pl

        min_bd = int(c_pl["min_box_days"])
        max_bd = int(c_pl["max_box_days"])
        if t >= min_bd and (t - last_platform_break_t) >= int(c_pl["cooldown_days"]):
            best_box: tuple[int, float, float, float] | None = None
            max_try = min(max_bd, t)
            # Search longest valid platform box ending at t-1
            for win_len in range(max_try, min_bd - 1, -1):
                bh = max(highs[t - win_len : t])
                bl = min(lows[t - win_len : t])
                if bl <= 0:
                    continue
                amp = (bh - bl) / bl
                if amp <= float(c_pl["max_box_amplitude"]):
                    best_box = (win_len, bh, bl, amp)
                    break
            if best_box is not None:
                win_len, bh, bl, amp = best_box
                vol_ok = (vr is not None and vr >= float(c_pl["breakout_min_vol_ratio"])) or (
                    ow == 1
                )
                if c > bh * float(c_pl["breakout_close_mult"]) and vol_ok:
                    last_platform_break_t = t
                    signals.append(
                        _make_signal(
                            case_id=case_id,
                            trade_date=d,
                            pattern_id="PLATFORM_BREAKOUT",
                            ref_price=c,
                            stop_price=bh,
                            vol_ratio=vr,
                            distortion_flag=df,
                            reason_cn=(
                                f"横盘{win_len}日箱体(振幅{amp * 100:.1f}%, 上沿{bh:.2f})放量突破"
                                + ("（一字板锁死量能失真）" if ow else f"(量比{vr:.2f}x)")
                            ),
                            detail={
                                "box_days": win_len,
                                "box_high": _r4(bh),
                                "box_low": _r4(bl),
                                "box_amplitude": _r4(amp),
                            },
                        )
                    )
                    platform_trackers.append(
                        {
                            "break_idx": t,
                            "break_date": d,
                            "box_high": bh,
                            "box_low": bl,
                            "box_days": win_len,
                            "pullback_ok": False,
                        }
                    )

        # ------------------------------------------------------------------ #
        # 3. 突破缺口 & 衰竭缺口 (CORE, Ch 5.8)
        # ------------------------------------------------------------------ #
        next_bg: list[dict[str, Any]] = []
        for tr in breakaway_gap_trackers:
            days_since = t - tr["gap_idx"]
            gb = tr["gap_bottom"]
            if c < gb:
                signals.append(
                    _make_signal(
                        case_id=case_id,
                        trade_date=d,
                        pattern_id="GAP_FILLED_FAIL",
                        ref_price=c,
                        stop_price=gb,
                        vol_ratio=vr,
                        distortion_flag=df,
                        reason_cn=(
                            f"突破缺口({tr['gap_date']}, 下沿{gb:.2f})"
                            f"在第{days_since}日收盘回补，突破失败离场"
                        ),
                        detail={
                            "gap_date": tr["gap_date"],
                            "gap_bottom": _r4(gb),
                            "days_since": days_since,
                        },
                    )
                )
                continue
            if days_since >= int(c_gp["hold_confirm_days"]) and not tr["hold_emitted"]:
                tr["hold_emitted"] = True
                signals.append(
                    _make_signal(
                        case_id=case_id,
                        trade_date=d,
                        pattern_id="GAP_HOLD",
                        ref_price=c,
                        stop_price=gb,
                        vol_ratio=vr,
                        distortion_flag=df,
                        reason_cn=(
                            f"突破缺口({tr['gap_date']}, 下沿{gb:.2f})"
                            f"连续{days_since}日未回补，确认强势"
                        ),
                        detail={
                            "gap_date": tr["gap_date"],
                            "gap_bottom": _r4(gb),
                            "days_since": days_since,
                        },
                    )
                )
            if days_since < int(c_gp["track_days"]):
                next_bg.append(tr)
        breakaway_gap_trackers = next_bg

        next_eg: list[dict[str, Any]] = []
        for tr in exhaustion_gap_trackers:
            days_since = t - tr["gap_idx"]
            gb = tr["gap_bottom"]
            if low <= gb or c <= gb:
                signals.append(
                    _make_signal(
                        case_id=case_id,
                        trade_date=d,
                        pattern_id="EXHAUSTION_GAP_WARN",
                        ref_price=c,
                        stop_price=gb,
                        vol_ratio=vr,
                        distortion_flag=df,
                        reason_cn=(
                            f"高位跳空缺口({tr['gap_date']}, 下沿{gb:.2f})"
                            f"在{days_since}日内迅速回补，触发衰竭缺口见顶预警"
                        ),
                        detail={
                            "gap_date": tr["gap_date"],
                            "gap_bottom": _r4(gb),
                            "days_since": days_since,
                            "gain60_at_gap": _r4(tr["gain60"]),
                        },
                    )
                )
                continue
            if days_since < int(c_gp["track_days"]):
                next_eg.append(tr)
        exhaustion_gap_trackers = next_eg

        if t >= 1 and low > highs[t - 1] * float(c_gp["min_gap_mult"]):
            gb = highs[t - 1]
            high20 = max(highs[max(0, t - int(c_gp["breakaway_lookback_high"])) : t])
            is_high_zone = (gain60_prev >= float(c_gp["exhaustion_min_gain_60"])) or (
                bias20 is not None and bias20 >= float(c_gp["exhaustion_min_bias_ma20"])
            )
            if is_high_zone and (
                (vr is not None and vr >= float(c_gp["exhaustion_min_vol_ratio"])) or ow == 1
            ):
                up_shadow = (h - max(o, c)) / max(h - low, 1e-6) if h > low else 0.0
                if not ow and up_shadow >= float(c_gp["exhaustion_upper_shadow_ratio"]) and c <= o:
                    signals.append(
                        _make_signal(
                            case_id=case_id,
                            trade_date=d,
                            pattern_id="EXHAUSTION_GAP_WARN",
                            ref_price=c,
                            stop_price=gb,
                            vol_ratio=vr,
                            distortion_flag=df,
                            reason_cn=f"高位放巨量({vr:.2f}x)跳空高开后长上影收阴，触发衰竭缺口预警",
                            detail={
                                "gap_date": d,
                                "gap_bottom": _r4(gb),
                                "upper_shadow_ratio": _r4(up_shadow),
                                "gain60_prev": _r4(gain60_prev),
                            },
                        )
                    )
                else:
                    exhaustion_gap_trackers.append(
                        {"gap_idx": t, "gap_bottom": gb, "gap_date": d, "gain60": gain60_prev}
                    )
            elif (
                c > high20
                and gain60_prev < float(c_gp["breakaway_max_gain_60"])
                and ((vr is not None and vr >= float(c_gp["breakaway_min_vol_ratio"])) or ow == 1)
            ):
                signals.append(
                    _make_signal(
                        case_id=case_id,
                        trade_date=d,
                        pattern_id="BREAKAWAY_GAP",
                        ref_price=c,
                        stop_price=gb,
                        vol_ratio=vr,
                        distortion_flag=df,
                        reason_cn=(
                            f"突破20日高({high20:.2f})向上跳空缺口(下沿{gb:.2f})"
                            + ("，一字板锁死(量能失真)" if ow else f"，量比{vr:.2f}x")
                        ),
                        detail={
                            "gap_bottom": _r4(gb),
                            "high20": _r4(high20),
                            "gain60_prev": _r4(gain60_prev),
                        },
                    )
                )
                breakaway_gap_trackers.append(
                    {"gap_idx": t, "gap_bottom": gb, "gap_date": d, "hold_emitted": False}
                )

        # ------------------------------------------------------------------ #
        # 4. 上升/下跌趋势线 + 破位三步法 (CORE, Ch 5.1 & 5.5)
        # ------------------------------------------------------------------ #
        # Refresh rising trendline candidate if none active or newer confirmed low pair improves it
        recent_lows = [p for p in confirmed_lows if t - p <= int(c_tl["lookback_bars"])]
        if active_uptrend is None or active_uptrend["state"] == "BROKEN_CLEARED":
            cand_up = _find_latest_rising_line(recent_lows, closes, t, c_tl)
            if cand_up is not None and closes[t] >= cand_up["line_at"](t) * 0.99:
                active_uptrend = {
                    **cand_up,
                    "state": "ACTIVE",
                    "break_day": None,
                    "break_low": None,
                    "reclaim_streak": 0,
                    "reclaim_vol_ok": False,
                    "below_streak": 0,
                }
        elif (
            active_uptrend["state"] == "ACTIVE"
            and recent_lows
            and recent_lows[-1] > active_uptrend["p2"]
        ):
            # New confirmed low touching the line upgrades to 3-pt; else seek a fresher line.
            p_new = recent_lows[-1]
            lv_new = active_uptrend["line_at"](p_new)
            if abs(closes[p_new] - lv_new) / max(lv_new, 1e-6) <= float(c_tl["touch_tolerance"]):
                active_uptrend["touches"] = max(active_uptrend["touches"], 3)
            else:
                cand_up = _find_latest_rising_line(recent_lows, closes, t, c_tl)
                if cand_up is not None and closes[t] >= cand_up["line_at"](t) * 0.99:
                    active_uptrend = {
                        **cand_up,
                        "state": "ACTIVE",
                        "break_day": None,
                        "break_low": None,
                        "reclaim_streak": 0,
                        "reclaim_vol_ok": False,
                        "below_streak": 0,
                    }

        if active_uptrend is not None and active_uptrend["state"] != "BROKEN_CLEARED":
            lv = active_uptrend["line_at"](t)
            conf_tag = "CONFIRMED_3PT" if active_uptrend["touches"] >= 3 else "TRIAL_2PT"
            if active_uptrend["state"] == "ACTIVE":
                prev_lv = active_uptrend["line_at"](t - 1) if t > 0 else lv
                prev_near_line = (t == 0) or (closes[t - 1] >= prev_lv * 0.97)
                below_line = c < lv * float(c_tl["uptrend_break_close_mult"])
                is_down_bar = (ret is not None and ret < 0.0) or (c < o)
                if below_line:
                    active_uptrend["below_streak"] = int(active_uptrend.get("below_streak", 0)) + 1
                else:
                    active_uptrend["below_streak"] = 0
                fresh_break = prev_near_line or int(active_uptrend["below_streak"]) <= 2

                if ld == 1 and c < lv * 0.995 and fresh_break:
                    signals.append(
                        _make_signal(
                            case_id=case_id,
                            trade_date=d,
                            pattern_id="UPTREND_LIMIT_DOWN_EXIT",
                            ref_price=c,
                            stop_price=lv,
                            vol_ratio=vr,
                            distortion_flag=df,
                            reason_cn=(
                                f"跌停式砸穿上升趋势线({lv:.2f}, {conf_tag})，按第0步直接离场"
                            ),
                            detail={
                                "line_val": _r4(lv),
                                "p1_date": dates[active_uptrend["p1"]],
                                "p2_date": dates[active_uptrend["p2"]],
                                "touches": active_uptrend["touches"],
                                "line_grade": conf_tag,
                            },
                        )
                    )
                    active_uptrend["state"] = "BROKEN_CLEARED"
                elif (
                    below_line
                    and is_down_bar
                    and fresh_break
                    and vr is not None
                    and vr >= float(c_tl["uptrend_break_min_vol_ratio"])
                ):
                    dbl_ma20 = bool(ma20 is not None and c < ma20)
                    signals.append(
                        _make_signal(
                            case_id=case_id,
                            trade_date=d,
                            pattern_id="UPTREND_BREAK_HALF",
                            ref_price=c,
                            stop_price=lv,
                            vol_ratio=vr,
                            distortion_flag=df,
                            reason_cn=(
                                f"放量({vr:.2f}x)收盘跌破上升趋势线({lv:.2f}, {conf_tag})，"
                                "三步法先减半"
                                + (" [DOUBLE_BREAK_MA20 双重破位]" if dbl_ma20 else "")
                            ),
                            detail={
                                "line_val": _r4(lv),
                                "p1_date": dates[active_uptrend["p1"]],
                                "p2_date": dates[active_uptrend["p2"]],
                                "touches": active_uptrend["touches"],
                                "line_grade": conf_tag,
                                "double_break_ma20": dbl_ma20,
                            },
                        )
                    )
                    active_uptrend["state"] = "BREAK_PENDING"
                    active_uptrend["break_day"] = t
                    active_uptrend["break_low"] = low
                    active_uptrend["reclaim_streak"] = 0
                    active_uptrend["reclaim_vol_ok"] = False
                elif int(active_uptrend["below_streak"]) >= 3 or c < lv * 0.92:
                    # Stale rising line already drifted away on low volume; retire silently
                    active_uptrend["state"] = "BROKEN_CLEARED"
                elif (
                    not ow
                    and (t - last_uptrend_pullback_t) >= int(c_tl["cooldown_days"])
                    and low <= lv * float(c_tl["uptrend_pullback_low_mult"])
                    and c >= lv * float(c_tl["uptrend_pullback_close_mult"])
                    and c >= o
                    and vr is not None
                    and vr < float(c_tl["uptrend_pullback_vol_max"])
                ):
                    last_uptrend_pullback_t = t
                    signals.append(
                        _make_signal(
                            case_id=case_id,
                            trade_date=d,
                            pattern_id="UPTREND_PULLBACK",
                            ref_price=c,
                            stop_price=lv,
                            vol_ratio=vr,
                            distortion_flag=df,
                            reason_cn=(
                                f"缩量({vr:.2f}x)回踩上升趋势线({lv:.2f}, {conf_tag})收阳企稳"
                            ),
                            detail={
                                "line_val": _r4(lv),
                                "p1_date": dates[active_uptrend["p1"]],
                                "p2_date": dates[active_uptrend["p2"]],
                                "touches": active_uptrend["touches"],
                                "line_grade": conf_tag,
                            },
                        )
                    )
            elif active_uptrend["state"] == "BREAK_PENDING":
                elapsed = t - int(active_uptrend["break_day"])
                if c >= lv:
                    active_uptrend["reclaim_streak"] += 1
                    if vr is not None and vr >= float(c_tl["reclaim_min_vol_ratio"]):
                        active_uptrend["reclaim_vol_ok"] = True
                    if (
                        active_uptrend["reclaim_streak"] >= int(c_tl["reclaim_confirm_days"])
                        and active_uptrend["reclaim_vol_ok"]
                        and elapsed <= int(c_tl["reclaim_window_days"])
                    ):
                        signals.append(
                            _make_signal(
                                case_id=case_id,
                                trade_date=d,
                                pattern_id="UPTREND_RECLAIM_2D",
                                ref_price=c,
                                stop_price=lv,
                                vol_ratio=vr,
                                distortion_flag=df,
                                reason_cn=f"破线后{elapsed}日内放量收复上升趋势线({lv:.2f})并连续站稳2日，按三步法可接回",
                                detail={
                                    "line_val": _r4(lv),
                                    "elapsed_days": elapsed,
                                    "line_grade": conf_tag,
                                },
                            )
                        )
                        active_uptrend["state"] = "ACTIVE"
                else:
                    active_uptrend["reclaim_streak"] = 0
                    if c < float(active_uptrend["break_low"]) * 0.99 or elapsed >= int(
                        c_tl["reclaim_window_days"]
                    ):
                        signals.append(
                            _make_signal(
                                case_id=case_id,
                                trade_date=d,
                                pattern_id="UPTREND_BREAK_CLEAR",
                                ref_price=c,
                                stop_price=lv,
                                vol_ratio=vr,
                                distortion_flag=df,
                                reason_cn=f"破线后第{elapsed}日反抽未能收复上升趋势线({lv:.2f})且续跌，三步法清仓",
                                detail={
                                    "line_val": _r4(lv),
                                    "elapsed_days": elapsed,
                                    "break_low": _r4(active_uptrend["break_low"]),
                                    "line_grade": conf_tag,
                                },
                            )
                        )
                        active_uptrend["state"] = "BROKEN_CLEARED"

        # Falling trendline (锅盖)
        recent_highs = [p for p in confirmed_highs if t - p <= int(c_tl["lookback_bars"])]
        if active_downtrend is None or active_downtrend["state"] == "DONE":
            cand_dn = _find_latest_falling_line(recent_highs, closes, t, c_tl)
            if cand_dn is not None:
                active_downtrend = {
                    **cand_dn,
                    "state": "WATCHING",
                    "break_idx": None,
                    "above_streak": 0,
                    "confirmed": False,
                }
        elif (
            active_downtrend["state"] == "WATCHING"
            and recent_highs
            and recent_highs[-1] > active_downtrend["p2"]
        ):
            cand_dn = _find_latest_falling_line(recent_highs, closes, t, c_tl)
            if cand_dn is not None:
                active_downtrend = {
                    **cand_dn,
                    "state": "WATCHING",
                    "break_idx": None,
                    "above_streak": 0,
                    "confirmed": False,
                }

        if active_downtrend is not None and active_downtrend["state"] != "DONE":
            dlv = active_downtrend["line_at"](t)
            if active_downtrend["state"] == "WATCHING":
                vol_ok = (
                    vr is not None and vr >= float(c_tl["downtrend_break_min_vol_ratio"])
                ) or (ow == 1)
                if dlv > 0 and c > dlv * float(c_tl["downtrend_break_close_mult"]) and vol_ok:
                    signals.append(
                        _make_signal(
                            case_id=case_id,
                            trade_date=d,
                            pattern_id="DOWNTREND_BREAKOUT",
                            ref_price=c,
                            stop_price=dlv,
                            vol_ratio=vr,
                            distortion_flag=df,
                            reason_cn=(
                                f"放量突破下跌趋势线/锅盖({dlv:.2f})"
                                + ("（一字锁死）" if ow else f"(量比{vr:.2f}x)")
                            ),
                            detail={
                                "line_val": _r4(dlv),
                                "p1_date": dates[active_downtrend["p1"]],
                                "p2_date": dates[active_downtrend["p2"]],
                                "touches": active_downtrend["touches"],
                            },
                        )
                    )
                    active_downtrend["state"] = "BROKEN_UP"
                    active_downtrend["break_idx"] = t
                    active_downtrend["above_streak"] = 1
            elif active_downtrend["state"] == "BROKEN_UP":
                elapsed = t - int(active_downtrend["break_idx"])
                if elapsed > int(c_tl["downtrend_track_days"]) or c < dlv * 0.985:
                    active_downtrend["state"] = "DONE"
                else:
                    active_downtrend["above_streak"] += 1
                    if not active_downtrend["confirmed"] and active_downtrend[
                        "above_streak"
                    ] >= int(c_tl["downtrend_confirm_days"]):
                        active_downtrend["confirmed"] = True
                        signals.append(
                            _make_signal(
                                case_id=case_id,
                                trade_date=d,
                                pattern_id="DOWNTREND_CONFIRM",
                                ref_price=c,
                                stop_price=dlv,
                                vol_ratio=vr,
                                distortion_flag=df,
                                reason_cn=f"突破下跌趋势线({dlv:.2f})后连续站稳{active_downtrend['above_streak']}日确认",
                                detail={
                                    "line_val": _r4(dlv),
                                    "above_streak": active_downtrend["above_streak"],
                                },
                            )
                        )
                    elif (
                        active_downtrend["confirmed"]
                        and not ow
                        and low <= dlv * float(c_tl["downtrend_pullback_low_mult"])
                        and c >= dlv * 0.995
                        and vr is not None
                        and vr < float(c_tl["downtrend_pullback_vol_max"])
                    ):
                        signals.append(
                            _make_signal(
                                case_id=case_id,
                                trade_date=d,
                                pattern_id="DOWNTREND_PULLBACK_BUY",
                                ref_price=c,
                                stop_price=dlv,
                                vol_ratio=vr,
                                distortion_flag=df,
                                reason_cn=f"突破下跌趋势线后第{elapsed}日缩量({vr:.2f}x)回踩不破({dlv:.2f})，右侧回踩买点",
                                detail={"line_val": _r4(dlv), "elapsed_days": elapsed},
                            )
                        )
                        active_downtrend["state"] = "DONE"

        # ------------------------------------------------------------------ #
        # 5. 高位双头 & 放量滞涨 (CORE, Ch 5.3)
        # ------------------------------------------------------------------ #
        next_dt: list[dict[str, Any]] = []
        for tr in double_top_trackers:
            if (t - tr["warn_idx"]) > int(c_dt["neck_track_days"]):
                continue
            if c < tr["neck_low"] * 0.995:
                signals.append(
                    _make_signal(
                        case_id=case_id,
                        trade_date=d,
                        pattern_id="DOUBLE_TOP_NECK_BREAK",
                        ref_price=c,
                        stop_price=tr["neck_low"],
                        vol_ratio=vr,
                        distortion_flag=df,
                        reason_cn=f"双头结构(前高{tr['p1_date']})收盘有效跌破颈线({tr['neck_low']:.2f})，清仓离场",
                        detail={"p1_date": tr["p1_date"], "neck_low": _r4(tr["neck_low"])},
                    )
                )
                continue
            next_dt.append(tr)
        double_top_trackers = next_dt

        # Detect double top from confirmed high pivots
        for p1 in reversed(confirmed_highs):
            gap_days = t - p1
            if gap_days < int(c_dt["min_peak_gap_days"]):
                continue
            if gap_days > int(c_dt["max_peak_gap_days"]):
                break
            if p1 in warned_dt_p1:
                continue
            p1_c = closes[p1]
            p1_lo120 = min(closes[max(0, p1 - 119) : p1 + 1])
            p1_gain120 = (p1_c / p1_lo120 - 1.0) if p1_lo120 > 0 else 0.0
            if p1_gain120 < float(c_dt["double_top_min_gain_120"]) and gain120 < float(
                c_dt["double_top_min_gain_120"]
            ):
                continue
            neck_low = min(closes[p1 + 1 : t])
            pb_depth = (p1_c - neck_low) / p1_c if p1_c > 0 else 0.0
            if pb_depth < float(c_dt["min_pullback_depth"]):
                continue

            # Peak volume near p1 (3-bar max around p1)
            vol_p1 = max(vols[max(0, p1 - 1) : min(len(vols), p1 + 2)])
            recent_hi = max(highs[max(p1 + 2, t - 2) : t + 1])
            recent_vol_peak = max(vols[max(p1 + 2, t - 2) : t + 1])
            turning_down = (c < o) or (ret is not None and ret <= -0.015)

            # Form A: shrunken-volume second top
            form_a = (
                not ow
                and turning_down
                and float(c_dt["second_top_low_mult"]) * p1_c
                <= recent_hi
                <= float(c_dt["second_top_high_mult"]) * p1_c
                and vol_p1 > 0
                and recent_vol_peak < float(c_dt["second_top_shrink_vol_mult"]) * vol_p1
            )
            # Form B: fake breakout above p1 then dropped back below p1 within 3 days
            fb_win = int(c_dt["fake_break_drop_window"])
            recent_closes_prev = closes[max(p1 + 2, t - fb_win) : t]
            form_b = bool(
                recent_closes_prev and max(recent_closes_prev) > p1_c * 1.005 and c < p1_c * 0.99
            )

            if form_a or form_b:
                warned_dt_p1.add(p1)
                kind = "假突破回落双头" if form_b else "缩量二次冲高双头"
                signals.append(
                    _make_signal(
                        case_id=case_id,
                        trade_date=d,
                        pattern_id="DOUBLE_TOP_WARN",
                        ref_price=c,
                        stop_price=neck_low,
                        vol_ratio=vr,
                        distortion_flag=df,
                        reason_cn=f"高位{kind}(前高{dates[p1]}={p1_c:.2f}，间隔{gap_days}日)，颈线止损={neck_low:.2f}",
                        detail={
                            "p1_date": dates[p1],
                            "p1_close": _r4(p1_c),
                            "neck_low": _r4(neck_low),
                            "gap_days": gap_days,
                            "form": "FAKE_BREAK_DOUBLE_TOP" if form_b else "SHRINK_VOL_DOUBLE_TOP",
                            "vol_ratio_vs_p1": _r4(recent_vol_peak / vol_p1)
                            if vol_p1 > 0
                            else None,
                        },
                    )
                )
                double_top_trackers.append(
                    {"warn_idx": t, "p1_date": dates[p1], "neck_low": neck_low}
                )
                break

        # 高位放量滞涨
        if (
            not ow
            and (t - last_stagnation_t) >= int(c_dt["cooldown_days"])
            and gain60 >= float(c_dt["stagnation_min_gain_60"])
            and vr is not None
            and vr >= float(c_dt["stagnation_min_vol_ratio"])
            and ret is not None
        ):
            up_shadow = (h - max(o, c)) / max(h - low, 1e-6) if h > low else 0.0
            is_flat = abs(ret) <= float(c_dt["stagnation_max_abs_ret"])
            is_long_shadow = up_shadow >= float(
                c_dt["stagnation_upper_shadow_ratio"]
            ) and ret <= float(c_dt["stagnation_max_ret_with_shadow"])
            if is_flat or is_long_shadow:
                last_stagnation_t = t
                signals.append(
                    _make_signal(
                        case_id=case_id,
                        trade_date=d,
                        pattern_id="VOL_STAGNATION_TOP",
                        ref_price=c,
                        stop_price=low,
                        vol_ratio=vr,
                        distortion_flag=df,
                        reason_cn=(
                            f"高位(60日涨{gain60 * 100:.1f}%)放巨量({vr:.2f}x)却滞涨"
                            f"(当日{ret * 100:+.1f}%，上影占比{up_shadow * 100:.0f}%)，典型顶部预警"
                        ),
                        detail={
                            "gain60": _r4(gain60),
                            "ret_1d": _r4(ret),
                            "upper_shadow_ratio": _r4(up_shadow),
                        },
                    )
                )

        # ------------------------------------------------------------------ #
        # 6. 均线粘合 → 发散 (EXTENDED, Ch 5.9)
        # ------------------------------------------------------------------ #
        if (
            ma5 is not None
            and ma10 is not None
            and ma20 is not None
            and ma60 is not None
            and ma20 > 0
        ):
            ma_vals = (ma5, ma10, ma20, ma60)
            ma_hi, ma_lo = max(ma_vals), min(ma_vals)
            spread = (ma_hi - ma_lo) / ma20
            had_squeeze = (squeeze_streak >= int(c_ma["min_squeeze_days"])) or (
                recent_squeeze_max >= int(c_ma["min_squeeze_days"]) and days_since_squeeze <= 3
            )
            if (
                had_squeeze
                and (t - last_ma_squeeze_t) >= int(c_ma["cooldown_days"])
                and ret is not None
            ):
                if (
                    ma5 > ma10 > ma20
                    and c > ma_hi * float(c_ma["breakout_close_mult"])
                    and ret >= float(c_ma["min_abs_ret"])
                    and ((vr is not None and vr >= float(c_ma["up_min_vol_ratio"])) or ow == 1)
                ):
                    last_ma_squeeze_t = t
                    signals.append(
                        _make_signal(
                            case_id=case_id,
                            trade_date=d,
                            pattern_id="MA_SQUEEZE_UP",
                            ref_price=c,
                            stop_price=ma20,
                            vol_ratio=vr,
                            distortion_flag=df,
                            reason_cn=(
                                "MA5/10/20/60 连续粘合"
                                f"{max(squeeze_streak, recent_squeeze_max)}日后"
                                f"放量向上多头发散，生命线止损={ma20:.2f}"
                            ),
                            detail={
                                "squeeze_days": max(squeeze_streak, recent_squeeze_max),
                                "spread": _r4(spread),
                                "ma20": _r4(ma20),
                            },
                        )
                    )
                elif (
                    ma5 < ma10 < ma20
                    and c < ma_lo * float(c_ma["breakdown_close_mult"])
                    and ret <= -float(c_ma["min_abs_ret"])
                    and vr is not None
                    and vr >= float(c_ma["down_min_vol_ratio"])
                ):
                    last_ma_squeeze_t = t
                    signals.append(
                        _make_signal(
                            case_id=case_id,
                            trade_date=d,
                            pattern_id="MA_SQUEEZE_DOWN",
                            ref_price=c,
                            stop_price=ma20,
                            vol_ratio=vr,
                            distortion_flag=df,
                            reason_cn=(
                                "MA5/10/20/60 连续粘合"
                                f"{max(squeeze_streak, recent_squeeze_max)}日后"
                                "放量向下空头发散破位"
                            ),
                            detail={
                                "squeeze_days": max(squeeze_streak, recent_squeeze_max),
                                "spread": _r4(spread),
                                "ma20": _r4(ma20),
                            },
                        )
                    )
            if spread <= float(c_ma["max_spread_pct"]):
                squeeze_streak += 1
                recent_squeeze_max = squeeze_streak
                days_since_squeeze = 0
            else:
                if squeeze_streak > 0:
                    recent_squeeze_max = squeeze_streak
                squeeze_streak = 0
                days_since_squeeze += 1

        # ------------------------------------------------------------------ #
        # 7. 低位倒锤头 / 高位射击之星 — 日线 + 因果周线 (EXTENDED, Ch 5.10)
        # ------------------------------------------------------------------ #
        # First check next-day confirmation of yesterday's inverted hammer
        if pending_hammer is not None:
            if t == pending_hammer["idx"] + 1:
                mid_upper = (
                    max(pending_hammer["o"], pending_hammer["c"]) + pending_hammer["h"]
                ) / 2.0
                if (
                    c > o
                    and c >= mid_upper
                    and ((vr is not None and vr >= float(c_hs["confirm_min_vol_ratio"])) or ow == 1)
                ):
                    signals.append(
                        _make_signal(
                            case_id=case_id,
                            trade_date=d,
                            pattern_id="INVERTED_HAMMER_CONFIRM",
                            ref_price=c,
                            stop_price=pending_hammer["l"],
                            vol_ratio=vr,
                            distortion_flag=df,
                            reason_cn=(
                                f"低位倒锤头({pending_hammer['date']})次日放量收阳吃掉上影中点({mid_upper:.2f})，"
                                f"止损=倒锤头低点({pending_hammer['l']:.2f})"
                            ),
                            detail={
                                "hammer_date": pending_hammer["date"],
                                "hammer_low": _r4(pending_hammer["l"]),
                                "upper_midpoint": _r4(mid_upper),
                            },
                        )
                    )
            pending_hammer = None

        if not ow and o > 0 and h > low:
            body = abs(c - o)
            b_pct = body / o
            r_pct = (h - low) / o
            up = h - max(o, c)
            dn = min(o, c) - low
            is_shape = (
                b_pct <= float(c_hs["daily_max_body_pct"])
                and r_pct >= float(c_hs["daily_min_range_pct"])
                and up >= max(float(c_hs["upper_to_body_min"]) * body, 0.015 * o)
                and dn <= max(float(c_hs["lower_to_body_max"]) * body, 0.005 * o)
            )
            if is_shape:
                if dd60 <= float(c_hs["low_pos_dd60_max"]):
                    signals.append(
                        _make_signal(
                            case_id=case_id,
                            trade_date=d,
                            pattern_id="INVERTED_HAMMER_WATCH",
                            ref_price=c,
                            stop_price=low,
                            vol_ratio=vr,
                            distortion_flag=df,
                            reason_cn=(
                                f"低位(60日回撤{dd60 * 100:.1f}%)出现倒锤头试盘，"
                                f"等次日放量收阳确认，止损={low:.2f}"
                            ),
                            detail={
                                "dd60": _r4(dd60),
                                "body_pct": _r4(b_pct),
                                "upper_pct": _r4(up / o),
                            },
                        )
                    )
                    pending_hammer = {
                        "idx": t,
                        "date": d,
                        "o": o,
                        "h": h,
                        "l": low,
                        "c": c,
                    }
                elif gain60 >= float(c_hs["high_pos_gain60_min"]) or (
                    bias20 is not None and bias20 >= float(c_hs["high_pos_bias20_min"])
                ):
                    signals.append(
                        _make_signal(
                            case_id=case_id,
                            trade_date=d,
                            pattern_id="SHOOTING_STAR_TOP",
                            ref_price=c,
                            stop_price=low,
                            vol_ratio=vr,
                            distortion_flag=df,
                            reason_cn=(
                                f"高位(60日涨{gain60 * 100:.1f}%)出现射击之星长上影，见顶出货预警"
                            ),
                            detail={
                                "gain60": _r4(gain60),
                                "body_pct": _r4(b_pct),
                                "upper_pct": _r4(up / o),
                            },
                        )
                    )

        # Causal weekly bar aggregation (100% prefix-invariant: finalize on Friday EOD,
        # never retroactively mutating prior bars on holiday-shortened weeks)
        wk = _iso_week_key(d)
        if cur_week_key != wk:
            cur_week_key = wk
            cur_week_bars = []
            cur_week_emitted = False
        cur_week_bars.append(
            {
                "date": d,
                "o": o,
                "h": h,
                "l": low,
                "c": c,
                "ow": ow,
                "dd60": dd60,
                "gain60": gain60,
            }
        )
        if _weekday(d) == 4 and not cur_week_emitted and len(cur_week_bars) >= 3:
            cur_week_emitted = True
            wo = cur_week_bars[0]["o"]
            wc = cur_week_bars[-1]["c"]
            wh = max(x["h"] for x in cur_week_bars)
            wl = min(x["l"] for x in cur_week_bars)
            if wo > 0 and wh > wl:
                wb = abs(wc - wo)
                wb_pct = wb / wo
                wr_pct = (wh - wl) / wo
                wup = wh - max(wo, wc)
                wdn = min(wo, wc) - wl
                w_shape = (
                    wb_pct <= float(c_hs["weekly_max_body_pct"])
                    and wr_pct >= float(c_hs["weekly_min_range_pct"])
                    and wup >= max(float(c_hs["upper_to_body_min"]) * wb, 0.02 * wo)
                    and wdn <= max(float(c_hs["lower_to_body_max"]) * wb, 0.008 * wo)
                )
                if w_shape:
                    if dd60 <= float(c_hs["low_pos_dd60_max"]):
                        signals.append(
                            _make_signal(
                                case_id=case_id,
                                trade_date=d,
                                pattern_id="WEEKLY_INVERTED_HAMMER",
                                ref_price=wc,
                                stop_price=wl,
                                vol_ratio=vr,
                                distortion_flag=df,
                                reason_cn=(
                                    f"周末定型低位周线倒锤头(60日回撤{dd60 * 100:.1f}%)，"
                                    f"中线底部试盘观察，止损={wl:.2f}"
                                ),
                                detail={
                                    "week_bars": len(cur_week_bars),
                                    "w_open": _r4(wo),
                                    "w_high": _r4(wh),
                                    "w_low": _r4(wl),
                                    "w_close": _r4(wc),
                                },
                            )
                        )
                    elif gain60 >= float(c_hs["high_pos_gain60_min"]):
                        signals.append(
                            _make_signal(
                                case_id=case_id,
                                trade_date=d,
                                pattern_id="WEEKLY_SHOOTING_STAR",
                                ref_price=wc,
                                stop_price=wl,
                                vol_ratio=vr,
                                distortion_flag=df,
                                reason_cn=(
                                    f"周末定型高位周线射击之星(60日涨{gain60 * 100:.1f}%)，"
                                    "中线见顶预警"
                                ),
                                detail={
                                    "week_bars": len(cur_week_bars),
                                    "w_open": _r4(wo),
                                    "w_high": _r4(wh),
                                    "w_low": _r4(wl),
                                    "w_close": _r4(wc),
                                },
                            )
                        )

        # ------------------------------------------------------------------ #
        # 8. 杯柄形态 (EXTENDED, Ch 5.13, strictly causal)
        # ------------------------------------------------------------------ #
        if (t - last_cup_t) >= int(c_ch["cooldown_days"]) and (
            (vr is not None and vr >= float(c_ch["breakout_min_vol_ratio"])) or ow == 1
        ):
            cup_hit = _detect_causal_cup_handle(
                t=t,
                confirmed_highs=confirmed_highs,
                closes=closes,
                highs=highs,
                lows=lows,
                vols=vols,
                one_word_flags=one_word_flags,
                cfg=c_ch,
            )
            if cup_hit is not None:
                last_cup_t = t
                signals.append(
                    _make_signal(
                        case_id=case_id,
                        trade_date=d,
                        pattern_id="CUP_AND_HANDLE_BREAKOUT",
                        ref_price=c,
                        stop_price=cup_hit["handle_low"],
                        vol_ratio=vr,
                        distortion_flag=df,
                        reason_cn=(
                            f"杯柄形态突破：左杯沿({dates[cup_hit['left_idx']]})"
                            f"杯深{cup_hit['cup_depth'] * 100:.1f}%、"
                            f"缩量柄{cup_hit['handle_days']}日后"
                            f"放量突破柄高({cup_hit['handle_high']:.2f})，"
                            f"止损=柄底({cup_hit['handle_low']:.2f})"
                        ),
                        detail={
                            "left_rim_date": dates[cup_hit["left_idx"]],
                            "right_rim_date": dates[cup_hit["right_idx"]],
                            "cup_days": cup_hit["cup_days"],
                            "cup_depth": _r4(cup_hit["cup_depth"]),
                            "handle_days": cup_hit["handle_days"],
                            "handle_depth": _r4(cup_hit["handle_depth"]),
                            "handle_high": _r4(cup_hit["handle_high"]),
                            "handle_low": _r4(cup_hit["handle_low"]),
                            "handle_vol_ratio": _r4(cup_hit["handle_vol_ratio"]),
                        },
                    )
                )

    return signals


def _find_latest_rising_line(
    recent_lows: Sequence[int],
    closes: Sequence[float],
    t: int,
    cfg: Mapping[str, Any],
) -> dict[str, Any] | None:
    if len(recent_lows) < 2:
        return None
    min_gap = int(cfg["min_pivot_gap"])
    breach_tol = float(cfg["intermediate_breach_tol"])
    touch_tol = float(cfg["touch_tolerance"])

    for j in range(len(recent_lows) - 1, 0, -1):
        p2 = recent_lows[j]
        for i in range(j - 1, -1, -1):
            p1 = recent_lows[i]
            if (p2 - p1) < min_gap:
                continue
            c1, c2 = closes[p1], closes[p2]
            if c2 <= c1:
                continue
            slope = (c2 - c1) / (p2 - p1)

            def line_at(
                k: int,
                _c1: float = c1,
                _s: float = slope,
                _p1: int = p1,
            ) -> float:
                return _c1 + _s * (k - _p1)

            # Ensure no intermediate bar broke significantly below the line up to t-1
            valid = True
            for k in range(p1 + 1, t):
                lv = line_at(k)
                if closes[k] < lv * (1.0 - breach_tol):
                    valid = False
                    break
            if not valid:
                continue
            touches = sum(
                1
                for p in recent_lows
                if p >= p1 and abs(closes[p] - line_at(p)) / max(line_at(p), 1e-6) <= touch_tol
            )
            return {
                "p1": p1,
                "p2": p2,
                "c1": c1,
                "c2": c2,
                "touches": max(2, touches),
                "line_at": line_at,
            }
    return None


def _find_latest_falling_line(
    recent_highs: Sequence[int],
    closes: Sequence[float],
    t: int,
    cfg: Mapping[str, Any],
) -> dict[str, Any] | None:
    if len(recent_highs) < 2:
        return None
    min_gap = int(cfg["min_pivot_gap"])
    breach_tol = float(cfg["intermediate_breach_tol"])
    touch_tol = float(cfg["touch_tolerance"])

    for j in range(len(recent_highs) - 1, 0, -1):
        p2 = recent_highs[j]
        for i in range(j - 1, -1, -1):
            p1 = recent_highs[i]
            if (p2 - p1) < min_gap:
                continue
            c1, c2 = closes[p1], closes[p2]
            if c2 >= c1:
                continue
            slope = (c2 - c1) / (p2 - p1)

            def line_at(
                k: int,
                _c1: float = c1,
                _s: float = slope,
                _p1: int = p1,
            ) -> float:
                return _c1 + _s * (k - _p1)

            if line_at(t) <= 0:
                continue
            valid = True
            for k in range(p1 + 1, t):
                lv = line_at(k)
                if closes[k] > lv * (1.0 + breach_tol):
                    valid = False
                    break
            if not valid:
                continue
            touches = sum(
                1
                for p in recent_highs
                if p >= p1 and abs(closes[p] - line_at(p)) / max(line_at(p), 1e-6) <= touch_tol
            )
            return {
                "p1": p1,
                "p2": p2,
                "c1": c1,
                "c2": c2,
                "touches": max(2, touches),
                "line_at": line_at,
            }
    return None


def _detect_causal_cup_handle(
    *,
    t: int,
    confirmed_highs: Sequence[int],
    closes: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    vols: Sequence[float],
    one_word_flags: Sequence[int],
    cfg: Mapping[str, Any],
) -> dict[str, Any] | None:
    min_cup = int(cfg["min_cup_days"])
    max_cup = int(cfg["max_cup_days"])
    min_h = int(cfg["min_handle_days"])
    max_h = int(cfg["max_handle_days"])
    min_depth = float(cfg["min_cup_depth"])
    max_depth = float(cfg["max_cup_depth"])

    c_now = closes[t]
    for left_idx in reversed(confirmed_highs):
        total_span = t - left_idx
        if total_span < min_cup + min_h:
            continue
        if total_span > max_cup + max_h:
            break
        left_rim = closes[left_idx]
        if left_rim <= 0:
            continue

        for h_len in range(min_h, max_h + 1):
            right_idx = t - h_len
            cup_days = right_idx - left_idx
            if cup_days < min_cup or cup_days > max_cup:
                continue
            cup_slice = closes[left_idx + 1 : right_idx]
            if len(cup_slice) < 10:
                continue
            cup_low = min(cup_slice)
            cup_low_rel = cup_slice.index(cup_low)
            if cup_low_rel < 3 or cup_low_rel > len(cup_slice) - 4:
                continue
            cup_depth = (left_rim - cup_low) / left_rim
            if not (min_depth <= cup_depth <= max_depth):
                continue

            right_rim = max(closes[max(left_idx + 1, right_idx - 2) : right_idx + 1])
            rim_ratio = right_rim / left_rim
            if not (
                float(cfg["min_right_rim_ratio"]) <= rim_ratio <= float(cfg["max_right_rim_ratio"])
            ):
                continue

            handle_high = max(highs[right_idx + 1 : t])
            handle_low = min(lows[right_idx + 1 : t])
            handle_depth = (right_rim - handle_low) / right_rim if right_rim > 0 else 1.0
            if handle_depth > float(cfg["max_handle_depth"]) or handle_low <= cup_low:
                continue

            # Shrinking volume in handle (ignore one-word-lock days!)
            cup_vols = [vols[k] for k in range(left_idx, right_idx + 1) if not one_word_flags[k]]
            handle_vols = [vols[k] for k in range(right_idx + 1, t) if not one_word_flags[k]]
            if not cup_vols or not handle_vols:
                continue
            cup_v_mean = sum(cup_vols) / len(cup_vols)
            h_v_mean = sum(handle_vols) / len(handle_vols)
            h_v_ratio = h_v_mean / cup_v_mean if cup_v_mean > 0 else 1.0
            if h_v_ratio > float(cfg["handle_vol_shrink_ratio"]):
                continue

            if c_now > handle_high * float(cfg["breakout_close_mult"]):
                return {
                    "left_idx": left_idx,
                    "right_idx": right_idx,
                    "cup_days": cup_days,
                    "cup_depth": cup_depth,
                    "handle_days": h_len,
                    "handle_depth": handle_depth,
                    "handle_high": handle_high,
                    "handle_low": handle_low,
                    "handle_vol_ratio": h_v_ratio,
                }
    return None


# --------------------------------------------------------------------------- #
# Diagnostic Evaluation on the 12 Real Cases (IN_SAMPLE_12_CASES_UNCALIBRATED)
# --------------------------------------------------------------------------- #
def _median(vals: Sequence[float]) -> float | None:
    if not vals:
        return None
    s = sorted(vals)
    m = len(s) // 2
    return s[m] if len(s) % 2 == 1 else (s[m - 1] + s[m]) / 2.0


def evaluate_patterns_diagnostic(
    *,
    cases: Mapping[str, Mapping[str, Any]],
    daily_by_case: Mapping[str, Sequence[Mapping[str, Any]]],
    slices_by_case: Mapping[str, Mapping[str, Mapping[str, Any]]],
    signals: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Compute objective in-sample diagnostic statistics across all cases."""
    per_pattern: dict[str, dict[str, Any]] = {}
    per_case_counts: dict[str, dict[str, Any]] = {}

    # Pre-index daily bars by date for each case
    idx_by_case: dict[str, dict[str, int]] = {}
    for cid, rows in daily_by_case.items():
        idx_by_case[cid] = {str(r["trade_date"]): i for i, r in enumerate(rows)}
        c = cases[cid]
        per_case_counts[cid] = {
            "case_id": cid,
            "pair_id": c["pair_id"],
            "code": c["code"],
            "name": c["name"],
            "role": c["role"],
            "total_signals": 0,
            "bull_signals": 0,
            "bear_signals": 0,
            "top_window_hits": 0,
            "lock_distorted_signals": 0,
        }

    # Pre-index HIGH_STAGNATION & EBB_BREAKDOWN bar positions
    risk_anchor_indices: dict[str, list[int]] = {}
    for cid, smap in slices_by_case.items():
        idxs: list[int] = []
        dmap = idx_by_case.get(cid, {})
        for pid in ("HIGH_STAGNATION", "EBB_BREAKDOWN"):
            if pid in smap and smap[pid]["slice_date"] in dmap:
                idxs.append(dmap[smap[pid]["slice_date"]])
        risk_anchor_indices[cid] = idxs

    case_top_covered: dict[str, bool] = {cid: False for cid in cases}

    for sig in signals:
        cid = sig["case_id"]
        pid = sig["pattern_id"]
        d = sig["trade_date"]
        c = cases[cid]
        is_pos = c["role"] in {"POSITIVE", "SYMPATHY_POSITIVE"}
        rows = daily_by_case[cid]
        i = idx_by_case[cid].get(d)
        if i is None:
            continue

        entry = per_pattern.setdefault(
            pid,
            {
                "pattern_id": pid,
                "pattern_cn": sig["pattern_cn"],
                "pattern_group": sig["pattern_group"],
                "signal_type": sig["signal_type"],
                "direction": sig["direction"],
                "total": 0,
                "pos_count": 0,
                "neg_count": 0,
                "lock_distorted": 0,
                "ret5_list": [],
                "ret10_list": [],
                "ret20_list": [],
                "stop_checked": 0,
                "stop_hit_10d": 0,
                "top_window_hit_count": 0,
                "avoid_dd20_list": [],
            },
        )
        entry["total"] += 1
        if is_pos:
            entry["pos_count"] += 1
        else:
            entry["neg_count"] += 1
        if sig.get("distortion_flag") == "DISTORTED_BY_LIMIT_LOCK":
            entry["lock_distorted"] += 1
            per_case_counts[cid]["lock_distorted_signals"] += 1

        per_case_counts[cid]["total_signals"] += 1
        c0 = float(rows[i]["hfq_close"])

        # Forward returns (+5d, +10d, +20d)
        for h_days, key in ((5, "ret5_list"), (10, "ret10_list"), (20, "ret20_list")):
            if i + h_days < len(rows) and c0 > 0:
                entry[key].append(float(rows[i + h_days]["hfq_close"]) / c0 - 1.0)

        if sig["direction"] == "BULL" and sig["signal_type"] in {"BUY_SETUP", "CONFIRM", "WATCH"}:
            per_case_counts[cid]["bull_signals"] += 1
            sp = sig.get("stop_price")
            if sp is not None and i + 1 < len(rows):
                fwd_lows = [float(rows[k]["hfq_low"]) for k in range(i + 1, min(len(rows), i + 11))]
                if fwd_lows:
                    entry["stop_checked"] += 1
                    if min(fwd_lows) <= float(sp):
                        entry["stop_hit_10d"] += 1

        if sig["direction"] == "BEAR" and sig["signal_type"] in {"WARN", "EXIT"}:
            per_case_counts[cid]["bear_signals"] += 1
            near_top = any(abs(i - a_idx) <= 5 for a_idx in risk_anchor_indices.get(cid, []))
            if near_top:
                entry["top_window_hit_count"] += 1
                per_case_counts[cid]["top_window_hits"] += 1
                case_top_covered[cid] = True
            if i + 1 < len(rows) and c0 > 0:
                fwd_closes = [
                    float(rows[k]["hfq_close"]) for k in range(i + 1, min(len(rows), i + 21))
                ]
                if fwd_closes:
                    entry["avoid_dd20_list"].append(min(fwd_closes) / c0 - 1.0)

    pattern_stats: list[dict[str, Any]] = []
    effective_signals: list[str] = []
    noisy_signals: list[str] = []

    for pid, st in sorted(per_pattern.items(), key=lambda kv: (-kv[1]["total"], kv[0])):
        r5 = st["ret5_list"]
        r10 = st["ret10_list"]
        r20 = st["ret20_list"]
        med5 = _median(r5)
        med10 = _median(r10)
        med20 = _median(r20)
        win10 = (sum(1 for x in r10 if x > 0) / len(r10)) if r10 else None
        win20 = (sum(1 for x in r20 if x > 0) / len(r20)) if r20 else None
        stop_rate = (st["stop_hit_10d"] / st["stop_checked"]) if st["stop_checked"] > 0 else None
        top_hit_rate = (
            st["top_window_hit_count"] / st["total"]
            if (st["direction"] == "BEAR" and st["total"] > 0)
            else None
        )
        med_avoid_dd20 = _median(st["avoid_dd20_list"])

        row = {
            "pattern_id": pid,
            "pattern_cn": st["pattern_cn"],
            "pattern_group": st["pattern_group"],
            "signal_type": st["signal_type"],
            "direction": st["direction"],
            "total": st["total"],
            "pos_count": st["pos_count"],
            "neg_count": st["neg_count"],
            "lock_distorted": st["lock_distorted"],
            "n_ret5": len(r5),
            "median_ret5": _r4(med5),
            "n_ret10": len(r10),
            "median_ret10": _r4(med10),
            "win_rate_10d": _r4(win10),
            "n_ret20": len(r20),
            "median_ret20": _r4(med20),
            "win_rate_20d": _r4(win20),
            "stop_checked": st["stop_checked"],
            "stop_hit_rate_10d": _r4(stop_rate),
            "top_window_hit_count": st["top_window_hit_count"],
            "top_window_hit_rate": _r4(top_hit_rate),
            "median_avoid_dd20": _r4(med_avoid_dd20),
        }
        pattern_stats.append(row)

        if (
            st["direction"] == "BULL"
            and st["signal_type"] in {"BUY_SETUP", "CONFIRM"}
            and len(r10) >= 2
        ):
            if (med10 is not None and med10 >= 0.03 and (win10 or 0) >= 0.55) or (
                med20 is not None and med20 >= 0.05 and (win20 or 0) >= 0.55
            ):
                effective_signals.append(
                    f"`{pid}` ({st['pattern_cn']}): n={st['total']} "
                    f"(正{st['pos_count']}/反{st['neg_count']}), "
                    f"+10d中位{(med10 or 0) * 100:+.1f}%(胜率{(win10 or 0) * 100:.0f}%), "
                    f"+20d中位{(med20 or 0) * 100:+.1f}%(胜率{(win20 or 0) * 100:.0f}%)"
                )
            elif med10 is not None and (med10 < 0.0 or (win10 is not None and win10 < 0.45)):
                noisy_signals.append(
                    f"`{pid}` ({st['pattern_cn']}): n={st['total']} "
                    f"(正{st['pos_count']}/反{st['neg_count']}), "
                    f"+10d中位{med10 * 100:+.1f}% (胜率{(win10 or 0) * 100:.0f}%)"
                )
        elif (
            st["direction"] == "BEAR" and st["signal_type"] in {"WARN", "EXIT"} and st["total"] >= 2
        ):
            if (top_hit_rate is not None and top_hit_rate >= 0.25) or (
                med_avoid_dd20 is not None and med_avoid_dd20 <= -0.08
            ):
                effective_signals.append(
                    f"`{pid}` ({st['pattern_cn']}): n={st['total']}, "
                    f"见顶/破位±5日命中{st['top_window_hit_count']}次, "
                    f"后续20日中位最大回撤{(med_avoid_dd20 or 0) * 100:.1f}%"
                )
            elif (
                top_hit_rate is not None
                and top_hit_rate < 0.15
                and (med_avoid_dd20 is None or med_avoid_dd20 > -0.05)
            ):
                noisy_signals.append(
                    f"`{pid}` ({st['pattern_cn']}): n={st['total']}, "
                    f"见顶/破位±5日命中仅{st['top_window_hit_count']}次"
                )

    top_covered_cases = sum(1 for v in case_top_covered.values() if v)
    return {
        "schema": "idea012.tech-patterns-summary@0.1",
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "param_status": "V1_CANDIDATE_UNCALIBRATED",
        "sample_scope": "IN_SAMPLE_12_CASES_UNCALIBRATED",
        "total_cases": len(cases),
        "total_signals": len(signals),
        "top_risk_cases_covered": top_covered_cases,
        "case_top_covered_map": case_top_covered,
        "per_case": list(per_case_counts.values()),
        "per_pattern": pattern_stats,
        "effective_signals": effective_signals,
        "noisy_signals": noisy_signals,
    }


def render_tech_patterns_diagnostic_markdown(summary: Mapping[str, Any]) -> str:
    """Render objective markdown diagnostic report for the 8 Ch-5 pattern families."""

    def _fp(v: float | None) -> str:
        return "—" if v is None else f"{v * 100:+.1f}%"

    def _fr(v: float | None) -> str:
        return "—" if v is None else f"{v * 100:.0f}%"

    lines = [
        "# IDEA-012 个股技术形态与进出场信号实测诊断报告（《趋势天哥投资战略》Ch 5）",
        "",
        "> **治理与样本声明**：`status=PROPOSED` · `authority=False` · "
        "`investment_value=UNKNOWN` · `param_status=V1_CANDIDATE_UNCALIBRATED` · "
        "**`IN_SAMPLE_12_CASES_UNCALIBRATED`**。本报告全部基于 12 个经典案例库样本内"
        "离线复盘数据计算，严格遵循 HFQ 后复权、零未来泄密（Prefix-Invariance）"
        "与一字板锁死护栏，不构成实盘交易信号。",
        "",
        "## 一、总体触发与见顶覆盖概览",
        "",
        f"- 覆盖案例数：**{summary['total_cases']}** 个（正例/助攻 + 同期反例）",
        f"- 8 大形态族累计触发信号：**{summary['total_signals']}** 条"
        "（已明确舍弃 5.11 盘口挂单与 5.12 筹码分布）",
        "- 见顶/退潮窗口（`HIGH_STAGNATION` / `EBB_BREAKDOWN` ±5 交易日）"
        f"顶部预警覆盖：**{summary['top_risk_cases_covered']}/{summary['total_cases']}** 个案例",
        "",
        "### 各案例触发统计",
        "",
        "| 配对 | 案例 | 角色 | 总信号 | 偏多信号 | 偏空/破位信号 | "
        "见顶/退潮±5日命中 | 含一字锁死标注 |",
        "|---|---|---|---:|---:|---:|---:|---:|",
    ]
    for pc in summary["per_case"]:
        lines.append(
            f"| {pc['pair_id']} | {pc['code']} {pc['name']} | {pc['role']} | "
            f"{pc['total_signals']} | {pc['bull_signals']} | "
            f"{pc['bear_signals']} | {pc['top_window_hits']} | "
            f"{pc['lock_distorted_signals']} |"
        )

    lines.extend(
        [
            "",
            "## 二、买点 / 突破 / 确认类信号样本内表现（`IN_SAMPLE_12_CASES_UNCALIBRATED`）",
            "",
            "| 形态 ID | 中文名 | 分组 | 总次数 (正/反) | +5d中位 | "
            "+10d中位 (胜率) | +20d中位 (胜率) | 10日内触止损率 |",
            "|---|---|---|---:|---:|---:|---:|---:|",
        ]
    )
    bull_rows = [r for r in summary["per_pattern"] if r["direction"] == "BULL"]
    for r in bull_rows:
        lines.append(
            f"| `{r['pattern_id']}` | {r['pattern_cn']} | {r['pattern_group']} | "
            f"{r['total']} ({r['pos_count']}/{r['neg_count']}) | {_fp(r['median_ret5'])} | "
            f"{_fp(r['median_ret10'])} ({_fr(r['win_rate_10d'])}) | "
            f"{_fp(r['median_ret20'])} ({_fr(r['win_rate_20d'])}) | {_fr(r['stop_hit_rate_10d'])} |"
        )

    lines.extend(
        [
            "",
            "## 三、顶部预警 / 破位离场类信号样本内表现（`IN_SAMPLE_12_CASES_UNCALIBRATED`）",
            "",
            "| 形态 ID | 中文名 | 分组 | 总次数 (正/反) | "
            "见顶/退潮±5日命中 (命中率) | 后续20日中位最大回撤 | +10d中位收益 |",
            "|---|---|---|---:|---:|---:|---:|",
        ]
    )
    bear_rows = [r for r in summary["per_pattern"] if r["direction"] != "BULL"]
    for r in bear_rows:
        lines.append(
            f"| `{r['pattern_id']}` | {r['pattern_cn']} | {r['pattern_group']} | "
            f"{r['total']} ({r['pos_count']}/{r['neg_count']}) | "
            f"{r['top_window_hit_count']} ({_fr(r['top_window_hit_rate'])}) | "
            f"{_fp(r['median_avoid_dd20'])} | {_fp(r['median_ret10'])} |"
        )

    lines.extend(["", "## 四、诚实客观清单：相对有效信号 vs 高噪声信号（样本内观察）", ""])
    lines.append("### 相对有效信号（样本内胜率/回撤规避占优）")
    if summary["effective_signals"]:
        for item in summary["effective_signals"]:
            lines.append(f"- {item}")
    else:
        lines.append("- 当前 12 案例样本量较小，暂无满足阈值的高置信信号。")

    lines.append("")
    lines.append("### 偏高噪声 / 需结合大盘环境与主线逻辑过滤的信号")
    if summary["noisy_signals"]:
        for item in summary["noisy_signals"]:
            lines.append(f"- {item}")
    else:
        lines.append("- 当前未出现显著负收益高噪声簇（仍须注意样本量有限，未做样本外验证）。")

    lines.extend(
        [
            "",
            "## 五、工程合规与数据红线声明",
            "",
            "- **严格因果（Prefix-Invariance）**：全部 8 大形态族仅用 `0..t` 历史 K 线；"
            "趋势线/双头/杯柄波段高低点（`L=3`）均在 `t >= pivot + 3` 确认后启用；"
            "周线形态仅在周末交易日定型输出。",
            "- **HFQ 与一字板锁死护栏**：几何、缺口与止损位全用 HFQ 后复权；"
            "`one_word_lock_flag == 1` 的一字锁死日绝不误判为健康缩量洗盘或无量假突破，"
            "并显性透传 `DISTORTED_BY_LIMIT_LOCK`。",
            "- **延展期量能口径**：单日量比统一使用连续对齐的 "
            "`volume[t] / mean(volume[t-20:t])`，`2026-09-30` 后绝不伪造 `amount`。",
            "",
        ]
    )
    return "\n".join(lines)
