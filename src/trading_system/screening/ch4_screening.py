"""Mainline Module 2 Ch-4 screening engine (ported from IDEA-001 M4).

Purely offline (0 network requests), strictly PIT-compliant deterministic engine:
1. Earnings Gap Scanner (Ch 4.5): strict ``event_day = min(trade_date > notice_date)``,
   true vs fake non-recurring gap discrimination, +3/+5/+10d fill tracking, and
   +10/+20/+60d excess-return in-sample diagnostic.
2. Valuation PEG + Peer Comparison + Low-PE Declining Earnings Trap + Small-Cap
   Loss / ST Redline Guard (Ch 4.4 & Ch 2.4).
3. Crash-Day Resilience Screener (Ch 2.4): CSI300 <= -1.5% crash days (or
   FALLBACK_WORST_5_DAYS) over trailing 120 trading days.
4. Buy-Before-6 Checklist (Ch 4.8) + Five-Dimension Resonance Card (Ch 5.14)
   integrating an optional read-only sector radar snapshot and the mainline
   Ch-5 technical pattern engine.
"""

from __future__ import annotations

import json
import sqlite3
import statistics
from collections.abc import Mapping, Sequence
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from types import ModuleType
from typing import Any, cast

from trading_system.screening import tech_patterns
from trading_system.screening.stock_selector import BANK_EXEMPT
from trading_system.screening.tech_patterns import (
    load_tech_patterns_config,
)

SCHEMA_CH4_RULES = "idea001.tiange-ch4-rules@0.1"
BANK_RISK_FLAG = "BANK_RISK_FLAG"
PARAM_STATUS = "V1_CANDIDATE_UNCALIBRATED"

_CONFIG_DIR = Path(__file__).resolve().parent / "configs"
DEFAULT_CH4_RULES_PATH = _CONFIG_DIR / "v3_tiange_ch4_rules.json"


def d(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    try:
        num = Decimal(str(value))
    except InvalidOperation, ValueError:
        return None
    return num if num.is_finite() else None


def q4(value: Decimal | float | None) -> str | None:
    num = d(value)
    if num is None:
        return None
    return str(num.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))


def q2(value: Decimal | float | None) -> str | None:
    num = d(value)
    if num is None:
        return None
    return str(num.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def load_ch4_screening_rules(
    path: Path | str | None = None,
) -> dict[str, Any]:
    """Load the packaged Ch-4 / Ch-2.4 screening rules."""
    cfg_path = Path(path) if path is not None else DEFAULT_CH4_RULES_PATH
    raw: dict[str, Any] = json.loads(cfg_path.read_text(encoding="utf-8"))
    if raw.get("schema") != SCHEMA_CH4_RULES:
        raise ValueError(f"unexpected Ch4 rules schema: {raw.get('schema')}")
    if raw.get("status") != "PROPOSED":
        raise ValueError("Ch4 rules must keep status=PROPOSED")
    if raw.get("authority") is not False:
        raise ValueError("Ch4 rules must enforce authority=false")
    if raw.get("investment_value") != "UNKNOWN":
        raise ValueError("Ch4 rules must keep investment_value=UNKNOWN")
    if raw.get("param_status") != PARAM_STATUS:
        raise ValueError("Ch4 rules must stay V1_CANDIDATE_UNCALIBRATED")
    return raw


def load_ch4_rules(path: Path | str | None = None) -> dict[str, Any]:
    """Backward-compatible alias for :func:`load_ch4_screening_rules`."""
    return load_ch4_screening_rules(path)


def prior_year_date(report_date: str) -> str:
    return f"{int(report_date[:4]) - 1}{report_date[4:]}"


def load_pit_facts(
    conn: sqlite3.Connection,
    secucode: str,
    as_of_date: str,
) -> dict[str, dict[str, Any]]:
    """Strict PIT loader: ``notice_date < as_of_date`` (same-day excluded)."""
    rows = conn.execute(
        "SELECT report_date, standard_account, value_text, status, notice_date "
        "FROM standard_facts WHERE secucode=? ORDER BY report_date",
        (secucode,),
    ).fetchall()
    by_date: dict[str, dict[str, Any]] = {}
    for row in rows:
        notice = row["notice_date"]
        if not notice or notice >= as_of_date:
            continue
        bucket = by_date.setdefault(str(row["report_date"]), {"notice_date": notice})
        if notice > bucket["notice_date"]:
            bucket["notice_date"] = notice
        bucket[str(row["standard_account"])] = (
            d(row["value_text"]) if row["status"] == "MAPPED" else None
        )
    return by_date


# --------------------------------------------------------------------------- #
# Optional read-only sector radar bridge & mainline Ch-5 pattern engine
# --------------------------------------------------------------------------- #
def load_idea006_sector_context(
    radar_path: Path | str | None = None,
) -> dict[str, dict[str, Any]]:
    """Read-only index of an optional sector radar daily snapshot."""
    if radar_path is None:
        return {}
    radar_file = Path(radar_path)
    if not radar_file.is_file():
        return {}
    raw = json.loads(radar_file.read_text(encoding="utf-8"))
    index: dict[str, dict[str, Any]] = {}
    for sec in raw.get("pilot_sectors") or []:
        industry = sec.get("industry")
        if not industry:
            continue
        daily = sec.get("daily") or []
        daily_sorted = sorted(daily, key=lambda x: x.get("date", ""))
        index[industry] = {
            "industry": industry,
            "etf": sec.get("etf"),
            "etf_name": sec.get("etf_name"),
            "latest": sec.get("latest") or (daily_sorted[-1] if daily_sorted else None),
            "daily": daily_sorted,
            "dates": [x["date"] for x in daily_sorted if x.get("date")],
            "by_date": {x["date"]: x for x in daily_sorted if x.get("date")},
        }
    return index


def lookup_sector_record(
    sector_index: Mapping[str, Mapping[str, Any]],
    industry: str,
    target_date: str,
) -> dict[str, Any] | None:
    entry = sector_index.get(industry)
    if not entry:
        return None
    dates = entry["dates"]
    # Latest available sector record <= target_date (strictly causal)
    eligible = [dt for dt in dates if dt <= target_date]
    if not eligible:
        return None
    return cast(dict[str, Any], entry["by_date"][eligible[-1]])


def evaluate_sector_prosperity(
    sector_index: Mapping[str, Mapping[str, Any]],
    industry: str,
    as_of_date: str,
) -> dict[str, Any]:
    """Evaluate Ch 4.8 Item 1 (industry prosperity) from IDEA-006 read-only."""
    rec = lookup_sector_record(sector_index, industry, as_of_date)
    if rec is None:
        return {
            "status": "UNKNOWN",
            "reason": "SECTOR_NOT_IN_IDEA006_OR_NO_HISTORY",
            "authority": False,
            "investment_value": "UNKNOWN",
            "param_status": PARAM_STATUS,
            "sector_date": None,
            "stage": "SECTOR_CONTEXT_UNKNOWN",
            "top_stagnation": None,
            "tail_ebb_warning": None,
            "rs20": None,
            "rs60": None,
        }

    top_stag = bool((rec.get("top_stagnation") or {}).get("triggered"))
    proxy = rec.get("proxy") or {}
    tail_ebb = bool(proxy.get("tail_ebb_warning"))
    above_ma20 = proxy.get("sector_above_ma20")
    dom_stage = rec.get("dominant_stage_proxy") or "未知"
    eng_four = rec.get("engine_four_state") or "未知"
    prx_four = rec.get("proxy_four_state") or "未知"
    scen = rec.get("scenario_states") or {}
    breakdown_ebb = scen.get("breakdown_ebb") == "ACTIVE"
    rs20 = rec.get("rs20")
    rs60 = rec.get("rs60")

    stage_label = f"{eng_four}/{dom_stage}"
    if top_stag:
        status, reason = "FAIL", "TOP_STAGNATION"
    elif tail_ebb:
        status, reason = "FAIL", "TAIL_EBB_WARNING"
    elif dom_stage == "退潮" or eng_four == "减弱" or prx_four == "减弱" or breakdown_ebb:
        status, reason = "FAIL", f"SECTOR_EBB_OR_WEAKENING({stage_label})"
    elif above_ma20 is True or (rs20 is not None and rs20 >= 0) or (rs60 is not None and rs60 >= 0):
        status = "PASS"
        rs20_s = f"{rs20 * 100:+.1f}%" if rs20 is not None else "—"
        rs60_s = f"{rs60 * 100:+.1f}%" if rs60 is not None else "—"
        reason = f"OK(date={rec.get('date')}, stage={stage_label}, rs20={rs20_s}, rs60={rs60_s})"
    else:
        status, reason = "FAIL", f"SECTOR_BELOW_MA20_AND_WEAK(stage={stage_label})"

    return {
        "status": status,
        "reason": reason,
        "authority": False,
        "investment_value": "UNKNOWN",
        "param_status": PARAM_STATUS,
        "sector_date": rec.get("date"),
        "stage": stage_label,
        "top_stagnation": top_stag,
        "tail_ebb_warning": tail_ebb,
        "sector_above_ma20": above_ma20,
        "rs20": q4(rs20),
        "rs60": q4(rs60),
    }


def load_ch5_pattern_engine() -> tuple[ModuleType, dict[str, Any]]:
    """Return the mainline Ch-5 pattern module and its packaged config."""
    return tech_patterns, load_tech_patterns_config()


def load_idea012_engine() -> tuple[ModuleType, dict[str, Any]]:
    """Backward-compatible name for :func:`load_ch5_pattern_engine`."""
    return load_ch5_pattern_engine()


def load_hfq_bars(
    price_conn: sqlite3.Connection,
    secucode: str,
    as_of_date: str | None = None,
) -> list[dict[str, Any]]:
    """Load ascending HFQ OHLCV bars from local price_store.sqlite."""
    if as_of_date:
        rows = price_conn.execute(
            "SELECT trade_date, hfq_open, hfq_high, hfq_low, hfq_close, volume "
            "FROM daily_prices WHERE secucode=? AND trade_date<=? ORDER BY trade_date",
            (secucode, as_of_date),
        ).fetchall()
    else:
        rows = price_conn.execute(
            "SELECT trade_date, hfq_open, hfq_high, hfq_low, hfq_close, volume "
            "FROM daily_prices WHERE secucode=? ORDER BY trade_date",
            (secucode,),
        ).fetchall()

    bars: list[dict[str, Any]] = []
    prev_close: float | None = None
    for row in rows:
        c = float(row["hfq_close"])
        o = float(row["hfq_open"]) if row["hfq_open"] is not None else c
        h = float(row["hfq_high"]) if row["hfq_high"] is not None else c
        low = float(row["hfq_low"]) if row["hfq_low"] is not None else c
        v = float(row["volume"]) if row["volume"] is not None else 0.0
        one_word = 1 if (h > 0 and abs(h - low) < 1e-9) else 0
        limit_down = (
            1 if (prev_close and prev_close > 0 and (c / prev_close - 1.0) <= -0.095) else 0
        )
        bars.append(
            {
                "trade_date": row["trade_date"],
                "hfq_open": o,
                "hfq_high": h,
                "hfq_low": low,
                "hfq_close": c,
                "volume": v,
                "one_word_lock_flag": one_word,
                "limit_down_flag": limit_down,
                "tech_distortion_flag": "DISTORTED_BY_LIMIT_LOCK" if one_word else "CLEAN",
            }
        )
        prev_close = c
    return bars


def run_ch5_patterns_for_stock(
    bars: Sequence[Mapping[str, Any]],
    *,
    code: str,
    rules: Mapping[str, Any],
    idea012_mod: Any | None = None,
    idea012_cfg: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run IDEA-012 Ch 5 patterns read-only on trailing lookback bars and summarize."""
    bc = rules["buy_checklist_and_resonance"]
    lookback = int(bc.get("ch5_lookback_bars", 260))
    recent_days = int(bc.get("ch5_recent_signal_days", 15))
    break_days = int(bc.get("trendline_break_lookback_days", 10))
    neg_set = set(bc.get("negative_ch5_warnings") or [])
    break_set = set(bc.get("uptrend_break_patterns") or [])
    reclaim_set = set(bc.get("uptrend_reclaim_patterns") or [])

    window_bars = list(bars[-lookback:]) if len(bars) > lookback else list(bars)
    if not window_bars:
        return {
            "status": "PROPOSED",
            "authority": False,
            "investment_value": "UNKNOWN",
            "param_status": PARAM_STATUS,
            "total_signals_260d": 0,
            "recent_signals_15d": [],
            "latest_bull_signal": None,
            "latest_bear_signal": None,
            "has_active_uptrend_break_10d": False,
            "has_negative_vol_top_15d": False,
            "recommended_stop_price_hfq": None,
            "stop_price_source": "UNAVAILABLE",
        }

    if idea012_mod is None or idea012_cfg is None:
        idea012_mod, idea012_cfg = load_ch5_pattern_engine()

    all_signals = idea012_mod.detect_patterns(window_bars, case_id=code, config=idea012_cfg)
    cutoff_15 = window_bars[max(0, len(window_bars) - recent_days)]["trade_date"]
    cutoff_10 = window_bars[max(0, len(window_bars) - break_days)]["trade_date"]

    recent_15 = [s for s in all_signals if s["trade_date"] >= cutoff_15]
    recent_10 = [s for s in all_signals if s["trade_date"] >= cutoff_10]

    bull_recent = [
        s
        for s in recent_15
        if s["direction"] == "BULL" and s["signal_type"] in ("BUY_SETUP", "CONFIRM", "WATCH")
    ]
    bear_recent = [
        s for s in recent_15 if s["direction"] == "BEAR" or s["signal_type"] in ("WARN", "EXIT")
    ]
    latest_bull = bull_recent[-1] if bull_recent else None
    latest_bear = bear_recent[-1] if bear_recent else None

    # Active uptrend break within last 10 trading days unless reclaimed later
    last_break_date = max(
        (s["trade_date"] for s in recent_10 if s["pattern_id"] in break_set),
        default=None,
    )
    last_reclaim_date = max(
        (s["trade_date"] for s in recent_10 if s["pattern_id"] in reclaim_set),
        default=None,
    )
    active_uptrend_break = bool(
        last_break_date is not None
        and (last_reclaim_date is None or last_reclaim_date <= last_break_date)
    )
    has_neg_top = any(s["pattern_id"] in neg_set for s in recent_15)

    # Stop price: prefer latest Ch 5 bull setup stop_price; else MA20 fallback
    closes = [b["hfq_close"] for b in window_bars]
    ma20 = (sum(closes[-20:]) / 20.0) if len(closes) >= 20 else None
    if latest_bull and latest_bull.get("stop_price") is not None:
        rec_stop = q4(latest_bull["stop_price"])
        stop_src = f"CH5:{latest_bull['pattern_id']}@{latest_bull['trade_date']}"
    elif ma20 is not None:
        rec_stop = q4(ma20)
        stop_src = "CH7_2_MA20_FALLBACK"
    else:
        rec_stop = None
        stop_src = "UNAVAILABLE"

    return {
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "param_status": PARAM_STATUS,
        "total_signals_260d": len(all_signals),
        "recent_signals_15d": [
            {
                "trade_date": s["trade_date"],
                "pattern_id": s["pattern_id"],
                "pattern_cn": s["pattern_cn"],
                "signal_type": s["signal_type"],
                "direction": s["direction"],
                "ref_price": s["ref_price"],
                "stop_price": s["stop_price"],
                "vol_ratio": s["vol_ratio"],
                "distortion_flag": s["distortion_flag"],
            }
            for s in reversed(recent_15)
        ],
        "latest_bull_signal": None
        if latest_bull is None
        else {
            "trade_date": latest_bull["trade_date"],
            "pattern_id": latest_bull["pattern_id"],
            "pattern_cn": latest_bull["pattern_cn"],
            "signal_type": latest_bull["signal_type"],
            "stop_price": latest_bull["stop_price"],
        },
        "latest_bear_signal": None
        if latest_bear is None
        else {
            "trade_date": latest_bear["trade_date"],
            "pattern_id": latest_bear["pattern_id"],
            "pattern_cn": latest_bear["pattern_cn"],
            "signal_type": latest_bear["signal_type"],
            "stop_price": latest_bear["stop_price"],
        },
        "has_active_uptrend_break_10d": active_uptrend_break,
        "has_negative_vol_top_15d": has_neg_top,
        "recommended_stop_price_hfq": rec_stop,
        "stop_price_source": stop_src,
    }


# --------------------------------------------------------------------------- #
# 1. Earnings Gap Scanner (Ch 4.5)
# --------------------------------------------------------------------------- #
def _median_and_win(values: Sequence[float]) -> dict[str, Any]:
    if not values:
        return {"n": 0, "median_excess": None, "mean_excess": None, "win_rate": None}
    med = statistics.median(values)
    mean = sum(values) / len(values)
    win = sum(1 for v in values if v > 0) / len(values)
    return {
        "n": len(values),
        "median_excess": q4(med),
        "mean_excess": q4(mean),
        "win_rate": q4(win),
    }


def scan_earnings_gaps(
    *,
    fin_conn: sqlite3.Connection,
    price_conn: sqlite3.Connection,
    universe: Mapping[str, Mapping[str, Any]],
    sector_index: Mapping[str, Mapping[str, Any]],
    rules: Mapping[str, Any],
    as_of_date: str,
) -> dict[str, Any]:
    """Scan all disclosed earnings events with strict ``event_day > notice_date`` PIT."""
    eg = rules["earnings_gap"]
    scan_start = str(eg["scan_start_date"])
    gap_mult = float(eg["gap_low_over_prev_high_mult"])
    true_min = Decimal(str(eg["true_gap_min_adj_np_yoy"]))
    fake_max = Decimal(str(eg["fake_gap_max_adj_np_yoy"]))
    track_windows = [int(x) for x in eg["track_windows"]]
    fwd_windows = [int(x) for x in eg["forward_windows"]]

    bench_bars = load_hfq_bars(price_conn, "000300.SH", as_of_date)
    bench_dates = [b["trade_date"] for b in bench_bars]
    bench_idx_map = {dt: i for i, dt in enumerate(bench_dates)}

    events: list[dict[str, Any]] = []

    for code, meta in sorted(universe.items()):
        bars = load_hfq_bars(price_conn, code, as_of_date)
        if len(bars) < 2:
            continue
        trade_dates = [b["trade_date"] for b in bars]
        # Load all facts with notice_date < as_of_date
        facts = load_pit_facts(fin_conn, code, as_of_date)

        # Group simultaneous disclosures (e.g. FY + Q1 released on same notice_date)
        # by (event_idx, event_day) so a single gap is never double-counted.
        grouped_by_event: dict[int, list[tuple[str, str]]] = {}
        for report_date in sorted(facts):
            notice_date = facts[report_date].get("notice_date")
            if not notice_date:
                continue
            # Strictly greater than notice_date (conservative PIT for date-only notice)
            event_idx = None
            for idx, td in enumerate(trade_dates):
                if td > notice_date:
                    event_idx = idx
                    break
            if event_idx is None or event_idx < 1:
                continue
            event_day = trade_dates[event_idx]
            if event_day < scan_start or event_day > as_of_date:
                continue
            grouped_by_event.setdefault(event_idx, []).append((report_date, notice_date))

        for event_idx, disclosures in sorted(grouped_by_event.items()):
            # Pick newest report_date as primary catalyst when FY + Q1 are co-disclosed
            disclosures.sort(key=lambda x: x[0])
            report_date, notice_date = disclosures[-1]
            co_disclosed = [rd for rd, _ in disclosures[:-1]]
            event_day = trade_dates[event_idx]
            row = facts[report_date]

            prev_bar = bars[event_idx - 1]
            ev_bar = bars[event_idx]
            prev_high = prev_bar["hfq_high"]
            prev_close = prev_bar["hfq_close"]
            if prev_high <= 0 or prev_close <= 0:
                continue

            has_gap = ev_bar["hfq_low"] > prev_high * gap_mult
            gap_bottom = prev_high
            open_gap_pct = ev_bar["hfq_open"] / prev_close - 1.0
            close_gap_pct = ev_bar["hfq_close"] / prev_close - 1.0
            low_gap_pct = ev_bar["hfq_low"] / prev_high - 1.0

            prior = facts.get(prior_year_date(report_date), {})
            adj_np = d(row.get("net_profit_adjusted"))
            adj_np_prior = d(prior.get("net_profit_adjusted"))
            adj_np_yoy = (
                None
                if adj_np is None or adj_np_prior in (None, 0)
                else (adj_np - adj_np_prior) / abs(adj_np_prior)
            )
            np_parent = d(row.get("net_profit_parent"))
            np_parent_prior = d(prior.get("net_profit_parent"))
            np_parent_yoy = (
                None
                if np_parent is None or np_parent_prior in (None, 0)
                else (np_parent - np_parent_prior) / abs(np_parent_prior)
            )

            event_type: str | None = None
            if has_gap:
                if (
                    adj_np is not None
                    and adj_np > 0
                    and adj_np_yoy is not None
                    and adj_np_yoy >= true_min
                ):
                    event_type = "TRUE_EARNINGS_GAP"
                elif (adj_np is not None and adj_np <= 0) or (
                    adj_np_yoy is not None and adj_np_yoy < fake_max
                ):
                    event_type = "FAKE_NON_RECURRING_GAP"
                else:
                    event_type = "UNCLASSIFIED_GAP"
            else:
                if (
                    adj_np is not None
                    and adj_np > 0
                    and adj_np_yoy is not None
                    and adj_np_yoy >= true_min
                ):
                    event_type = "EARNINGS_SURPRISE_NO_GAP"

            if event_type is None:
                continue

            # Sector prosperity context on event_day
            sec_eval = evaluate_sector_prosperity(sector_index, meta["industry"], event_day)
            sector_ctx = (
                sec_eval["stage"] if sec_eval["status"] != "UNKNOWN" else "SECTOR_CONTEXT_UNKNOWN"
            )

            # Follow-up gap tracking (+3/+5/+10d)
            gap_tracking: dict[str, str] = {}
            if has_gap:
                for h in track_windows:
                    if event_idx + h >= len(bars):
                        gap_tracking[f"+{h}d"] = "INSUFFICIENT_POST_BARS"
                        continue
                    post = bars[event_idx + 1 : event_idx + h + 1]
                    if any(b["hfq_close"] < gap_bottom for b in post):
                        gap_tracking[f"+{h}d"] = "GAP_BROKEN_ABANDON"
                    elif any(b["hfq_low"] < gap_bottom for b in post):
                        gap_tracking[f"+{h}d"] = "PARTIAL_FILL_WATCH"
                    else:
                        gap_tracking[f"+{h}d"] = "UNFILLED_STRONG"

            # Forward excess returns (+10/+20/+60d) vs 000300.SH from event_day close
            fwd_excess: dict[str, str | None] = {}
            b_idx = bench_idx_map.get(event_day)
            for h in fwd_windows:
                if event_idx + h >= len(bars) or b_idx is None or b_idx + h >= len(bench_bars):
                    fwd_excess[f"+{h}d"] = None
                    continue
                s_ret = bars[event_idx + h]["hfq_close"] / ev_bar["hfq_close"] - 1.0
                b_ret = bench_bars[b_idx + h]["hfq_close"] / bench_bars[b_idx]["hfq_close"] - 1.0
                fwd_excess[f"+{h}d"] = q4(s_ret - b_ret)

            events.append(
                {
                    "code": code,
                    "name": meta["name"],
                    "industry": meta["industry"],
                    "report_date": report_date,
                    "co_disclosed_report_dates": co_disclosed,
                    "notice_date": notice_date,
                    "event_day": event_day,
                    "event_type": event_type,
                    "has_upward_gap": has_gap,
                    "gap_bottom_hfq": q4(gap_bottom) if has_gap else None,
                    "open_gap_pct": q4(open_gap_pct),
                    "close_gap_pct": q4(close_gap_pct),
                    "low_over_prev_high_pct": q4(low_gap_pct),
                    "adj_np_yoy": q4(adj_np_yoy),
                    "np_parent_yoy": q4(np_parent_yoy),
                    "adj_np_positive": None if adj_np is None else bool(adj_np > 0),
                    "sector_context": sector_ctx,
                    "sector_prosperity_status": sec_eval["status"],
                    "gap_tracking": gap_tracking,
                    "forward_excess_vs_hs300": fwd_excess,
                }
            )

    events.sort(key=lambda e: (e["event_day"], e["code"]), reverse=True)

    # Aggregate in-sample diagnostic by event_type
    diag_by_type: dict[str, Any] = {}
    for etype in (
        "TRUE_EARNINGS_GAP",
        "FAKE_NON_RECURRING_GAP",
        "UNCLASSIFIED_GAP",
        "EARNINGS_SURPRISE_NO_GAP",
    ):
        subset = [e for e in events if e["event_type"] == etype]
        horizons: dict[str, Any] = {}
        for h in fwd_windows:
            key = f"+{h}d"
            vals = [
                float(e["forward_excess_vs_hs300"][key])
                for e in subset
                if e["forward_excess_vs_hs300"].get(key) is not None
            ]
            horizons[key] = _median_and_win(vals)
        track_dist: dict[str, int] = {}
        for e in subset:
            st10 = e["gap_tracking"].get("+10d")
            if st10:
                track_dist[st10] = track_dist.get(st10, 0) + 1
        diag_by_type[etype] = {
            "count": len(subset),
            "post_10d_gap_tracking": track_dist,
            "forward_excess_vs_hs300": horizons,
        }

    return {
        "schema": "idea001.earnings-gap-scan@0.1",
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "param_status": PARAM_STATUS,
        "diagnostic_label": eg["diagnostic_label"],
        "pit_mapping_rule": eg["pit_mapping_rule"],
        "scan_range": [scan_start, as_of_date],
        "total_events": len(events),
        "summary_by_type": diag_by_type,
        "events": events,
    }


# --------------------------------------------------------------------------- #
# 2. Valuation PEG + Peer Median + Low-PE Trap + Earnings Trend + Small Loss/ST
# --------------------------------------------------------------------------- #
def compute_peer_median_pe(
    cards_v3: Mapping[str, Mapping[str, Any]],
    rules: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    """Compute industry median positive PE(TTM) with small-sample flagging."""
    min_n = int(rules["valuation_and_earnings_guards"]["min_peer_count"])
    by_ind: dict[str, list[float]] = {}
    for card in cards_v3.values():
        pe = d((card.get("valuation") or {}).get("pe_ttm"))
        if pe is not None and pe > 0:
            by_ind.setdefault(card["industry"], []).append(float(pe))
    out: dict[str, dict[str, Any]] = {}
    for ind, vals in sorted(by_ind.items()):
        out[ind] = {
            "peer_n": len(vals),
            "median_pe": q2(statistics.median(vals)),
            "sample_status": "OK" if len(vals) >= min_n else "SMALL_PEER_SAMPLE",
        }
    return out


def _recent_adj_np_history(
    facts: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Return ascending PIT periods with adj_np and YoY (cumulative & single-quarter)."""
    out: list[dict[str, Any]] = []
    for dt in sorted(facts):
        row = facts[dt]
        adj = d(row.get("net_profit_adjusted"))
        prior = facts.get(prior_year_date(dt), {})
        adj_prior = d(prior.get("net_profit_adjusted"))
        yoy = None if adj is None or adj_prior in (None, 0) else (adj - adj_prior) / abs(adj_prior)
        out.append({"report_date": dt, "adj_np": adj, "adj_np_yoy": yoy})
    return out


def evaluate_valuation_and_guards(
    *,
    code: str,
    name: str,
    industry: str,
    is_bank: bool,
    facts: Mapping[str, Mapping[str, Any]],
    valuation: Mapping[str, Any],
    peer_pe_map: Mapping[str, Mapping[str, Any]],
    rules: Mapping[str, Any],
) -> dict[str, Any]:
    """Ch 4.4 PEG / peer PE / low-PE declining trap + Ch 2.4 small-cap loss & ST."""
    vg = rules["valuation_and_earnings_guards"]
    pe_ttm = d(valuation.get("pe_ttm"))
    pb = d(valuation.get("pb_via_bps"))
    mktcap_yi = d(valuation.get("market_cap_yi"))

    hist = _recent_adj_np_history(facts)
    latest_yoy = hist[-1]["adj_np_yoy"] if hist else None

    # 1. PEG
    min_growth = Decimal(str(vg["peg_min_adj_np_yoy"]))
    peg: Decimal | None = None
    if is_bank:
        peg_status = BANK_EXEMPT
    elif pe_ttm is None or pe_ttm <= 0:
        peg_status = "NOT_APPLICABLE_NONPOSITIVE_PE"
    elif latest_yoy is None:
        peg_status = "MISSING_GROWTH"
    elif latest_yoy <= 0:
        peg_status = "NOT_APPLICABLE_NEG_GROWTH"
    elif latest_yoy <= min_growth:
        peg_status = "NOT_APPLICABLE_LOW_GROWTH"
    else:
        peg = pe_ttm / (latest_yoy * Decimal("100"))
        if peg < Decimal(str(vg["peg_attractive_below"])):
            peg_status = "PEG_ATTRACTIVE"
        elif peg <= Decimal(str(vg["peg_fair_max"])):
            peg_status = "PEG_FAIR"
        else:
            peg_status = "PEG_EXPENSIVE"

    # 2. Peer median PE
    peer_info = peer_pe_map.get(industry) or {
        "peer_n": 0,
        "median_pe": None,
        "sample_status": "SMALL_PEER_SAMPLE",
    }
    peer_med = d(peer_info.get("median_pe"))
    pe_vs_peer = (
        None if pe_ttm is None or pe_ttm <= 0 or peer_med in (None, 0) else pe_ttm / peer_med
    )

    # 3. Earnings trend & Low-PE declining earnings trap
    k_up = int(vg["earnings_trend_up_consecutive_periods"])
    k_trap = int(vg["low_pe_trap_consecutive_declining_periods"])
    recent_yoys = [x["adj_np_yoy"] for x in hist[-k_up:]]
    earnings_trend_up = len(recent_yoys) >= k_up and all(
        y is not None and y > 0 for y in recent_yoys
    )
    recent_trap_yoys = [x["adj_np_yoy"] for x in hist[-k_trap:]]
    consecutive_declining = len(recent_trap_yoys) >= k_trap and all(
        y is not None and y < 0 for y in recent_trap_yoys
    )
    low_pe_trap = bool(
        pe_ttm is not None
        and Decimal(0) < pe_ttm < Decimal(str(vg["low_pe_trap_max_pe"]))
        and consecutive_declining
    )

    # 4. Earnings-season small-cap loss red flag (Ch 2.4) & ST hard redline (Ch 7.4)
    k_loss = int(vg["small_cap_loss_consecutive_periods"])
    recent_adjs = [x["adj_np"] for x in hist[-k_loss:]]
    fy_adjs = [x["adj_np"] for x in hist if x["report_date"].endswith("-12-31")][-k_loss:]
    consec_loss = (
        len(recent_adjs) >= k_loss and all(a is not None and a < 0 for a in recent_adjs)
    ) or (len(fy_adjs) >= k_loss and all(a is not None and a < 0 for a in fy_adjs))
    small_loss_flag = bool(
        mktcap_yi is not None
        and mktcap_yi < Decimal(str(vg["small_cap_loss_max_mktcap_yi"]))
        and consec_loss
    )

    name_upper = (name or "").upper()
    st_tokens = [str(t).upper() for t in vg.get("st_name_tokens", ["ST", "*ST"])]
    st_reject = any(tok in name_upper for tok in st_tokens)

    flags: list[str] = []
    if st_reject:
        flags.append("ST_REDLINE_REJECT")
    if small_loss_flag:
        flags.append("EARNINGS_SEASON_SMALL_LOSS_RED_FLAG")
    if low_pe_trap:
        flags.append("LOW_PE_DECLINING_EARNINGS_TRAP")

    return {
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "param_status": PARAM_STATUS,
        "pe_ttm": q2(pe_ttm),
        "pb_via_bps": q2(pb),
        "market_cap_yi": q2(mktcap_yi),
        "latest_adj_np_yoy": q4(latest_yoy),
        "peg": q2(peg),
        "peg_status": peg_status,
        "peer_median_pe": peer_info.get("median_pe"),
        "peer_n": peer_info.get("peer_n", 0),
        "peer_sample_status": peer_info.get("sample_status"),
        "pe_vs_peer_median": q2(pe_vs_peer),
        "earnings_trend_status": "EARNINGS_TREND_UP"
        if earnings_trend_up
        else "EARNINGS_TREND_NOT_UP",
        "earnings_trend_up": earnings_trend_up,
        "recent_adj_np_yoys": [
            {"report_date": x["report_date"], "adj_np_yoy": q4(x["adj_np_yoy"])} for x in hist[-4:]
        ],
        "low_pe_declining_trap": low_pe_trap,
        "small_cap_loss_red_flag": small_loss_flag,
        "st_redline_reject": st_reject,
        "ch4_flags": flags,
    }


# --------------------------------------------------------------------------- #
# 3. Crash-Day Resilience Screener (Ch 2.4)
# --------------------------------------------------------------------------- #
def compute_crash_day_resilience(
    *,
    price_conn: sqlite3.Connection,
    universe: Mapping[str, Mapping[str, Any]],
    rules: Mapping[str, Any],
    as_of_date: str,
) -> dict[str, Any]:
    """Rank 34 stocks by resilience on CSI300 crash days over trailing 120 bars."""
    cr = rules["crash_day_resilience"]
    bench_code = str(cr["benchmark_code"])
    lookback = int(cr["lookback_trading_days"])
    thresh = float(cr["crash_ret_threshold"])
    min_days = int(cr["min_crash_days"])
    fallback_n = int(cr["fallback_worst_n_days"])
    ma_win = int(cr["ma_window"])

    bench_bars = load_hfq_bars(price_conn, bench_code, as_of_date)
    # Need lookback + 1 bars to compute lookback daily returns
    recent_bench = bench_bars[-(lookback + 1) :] if len(bench_bars) > lookback + 1 else bench_bars
    bench_rets: list[tuple[str, float]] = []
    for i in range(1, len(recent_bench)):
        c0 = recent_bench[i - 1]["hfq_close"]
        c1 = recent_bench[i]["hfq_close"]
        if c0 > 0:
            bench_rets.append((recent_bench[i]["trade_date"], c1 / c0 - 1.0))

    crash_days = [(dt, r) for dt, r in bench_rets if r <= thresh]
    if len(crash_days) >= min_days:
        selection_mode = "THRESHOLD_LE_NEG_1_5_PCT"
        selected = sorted(crash_days, key=lambda x: x[0])
    else:
        selection_mode = "FALLBACK_WORST_5_DAYS"
        selected = sorted(sorted(bench_rets, key=lambda x: x[1])[:fallback_n], key=lambda x: x[0])

    ranking: list[dict[str, Any]] = []

    for code, meta in sorted(universe.items()):
        bars = load_hfq_bars(price_conn, code, as_of_date)
        ret_by_date: dict[str, float] = {}
        for i in range(1, len(bars)):
            c0 = bars[i - 1]["hfq_close"]
            c1 = bars[i]["hfq_close"]
            if c0 > 0:
                ret_by_date[bars[i]["trade_date"]] = c1 / c0 - 1.0

        excesses: list[float] = []
        stock_rets: list[float] = []
        for dt, b_ret in selected:
            if dt in ret_by_date:
                s_ret = ret_by_date[dt]
                stock_rets.append(s_ret)
                excesses.append(s_ret - b_ret)

        closes = [b["hfq_close"] for b in bars]
        ma20 = (sum(closes[-ma_win:]) / ma_win) if len(closes) >= ma_win else None
        above_ma20 = (closes[-1] > ma20) if (closes and ma20 is not None) else None

        avg_exc = (sum(excesses) / len(excesses)) if excesses else None
        avg_ret = (sum(stock_rets) / len(stock_rets)) if stock_rets else None
        win_rate = (sum(1 for e in excesses if e > 0) / len(excesses)) if excesses else None

        ranking.append(
            {
                "code": code,
                "name": meta["name"],
                "industry": meta["industry"],
                "matched_crash_days": len(excesses),
                "avg_stock_ret_on_crash": q4(avg_ret),
                "avg_excess_ret_on_crash": q4(avg_exc),
                "resilience_win_rate": q4(win_rate),
                "above_ma20_after": above_ma20,
            }
        )

    ranking.sort(
        key=lambda x: (
            float(x["avg_excess_ret_on_crash"])
            if x["avg_excess_ret_on_crash"] is not None
            else -999.0,
            float(x["resilience_win_rate"]) if x["resilience_win_rate"] is not None else -1.0,
            1 if x["above_ma20_after"] else 0,
        ),
        reverse=True,
    )
    for idx, item in enumerate(ranking, start=1):
        item["rank"] = idx

    return {
        "schema": "idea001.crash-day-resilience@0.1",
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "param_status": PARAM_STATUS,
        "benchmark_code": bench_code,
        "lookback_trading_days": lookback,
        "selection_mode": selection_mode,
        "crash_day_count": len(selected),
        "crash_days": [{"trade_date": dt, "hs300_ret_1d": q4(r)} for dt, r in selected],
        "ranking": ranking,
    }


# --------------------------------------------------------------------------- #
# 4. Buy-Before-6 Checklist (Ch 4.8) & Five-Dimension Resonance Card (Ch 5.14)
# --------------------------------------------------------------------------- #
def compute_technical_snapshot(
    bars: Sequence[Mapping[str, Any]],
    rules: Mapping[str, Any],
) -> dict[str, Any]:
    """Compute causal MA5/10/20, MA20 slope, 5/20 volume ratio, and 5d return."""
    bc = rules["buy_checklist_and_resonance"]
    slope_lb = int(bc.get("ma20_slope_lookback_days", 5))
    n = len(bars)
    if n == 0:
        return {
            "authority": False,
            "investment_value": "UNKNOWN",
            "param_status": PARAM_STATUS,
            "close": None,
            "ma5": None,
            "ma10": None,
            "ma20": None,
            "ma20_slope": None,
            "ma_bull_alignment": None,
            "ma_bear_alignment": None,
            "vol_ratio_5_20": None,
            "ret_5d": None,
        }
    closes = [b["hfq_close"] for b in bars]
    vols = [b["volume"] for b in bars]
    c = closes[-1]
    ma5 = sum(closes[-5:]) / 5.0 if n >= 5 else None
    ma10 = sum(closes[-10:]) / 10.0 if n >= 10 else None
    ma20 = sum(closes[-20:]) / 20.0 if n >= 20 else None
    ma20_prev = sum(closes[-20 - slope_lb : -slope_lb]) / 20.0 if n >= 20 + slope_lb else None
    ma20_slope = (
        (ma20 / ma20_prev - 1.0) if (ma20 is not None and ma20_prev and ma20_prev > 0) else None
    )
    if ma5 is None or ma10 is None or ma20 is None:
        ma_bull = None
        ma_bear = None
    else:
        ma_bull = c > ma5 > ma10 > ma20
        ma_bear = c < ma5 < ma10 < ma20

    v5 = sum(vols[-5:]) / 5.0 if n >= 5 else None
    v20 = sum(vols[-20:]) / 20.0 if n >= 20 else None
    vr_5_20 = (v5 / v20) if (v5 is not None and v20 and v20 > 0) else None
    ret_5d = (c / closes[-6] - 1.0) if (n >= 6 and closes[-6] > 0) else None

    return {
        "authority": False,
        "investment_value": "UNKNOWN",
        "param_status": PARAM_STATUS,
        "close": q4(c),
        "ma5": q4(ma5),
        "ma10": q4(ma10),
        "ma20": q4(ma20),
        "ma20_slope": q4(ma20_slope),
        "close_above_ma20": None if ma20 is None else bool(c > ma20),
        "ma_bull_alignment": ma_bull,
        "ma_bear_alignment": ma_bear,
        "vol_ratio_5_20": q4(vr_5_20),
        "ret_5d": q4(ret_5d),
    }


def evaluate_buy_checklist_and_resonance(
    *,
    is_bank: bool,
    sector_eval: Mapping[str, Any],
    v3_classification: Mapping[str, Any],
    bank_risk: Mapping[str, Any] | None,
    val_guards: Mapping[str, Any],
    tech_snap: Mapping[str, Any],
    ch5_summary: Mapping[str, Any],
    rules: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build Ch 4.8 Buy-Before-6 Checklist and Ch 5.14 Five-Dimension Resonance Card."""
    bc = rules["buy_checklist_and_resonance"]
    vg = rules["valuation_and_earnings_guards"]
    fund_status = v3_classification.get("fundamental_status")

    # ---- Item 1: Industry prosperity ---- #
    i1_status = sector_eval["status"]  # PASS / FAIL / UNKNOWN
    i1_detail = sector_eval["reason"]

    # ---- Item 2: Earnings trend up & no risk red flags ---- #
    hard_reject = (
        fund_status == "FUND_RISK"
        or val_guards["st_redline_reject"]
        or val_guards["small_cap_loss_red_flag"]
        or (is_bank and (bank_risk or {}).get("status") == BANK_RISK_FLAG)
    )
    if hard_reject:
        i2_status = "FAIL"
        i2_detail = f"HARD_RISK_OR_REDLINE(fund={fund_status}, flags={val_guards['ch4_flags']})"
    elif val_guards["earnings_trend_up"]:
        i2_status = "PASS"
        i2_detail = f"EARNINGS_TREND_UP(latest_yoy={val_guards['latest_adj_np_yoy']})"
    else:
        i2_status = "FAIL"
        i2_detail = f"EARNINGS_TREND_NOT_UP(latest_yoy={val_guards['latest_adj_np_yoy']})"

    # ---- Item 3: Valuation reasonable ---- #
    pe = d(val_guards.get("pe_ttm"))
    pb = d(val_guards.get("pb_via_bps"))
    peg = d(val_guards.get("peg"))
    pe_vs_peer = d(val_guards.get("pe_vs_peer_median"))
    if is_bank:
        br_st = (bank_risk or {}).get("status")
        if br_st == BANK_RISK_FLAG:
            i3_status = "FAIL"
            i3_detail = "BANK_RISK_FLAG"
        elif pb is None:
            i3_status = "UNKNOWN"
            i3_detail = "BANK_PB_MISSING"
        elif pb <= Decimal(str(vg["bank_pb_reasonable_max"])):
            i3_status = "PASS"
            i3_detail = (
                f"BANK_PB_OK(pb={val_guards['pb_via_bps']}"
                f"<={vg['bank_pb_reasonable_max']}, risk={br_st})"
            )
        else:
            i3_status = "FAIL"
            i3_detail = f"BANK_PB_HIGH(pb={val_guards['pb_via_bps']})"
    else:
        if val_guards["low_pe_declining_trap"]:
            i3_status = "FAIL"
            i3_detail = f"LOW_PE_DECLINING_EARNINGS_TRAP(pe={val_guards['pe_ttm']})"
        elif peg is not None and peg <= Decimal(str(vg["peg_fair_max"])):
            i3_status = "PASS"
            i3_detail = f"PEG_OK(peg={val_guards['peg']}, status={val_guards['peg_status']})"
        elif (
            pe is not None
            and pe > 0
            and pe_vs_peer is not None
            and pe_vs_peer <= Decimal(str(vg["pe_vs_peer_reasonable_max"]))
        ):
            i3_status = "PASS"
            i3_detail = (
                f"PEER_PE_OK(pe={val_guards['pe_ttm']}, vs_peer={val_guards['pe_vs_peer_median']}x)"
            )
        elif pe is None and val_guards["peg_status"] == "MISSING_GROWTH":
            i3_status = "UNKNOWN"
            i3_detail = "VALUATION_DATA_MISSING"
        else:
            i3_status = "FAIL"
            i3_detail = (
                f"VALUATION_STRETCHED_OR_LOSS(pe={val_guards['pe_ttm']}, "
                f"peg={val_guards['peg']}, peg_status={val_guards['peg_status']})"
            )

    # ---- Item 4: Trendline up ---- #
    above_ma20 = tech_snap.get("close_above_ma20")
    ma20_slope = d(tech_snap.get("ma20_slope"))
    active_break = bool(ch5_summary.get("has_active_uptrend_break_10d"))
    if above_ma20 is None or ma20_slope is None:
        i4_status = "UNKNOWN"
        i4_detail = "INSUFFICIENT_PRICE_HISTORY"
    elif above_ma20 and ma20_slope > 0 and not active_break:
        i4_status = "PASS"
        i4_detail = f"ABOVE_RISING_MA20(slope={tech_snap['ma20_slope']}, no_break_10d)"
    else:
        i4_status = "FAIL"
        i4_detail = (
            f"TREND_NOT_UP(above_ma20={above_ma20}, "
            f"slope={tech_snap['ma20_slope']}, break_10d={active_break})"
        )

    # ---- Item 5: MA bull alignment ---- #
    ma_bull = tech_snap.get("ma_bull_alignment")
    if ma_bull is None:
        i5_status = "UNKNOWN"
        i5_detail = "INSUFFICIENT_MA_HISTORY"
    elif ma_bull:
        i5_status = "PASS"
        i5_detail = (
            f"CLOSE>MA5>MA10>MA20({tech_snap['close']}>{tech_snap['ma5']}>"
            f"{tech_snap['ma10']}>{tech_snap['ma20']})"
        )
    else:
        i5_status = "FAIL"
        i5_detail = "NOT_BULL_ALIGNED"

    # ---- Item 6: Volume cooperation ---- #
    vr = d(tech_snap.get("vol_ratio_5_20"))
    has_neg_top = bool(ch5_summary.get("has_negative_vol_top_15d"))
    latest_bull = ch5_summary.get("latest_bull_signal")
    latest_bull_id = (
        str(latest_bull.get("pattern_id")) if isinstance(latest_bull, Mapping) else None
    )
    has_bull_confirm = bool(
        latest_bull_id
        and isinstance(latest_bull, Mapping)
        and latest_bull.get("signal_type") in ("BUY_SETUP", "CONFIRM")
    )
    vr_ok = bool(
        vr is not None
        and Decimal(str(bc["vol_ratio_healthy_min"]))
        <= vr
        <= Decimal(str(bc["vol_ratio_healthy_max"]))
    )
    if vr is None and not latest_bull:
        i6_status = "UNKNOWN"
        i6_detail = "VOLUME_DATA_MISSING"
    elif has_neg_top:
        i6_status = "FAIL"
        i6_detail = "NEGATIVE_CH5_TOP_OR_STAGNATION_15D"
    elif vr_ok or has_bull_confirm:
        i6_status = "PASS"
        tag = f"ch5={latest_bull_id}" if has_bull_confirm else "no_ch5_bull"
        i6_detail = f"VOL_HEALTHY(vr_5_20={tech_snap['vol_ratio_5_20']}, {tag})"
    else:
        i6_status = "FAIL"
        i6_detail = f"VOL_NOT_COOPERATING(vr_5_20={tech_snap['vol_ratio_5_20']})"

    items = [
        {
            "id": "1_industry_prosperity",
            "label": "① 行业景气度向上",
            "status": i1_status,
            "detail": i1_detail,
        },
        {
            "id": "2_earnings_trend",
            "label": "② 业绩趋势向上",
            "status": i2_status,
            "detail": i2_detail,
        },
        {"id": "3_valuation", "label": "③ 估值不离谱", "status": i3_status, "detail": i3_detail},
        {"id": "4_trendline", "label": "④ 趋势线向上", "status": i4_status, "detail": i4_detail},
        {
            "id": "5_ma_alignment",
            "label": "⑤ 均线多头排列",
            "status": i5_status,
            "detail": i5_detail,
        },
        {
            "id": "6_volume_cooperation",
            "label": "⑥ 量能配合",
            "status": i6_status,
            "detail": i6_detail,
        },
    ]

    pass_cnt = sum(1 for x in items if x["status"] == "PASS")
    fail_cnt = sum(1 for x in items if x["status"] == "FAIL")
    unk_cnt = sum(1 for x in items if x["status"] == "UNKNOWN")

    if pass_cnt >= int(bc["checklist_ready_min_pass"]):
        tier = "READY_6_OF_6"
    elif pass_cnt >= int(bc["checklist_trial_min_pass"]):
        tier = "LIGHT_TRIAL_5_OF_6"
    else:
        tier = "NO_TOUCH"

    checklist = {
        "authority": False,
        "investment_value": "UNKNOWN",
        "param_status": PARAM_STATUS,
        "tier": tier,
        "pass_count": pass_cnt,
        "fail_count": fail_cnt,
        "unknown_count": unk_cnt,
        "has_unknown_item": unk_cnt > 0,
        "unknown_flag": "HAS_UNKNOWN_ITEM" if unk_cnt > 0 else None,
        "items": items,
    }

    # ---- Five-Dimension Resonance Card (Ch 5.14) ---- #
    # Dim 1: Trendline
    if above_ma20 is None or ma20_slope is None:
        d1 = "UNKNOWN"
    elif above_ma20 and ma20_slope > 0 and not active_break:
        d1 = "UP"
    elif (not above_ma20) and (ma20_slope <= 0 or active_break):
        d1 = "DOWN"
    else:
        d1 = "NEUTRAL"

    # Dim 2: MA alignment
    ma_bear = tech_snap.get("ma_bear_alignment")
    if ma_bull is None:
        d2 = "UNKNOWN"
    elif ma_bull:
        d2 = "UP"
    elif ma_bear:
        d2 = "DOWN"
    else:
        d2 = "NEUTRAL"

    # Dim 3: Pattern + Volume
    ret_5d = d(tech_snap.get("ret_5d"))
    if has_neg_top or (
        ch5_summary.get("latest_bear_signal")
        and ch5_summary["latest_bear_signal"]["signal_type"] == "EXIT"
    ):
        d3 = "DOWN"
    elif has_bull_confirm or (vr_ok and ret_5d is not None and ret_5d > 0):
        d3 = "UP"
    elif vr is None:
        d3 = "UNKNOWN"
    else:
        d3 = "NEUTRAL"

    # Dim 4: Fund-flow / turnover proxy (honestly marked PROXY_VOL_ONLY_NO_L2_TICK)
    if vr is None or ret_5d is None:
        d4 = "UNKNOWN"
    elif ret_5d > 0 and vr >= Decimal("1.0"):
        d4 = "UP"
    elif ret_5d < Decimal("-0.02") and vr >= Decimal("1.2"):
        d4 = "DOWN"
    else:
        d4 = "NEUTRAL"

    # Dim 5: Fundamentals + Earnings
    if hard_reject or val_guards["low_pe_declining_trap"]:
        d5 = "DOWN"
    elif fund_status == "FUND_STRONG" or val_guards["earnings_trend_up"]:
        d5 = "UP"
    else:
        d5 = "NEUTRAL"

    dims = [
        {
            "dim": 1,
            "name": "① 大方向(趋势线)",
            "direction": d1,
            "proxy_tag": "HFQ_MA20_AND_CH5_TRENDLINE",
        },
        {"dim": 2, "name": "② 节奏(均线排列)", "direction": d2, "proxy_tag": "HFQ_MA5_10_20"},
        {
            "dim": 3,
            "name": "③ 进出场(形态+量能)",
            "direction": d3,
            "proxy_tag": "IDEA012_CH5_AND_VR",
        },
        {
            "dim": 4,
            "name": "④ 供需与筹码证据(量能代理)",
            "direction": d4,
            "proxy_tag": bc["resonance_dim4_proxy_tag"],
            "honest_note": (
                "仅量能代理（无 L2 逐笔）：无免费 L2 盘口与筹码分布源，仅以量比×5日涨跌作弱代理"
            ),
        },
        {"dim": 5, "name": "⑤ 基本面+业绩", "direction": d5, "proxy_tag": "SQLITE_3STMT_PIT"},
    ]

    up_cnt = sum(1 for x in dims if x["direction"] == "UP")
    down_cnt = sum(1 for x in dims if x["direction"] == "DOWN")
    if down_cnt >= int(bc["resonance_exit_down_min"]):
        verdict = "EXIT_WARN_GE3_DOWN"
    elif up_cnt >= int(bc["resonance_focus_up_min"]):
        verdict = "FOCUS_GE4_UP"
    elif up_cnt >= int(bc["resonance_trial_up_min"]):
        verdict = "TRIAL_GE3_UP"
    else:
        verdict = "WAIT_NO_RESONANCE"

    resonance = {
        "authority": False,
        "investment_value": "UNKNOWN",
        "param_status": PARAM_STATUS,
        "verdict": verdict,
        "up_count": up_cnt,
        "down_count": down_cnt,
        "dim4_proxy_tag": bc["resonance_dim4_proxy_tag"],
        "dimensions": dims,
    }
    return checklist, resonance
