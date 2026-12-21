"""IDEA-007 Milestone 3: slow-clock macro / valuation / supply / policy engine.

Pure, deterministic, strictly prefix-invariant computation.  All thresholds
come from ``configs/v2_macro_cycle.json``; the policy ledger is external in
``configs/macro_policy_ledger.json``.  Every output is PROPOSED with
authority=False and investment_value=UNKNOWN.

PIT rules implemented here:
  * rolling/expanding percentiles use only values dated <= t and require
    ``min_history_days`` observations, else INSUFFICIENT_HISTORY;
  * 12-month implied dividend yield uses TR(t)/P(t) vs TR(t_prev)/P(t_prev)
    with t_prev <= t - 365 days and 220..270 trading days;
  * margin at trading day T only sees DIM_DATE < T;
  * M1/M2 report month YYYY-MM becomes visible on next-month 16th;
  * PMI report month becomes visible on next-month 1st;
  * IPO stats only count LISTING_DATE < T inside the trailing 90 days;
  * policy events are read only when announced_at < as_of_date.
"""

from __future__ import annotations

import bisect
import json
import math
from collections.abc import Callable, Mapping, Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from trading_system.market_radar.market_dashboard import (
    BarRow,
    Series,
    breakdown_states,
    defense_ladder,
    trend_state,
)

LABELS = {
    "status": "PROPOSED",
    "authority": False,
    "investment_value": "UNKNOWN",
    "param_status": "V2_MACRO_CANDIDATE_UNCALIBRATED",
}
DY_METHOD = "CSI_TRI_PRICE_RATIO_12M_PROXY"
_CONFIG_DIR = Path(__file__).resolve().parent / "configs"


def _load_bundled_config(filename: str) -> dict[str, Any]:
    path = _CONFIG_DIR / filename
    raw: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{filename} must contain a JSON object")
    return {str(key): value for key, value in raw.items()}


def load_macro_cycle_config() -> dict[str, Any]:
    """Load the bundled IDEA-007 macro-cycle configuration."""
    return _load_bundled_config("v2_macro_cycle.json")


def load_macro_policy_ledger() -> dict[str, Any]:
    """Load the bundled, unsigned macro-policy milestone ledger."""
    return _load_bundled_config("macro_policy_ledger.json")


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except TypeError, ValueError:
        return None
    return number if math.isfinite(number) else None


def _next_month_day(report_month: str, day: int) -> date:
    year, month = (int(part) for part in report_month.split("-")[:2])
    if month == 12:
        return date(year + 1, 1, day)
    return date(year, month + 1, day)


def _align_asof(
    rows: Sequence[Mapping[str, Any]],
    date_key: str,
    timeline: Sequence[str],
    *,
    strict: bool = False,
    effective_key: str | None = None,
) -> list[Mapping[str, Any] | None]:
    """For each timeline date, latest row with row[key] <= t (or < t)."""
    key = effective_key or date_key
    # Stable sort by key; keep the last row when duplicate keys exist.
    ordered: list[Mapping[str, Any]] = []
    last_key: str | None = None
    for row in sorted(rows, key=lambda r: str(r.get(key, ""))):
        current = str(row.get(key, ""))
        if ordered and current == last_key:
            ordered[-1] = row
        else:
            ordered.append(row)
            last_key = current
    out: list[Mapping[str, Any] | None] = []
    idx = -1
    for t in timeline:
        while idx + 1 < len(ordered):
            value = str(ordered[idx + 1].get(key, ""))
            if (value < t) if strict else (value <= t):
                idx += 1
            else:
                break
        out.append(ordered[idx] if idx >= 0 else None)
    return out


def _align_exact(
    rows: Sequence[Mapping[str, Any]], date_key: str, timeline: Sequence[str]
) -> list[Mapping[str, Any] | None]:
    mapping = {str(row.get(date_key)): row for row in rows}
    return [mapping.get(t) for t in timeline]


# ---------------------------------------------------------------------------
# Dividend yield proxy and percentiles
# ---------------------------------------------------------------------------
def compute_dividend_yield(
    price_rows: Sequence[Mapping[str, Any]],
    tr_rows: Sequence[Mapping[str, Any]],
    timeline: Sequence[str],
    config: Mapping[str, Any],
) -> list[float | None]:
    pit = config["pit"]
    lookback = int(pit["dy_lookback_days"])
    min_days = int(pit["dy_min_trading_days"])
    max_days = int(pit["dy_max_trading_days"])
    price_by_date = {str(r["trade_date"]): _num(r.get("close")) for r in price_rows}
    tr_by_date = {str(r["trade_date"]): _num(r.get("close")) for r in tr_rows}
    price_dates = sorted(price_by_date)
    idx_by_date = {d: i for i, d in enumerate(price_dates)}
    out: list[float | None] = []
    for t in timeline:
        i = idx_by_date.get(t)
        if i is None:
            out.append(None)
            continue
        cutoff = (date.fromisoformat(t) - timedelta(days=lookback)).isoformat()
        j = bisect.bisect_right(price_dates, cutoff) - 1
        if j < 0:
            out.append(None)
            continue
        interval = i - j
        if interval < min_days or interval > max_days:
            out.append(None)
            continue
        p_t, tr_t = price_by_date.get(t), tr_by_date.get(t)
        p_prev = price_by_date.get(price_dates[j])
        tr_prev = tr_by_date.get(price_dates[j])
        if any(v is None or v <= 0 for v in (p_t, tr_t, p_prev, tr_prev)):
            out.append(None)
            continue
        assert p_t and tr_t and p_prev and tr_prev
        ratio_t = tr_t / p_t
        ratio_prev = tr_prev / p_prev
        out.append((ratio_t / ratio_prev - 1.0) * 100.0)
    return out


def rolling_percentiles(
    values: Sequence[float | None], *, window: int = 1260, min_history: int = 504
) -> list[dict[str, Any]]:
    """Strict prefix percentiles: rolling window and expanding history <= i."""
    sorted_win: list[float] = []
    sorted_all: list[float] = []
    out: list[dict[str, Any]] = []
    for i, value in enumerate(values):
        if i >= window:
            old = values[i - window]
            if old is not None:
                pos = bisect.bisect_left(sorted_win, old)
                sorted_win.pop(pos)
        if value is not None:
            bisect.insort(sorted_win, value)
            bisect.insort(sorted_all, value)
        n_win = len(sorted_win)
        n_all = len(sorted_all)
        if value is None:
            out.append(
                {
                    "value": None,
                    "pctl_5y": None,
                    "pctl_all": None,
                    "status": "MISSING",
                    "count_5y": n_win,
                    "count_all": n_all,
                }
            )
            continue
        p5 = bisect.bisect_right(sorted_win, value) / n_win if n_win >= min_history else None
        pa = bisect.bisect_right(sorted_all, value) / n_all if n_all >= min_history else None
        if p5 is None and pa is None:
            status = "INSUFFICIENT_HISTORY"
        elif p5 is None:
            status = "INSUFFICIENT_HISTORY_5Y"
        elif pa is None:
            status = "INSUFFICIENT_HISTORY_ALL"
        else:
            status = "OK"
        out.append(
            {
                "value": value,
                "pctl_5y": p5,
                "pctl_all": pa,
                "status": status,
                "count_5y": n_win,
                "count_all": n_all,
            }
        )
    return out


# ---------------------------------------------------------------------------
# IPO rhythm PIT
# ---------------------------------------------------------------------------
def align_ipo(
    ipo_rows: Sequence[Mapping[str, Any]],
    timeline: Sequence[str],
    *,
    window_days: int = 90,
    min_sample: int = 5,
) -> list[dict[str, Any]]:
    rows = sorted(
        (r for r in ipo_rows if r.get("listing_date")),
        key=lambda r: str(r["listing_date"]),
    )
    dates = [str(r["listing_date"]) for r in rows]
    n = len(rows)
    prefix_raise = [0.0] * (n + 1)
    prefix_ld = [0] * (n + 1)
    prefix_break = [0] * (n + 1)
    for k, row in enumerate(rows):
        raise_cny = _num(row.get("raise_cny"))
        prefix_raise[k + 1] = prefix_raise[k] + (raise_cny if raise_cny is not None else 0.0)
        ld = _num(row.get("ld_close_change"))
        prefix_ld[k + 1] = prefix_ld[k] + (1 if ld is not None else 0)
        prefix_break[k + 1] = prefix_break[k] + (1 if (ld is not None and ld < 0) else 0)
    out: list[dict[str, Any]] = []
    for t in timeline:
        start = (date.fromisoformat(t) - timedelta(days=window_days)).isoformat()
        lo = bisect.bisect_left(dates, start)
        hi = bisect.bisect_left(dates, t)  # LISTING_DATE < T
        count = max(0, hi - lo)
        raise_sum = prefix_raise[hi] - prefix_raise[lo]
        sample = prefix_ld[hi] - prefix_ld[lo]
        breaks = prefix_break[hi] - prefix_break[lo]
        if sample >= min_sample:
            rate: float | None = breaks / sample
            status = "OK"
        else:
            rate = None
            status = "SAMPLE_TOO_SMALL"
        out.append(
            {
                "ipo_count_90d": count,
                "ipo_raise_90d_yi": raise_sum / 1e8,
                "ipo_break_rate_90d": rate,
                "ipo_break_status": status,
                "ipo_break_sample": sample,
                "ipo_break_count": breaks,
            }
        )
    return out


# ---------------------------------------------------------------------------
# Policy ledger
# ---------------------------------------------------------------------------
def evaluate_policy_ledger(
    events: Sequence[Mapping[str, Any]], timeline: Sequence[str]
) -> list[dict[str, Any]]:
    ordered = sorted(
        events, key=lambda e: (str(e.get("announced_at", "")), str(e.get("event_id", "")))
    )
    out: list[dict[str, Any]] = []
    idx = -1
    for t in timeline:
        while idx + 1 < len(ordered) and str(ordered[idx + 1].get("announced_at", "")) < t:
            idx += 1
        if idx < 0:
            out.append(
                {
                    "policy_freshness": "NO_EVENTS",
                    "latest_policy_event_id": None,
                    "latest_policy_direction": None,
                    "latest_policy_label": None,
                    "latest_policy_announced_at": None,
                    "latest_policy_last_reviewed_at": None,
                    "latest_policy_human_signed_off": None,
                    "latest_policy_is_template": None,
                    "days_since_review": None,
                }
            )
            continue
        event = ordered[idx]
        ttl = int(event.get("review_ttl_days", 90))
        reviewed = event.get("last_reviewed_at")
        days = (
            (date.fromisoformat(t) - date.fromisoformat(str(reviewed))).days if reviewed else None
        )
        freshness = "FRESH" if days is not None and days <= ttl else "STALE_NEEDS_REVIEW"
        out.append(
            {
                "policy_freshness": freshness,
                "latest_policy_event_id": event.get("event_id"),
                "latest_policy_direction": event.get("policy_direction"),
                "latest_policy_label": event.get("label"),
                "latest_policy_announced_at": event.get("announced_at"),
                "latest_policy_last_reviewed_at": reviewed,
                "latest_policy_human_signed_off": event.get("human_signed_off"),
                "latest_policy_is_template": event.get("is_template"),
                "days_since_review": days,
            }
        )
    return out


def big4_deposit_rate(
    ledger: Mapping[str, Any], timeline: Sequence[str], config: Mapping[str, Any]
) -> list[dict[str, Any]]:
    start = str(config["m3"].get("big4_ledger_start", "2015-10-24"))
    entries = sorted(
        ledger.get("big4_deposit_rate_history", []),
        key=lambda e: str(e.get("effective_date", "")),
    )
    out: list[dict[str, Any]] = []
    for t in timeline:
        if t < start:
            out.append(
                {
                    "source": "PBOC_BENCHMARK_PRE_2015_10_24",
                    "rate_1y": None,
                    "as_of": None,
                    "review_status": None,
                }
            )
            continue
        latest_any = None
        latest_value = None
        for entry in entries:
            eff = str(entry.get("effective_date", ""))
            if eff <= t:
                latest_any = entry
                if _num(entry.get("rate_1y")) is not None:
                    latest_value = entry
            else:
                break
        if latest_value is None:
            out.append(
                {
                    "source": "BIG4_PUBLIC_MILESTONE_LEDGER",
                    "rate_1y": None,
                    "as_of": None,
                    "review_status": "NO_VALUE",
                }
            )
        else:
            pending = bool(
                latest_any is not None and latest_any.get("review_status") == "PENDING_HUMAN_REVIEW"
            )
            out.append(
                {
                    "source": "BIG4_PUBLIC_MILESTONE_LEDGER",
                    "rate_1y": _num(latest_value.get("rate_1y")),
                    "as_of": latest_value.get("effective_date"),
                    "review_status": "PENDING_HUMAN_REVIEW" if pending else "LAST_KNOWN_MILESTONE",
                }
            )
    return out


# ---------------------------------------------------------------------------
# Slow-clock context
# ---------------------------------------------------------------------------
TR_CODE = {"000300": "H00300", "000016": "H00016", "000922": "H00922"}
DANJUAN_CODE = {"000300": "SH000300", "000016": "SH000016", "000922": "SH000922"}
DANJUAN_MAX_FILL_DAYS = 10
VALUE_SOURCE_DANJUAN = "DANJUAN_WEEKLY_PE_PB"
DY_PENDING_REASON = "MISSING_PENDING_CSINDEX_TRI"


def _pctl(seq: Sequence[dict[str, Any]], i: int) -> dict[str, Any]:
    return seq[i] if i < len(seq) else {"pctl_5y": None, "pctl_all": None, "status": "MISSING"}


def align_danjuan_weekly(
    rows: Sequence[Mapping[str, Any]],
    timeline: Sequence[str],
    value_key: str,
    *,
    max_fill_days: int = DANJUAN_MAX_FILL_DAYS,
) -> list[tuple[float | None, str | None, str | None]]:
    """Forward-fill weekly value to trading day t only if date <= t and gap <= 10d.

    Returns (value, source_date, status) per timeline date.  Dates before the
    first weekly point or after a >10-day holiday gap are None / MISSING.
    """
    ordered = sorted(
        (r for r in rows if r.get("date") and _num(r.get(value_key)) is not None),
        key=lambda r: str(r["date"]),
    )
    dates = [str(r["date"]) for r in ordered]
    values = [_num(r.get(value_key)) for r in ordered]
    out: list[tuple[float | None, str | None, str | None]] = []
    for t in timeline:
        idx = bisect.bisect_right(dates, t) - 1
        if idx < 0:
            out.append((None, None, "BEFORE_DANJUAN_START"))
            continue
        gap = (date.fromisoformat(t) - date.fromisoformat(dates[idx])).days
        if gap > max_fill_days:
            out.append((None, None, "BEYOND_WEEKLY_FILL_WINDOW"))
            continue
        out.append((values[idx], dates[idx], "OK"))
    return out


def load_local_price_axis(
    shared_db_path: str | Path,
    tencent_cache_path: str | Path,
) -> list[tuple[str, float]]:
    """Read-only local 000300.SH price axis: shared_data + Tencent cache."""
    import sqlite3

    prices: dict[str, float] = {}
    conn = sqlite3.connect(f"file:{shared_db_path}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT trade_date, close FROM index_daily_bars "
            "WHERE code='000300.SH' ORDER BY trade_date"
        ).fetchall()
    finally:
        conn.close()
    for day, close in rows:
        if close is not None and close > 0:
            prices[str(day)] = float(close)
    tpath = Path(tencent_cache_path)
    if tpath.exists():
        cache = json.loads(tpath.read_text(encoding="utf-8"))
        item = (cache.get("items") or {}).get("sh000300") or {}
        for row in item.get("rows") or []:
            d = str(row.get("trade_date"))
            c = _num(row.get("close"))
            if d and c is not None and c > 0:
                prices[d] = c
    return sorted(prices.items())


def build_context(
    cache: Mapping[str, Any],
    config: Mapping[str, Any],
    ledger: Mapping[str, Any],
    end_date: str,
    *,
    price_axis: Sequence[tuple[str, float]] | None = None,
) -> dict[str, Any]:
    """Build the prefix-limited slow-clock context up to ``end_date``."""
    sources = cache["sources"]
    pit = config["pit"]
    window = int(pit["rolling_days"])
    min_history = int(pit["min_history_days"])
    primary_code = str(config["m1"]["primary_index"])
    danjuan = sources.get("danjuan") or {}
    csindex = sources.get("csindex") or {}

    # Price axis: explicit local axis (shared_data + Tencent) or csindex fallback.
    axis_map: dict[str, float] = {}
    if price_axis is not None:
        for day, axis_close in price_axis:
            if str(day) <= end_date and axis_close is not None and axis_close > 0:
                axis_map[str(day)] = float(axis_close)
    else:
        for row in csindex.get(primary_code, []):
            d = str(row.get("trade_date"))
            c = _num(row.get("close"))
            if d <= end_date and c is not None and c > 0:
                axis_map[d] = c
    if not axis_map:
        return {"error": "no primary price axis <= end_date", "timeline": []}

    treasury_rows = [r for r in sources.get("treasury", []) if str(r.get("date", "")) <= end_date]
    treasury_dates = sorted({str(r["date"]) for r in treasury_rows})
    timeline_set = set(axis_map)
    last_axis = max(axis_map)
    # Extend the timeline with treasury dates after the last price date
    # (e.g. 2026-12-15..17) so the latest macro card is current; price is None.
    for d in treasury_dates:
        if d > last_axis:
            timeline_set.add(d)
    timeline = sorted(timeline_set)
    if not timeline:
        return {"error": "no primary timeline <= end_date", "timeline": []}

    treasury_aligned = _align_asof(treasury_rows, "date", timeline, strict=False)
    margin_rows = [r for r in sources.get("margin", []) if str(r.get("date", "")) <= end_date]
    margin_aligned = _align_asof(margin_rows, "date", timeline, strict=True)

    # M1/M2: effective next-month 16th; precompute consecutive down streak.
    money_rows = sorted(
        [dict(r) for r in sources.get("money_supply", [])],
        key=lambda r: str(r.get("report_month", "")),
    )
    prev_sc: float | None = None
    prev_streak = 0
    for row in money_rows:
        sc = _num(row.get("m1_m2_scissors"))
        if sc is None or prev_sc is None:
            streak = 0
        elif sc < prev_sc:
            streak = prev_streak + 1
        else:
            streak = 0
        row["_down_streak"] = streak
        prev_sc = sc
        prev_streak = streak
    money_items = []
    for row in money_rows:
        month = str(row.get("report_month", ""))
        if len(month) < 7:
            continue
        row["_effective_date"] = _next_month_day(month, int(pit["m1m2_effective_day"])).isoformat()
        money_items.append(row)
    money_aligned = _align_asof(
        money_items, "report_month", timeline, strict=False, effective_key="_effective_date"
    )

    pmi_items = []
    for row in [dict(r) for r in sources.get("pmi", [])]:
        month = str(row.get("report_month", ""))
        if len(month) < 7:
            continue
        row["_effective_date"] = _next_month_day(month, int(pit["pmi_effective_day"])).isoformat()
        pmi_items.append(row)
    pmi_aligned = _align_asof(
        pmi_items, "report_month", timeline, strict=False, effective_key="_effective_date"
    )
    lpr_aligned = _align_asof(sources.get("lpr", []), "trade_date", timeline, strict=False)
    deposit_aligned = _align_asof(
        sources.get("deposit_rate", []), "report_date", timeline, strict=False
    )
    big4 = big4_deposit_rate(ledger, timeline, config)
    policy = evaluate_policy_ledger(ledger.get("policy_events", []), timeline)

    active_deposit: list[dict[str, Any]] = []
    for i in range(len(timeline)):
        b = big4[i]
        dep = deposit_aligned[i]
        if b["source"] == "PBOC_BENCHMARK_PRE_2015_10_24":
            rate = _num(dep.get("deposit_rate_ba")) if dep else None
            active_deposit.append(
                {
                    "rate_1y": rate,
                    "source": "PBOC_BENCHMARK_PRE_2015_10_24",
                    "last_known_date": dep.get("report_date") if dep else None,
                    "review_status": "HISTORICAL_BENCHMARK",
                }
            )
        else:
            active_deposit.append(
                {
                    "rate_1y": b["rate_1y"],
                    "source": b["source"],
                    "last_known_date": b["as_of"],
                    "review_status": b["review_status"],
                }
            )

    cn_10y = [_num(row.get("cn_10y")) if row else None for row in treasury_aligned]
    cn_10y_pctl = rolling_percentiles(cn_10y, window=window, min_history=min_history)
    margin_pct = [_num(row.get("rzyezb_pct")) if row else None for row in margin_aligned]
    margin_pctl = rolling_percentiles(margin_pct, window=window, min_history=min_history)
    ipo_stats = align_ipo(
        sources.get("ipo", []),
        timeline,
        window_days=int(config["m2"]["ipo_window_days"]),
        min_sample=int(config["m2"]["ipo_break_min_sample"]),
    )
    ipo_count = [item["ipo_count_90d"] for item in ipo_stats]
    ipo_raise = [item["ipo_raise_90d_yi"] for item in ipo_stats]
    ipo_count_pctl = rolling_percentiles(ipo_count, window=window, min_history=min_history)
    ipo_raise_pctl = rolling_percentiles(ipo_raise, window=window, min_history=min_history)

    # Valuation (PE/PB) from danjuan weekly history, strict PIT forward-fill.
    codes = [primary_code] + [c for c in config["m1"]["comparison_indices"] if c != primary_code]
    metrics_by_code: dict[str, dict[str, Any]] = {}
    for code in codes:
        dcode = DANJUAN_CODE.get(code)
        pe_rows = (danjuan.get("pe_history") or {}).get(dcode, []) if dcode else []
        pb_rows = (danjuan.get("pb_history") or {}).get(dcode, []) if dcode else []
        if not pe_rows and code in csindex:
            pe_rows = [
                {"date": r["trade_date"], "pe": r.get("pe_ttm")}
                for r in csindex[code]
                if r.get("pe_ttm") is not None
            ]
            value_source = "CSINDEX_PEG_TTM"
        else:
            value_source = VALUE_SOURCE_DANJUAN
        pe_align = align_danjuan_weekly(pe_rows, timeline, "pe")
        pb_align = align_danjuan_weekly(pb_rows, timeline, "pb")
        pe = [item[0] for item in pe_align]
        pb = [item[0] for item in pb_align]
        pe_source_dates = [item[1] for item in pe_align]
        pe_status = [item[2] for item in pe_align]
        ey = [100.0 / value if (value is not None and value > 0) else None for value in pe]
        erp_e: list[float | None] = []
        for i in range(len(timeline)):
            ey_val = ey[i]
            rate_val = cn_10y[i]
            erp_e.append(ey_val - rate_val if ey_val is not None and rate_val is not None else None)
        pctl = {
            "pe_ttm": rolling_percentiles(pe, window=window, min_history=min_history),
            "pb": rolling_percentiles(pb, window=window, min_history=min_history),
            "earnings_yield": rolling_percentiles(ey, window=window, min_history=min_history),
            "erp_earnings": rolling_percentiles(erp_e, window=window, min_history=min_history),
        }
        close_axis: list[float | None] = (
            [axis_map.get(t) for t in timeline] if code == primary_code else [None] * len(timeline)
        )
        metrics_by_code[code] = {
            "close": close_axis,
            "pe_ttm": pe,
            "pb": pb,
            "value_source": value_source,
            "pe_source_dates": pe_source_dates,
            "pe_fill_status": pe_status,
            "earnings_yield": ey,
            "erp_earnings": erp_e,
            "pctl": pctl,
        }

    # Latest snapshot (danjuan dj) for official dividend yield / PB / PE.
    snapshot: dict[str, dict[str, Any]] = {}
    for code in codes:
        dcode = DANJUAN_CODE.get(code)
        snap: Mapping[str, Any] = {}
        snapshot_map = danjuan.get("snapshot") or {}
        if dcode and isinstance(snapshot_map, Mapping):
            candidate = snapshot_map.get(dcode)
            if isinstance(candidate, Mapping):
                snap = candidate
        snapshot[code] = {
            "date": snap.get("date"),
            "pe": snap.get("pe"),
            "pb": snap.get("pb"),
            "roe": snap.get("roe"),
            "dividend_yield": snap.get("dividend_yield"),
            "dividend_yield_pct": snap.get("dividend_yield_pct"),
            "pe_percentile": snap.get("pe_percentile"),
            "pb_percentile": snap.get("pb_percentile"),
            "eva_type": snap.get("eva_type"),
            "bond_yield": snap.get("bond_yield"),
        }

    # Assemble per-day records with blunting flag and slow-clock zone.
    blunting_cfg = config["m1"]["erp_blunting"]
    m4 = config["m4"]
    records: list[dict[str, Any]] = []
    primary = metrics_by_code[primary_code]
    for i, t in enumerate(timeline):
        p = primary
        pe_p5 = _pctl(p["pctl"]["pe_ttm"], i)["pctl_5y"]
        pb_p5 = _pctl(p["pctl"]["pb"], i)["pctl_5y"]
        ee_p5 = _pctl(p["pctl"]["erp_earnings"], i)["pctl_5y"]
        cn_p5 = _pctl(cn_10y_pctl, i)["pctl_5y"]
        money_row = money_aligned[i]
        pmi_row = pmi_aligned[i]
        lpr_row = lpr_aligned[i]
        treasury_row = treasury_aligned[i]
        rec: dict[str, Any] = {
            "date": t,
            "close_000300": p["close"][i],
            "pe_ttm": p["pe_ttm"][i],
            "pb": p["pb"][i],
            "value_source": p["value_source"],
            "pe_source_date": p["pe_source_dates"][i],
            "pe_fill_status": p["pe_fill_status"][i],
            "earnings_yield": p["earnings_yield"][i],
            "cn_2y": _num(treasury_row.get("cn_2y")) if treasury_row is not None else None,
            "cn_5y": _num(treasury_row.get("cn_5y")) if treasury_row is not None else None,
            "cn_10y": cn_10y[i],
            "cn_30y": _num(treasury_row.get("cn_30y")) if treasury_row is not None else None,
            "us_10y": _num(treasury_row.get("us_10y")) if treasury_row is not None else None,
            "erp_earnings": p["erp_earnings"][i],
            "erp_earnings_pctl_5y": ee_p5,
            "erp_earnings_pctl_all": _pctl(p["pctl"]["erp_earnings"], i)["pctl_all"],
            "erp_earnings_pctl_status": _pctl(p["pctl"]["erp_earnings"], i)["status"],
            "dy_12m_implied": None,
            "dy_method": DY_PENDING_REASON,
            "dy_12m_implied_pctl_5y": None,
            "dy_12m_implied_pctl_all": None,
            "erp_dividend": None,
            "erp_dividend_pctl_5y": None,
            "erp_dividend_pctl_all": None,
            "erp_dividend_pctl_status": DY_PENDING_REASON,
            "pe_ttm_pctl_5y": pe_p5,
            "pe_ttm_pctl_all": _pctl(p["pctl"]["pe_ttm"], i)["pctl_all"],
            "pe_ttm_pctl_status": _pctl(p["pctl"]["pe_ttm"], i)["status"],
            "pb_pctl_5y": pb_p5,
            "pb_pctl_all": _pctl(p["pctl"]["pb"], i)["pctl_all"],
            "pb_pctl_status": _pctl(p["pctl"]["pb"], i)["status"],
            "dy_vs_deposit": None,
            "dy_vs_deposit_pctl_5y": None,
            "dy_vs_deposit_pctl_all": None,
            "active_1y_deposit_rate": active_deposit[i]["rate_1y"],
            "deposit_source": active_deposit[i]["source"],
            "deposit_last_known_date": active_deposit[i]["last_known_date"],
            "deposit_review_status": active_deposit[i]["review_status"],
            "rzyezb_pct": margin_pct[i],
            "rzyezb_pctl_5y": _pctl(margin_pctl, i)["pctl_5y"],
            "rzyezb_pctl_all": _pctl(margin_pctl, i)["pctl_all"],
            "ipo_count_90d": ipo_stats[i]["ipo_count_90d"],
            "ipo_raise_90d_yi": ipo_stats[i]["ipo_raise_90d_yi"],
            "ipo_break_rate_90d": ipo_stats[i]["ipo_break_rate_90d"],
            "ipo_break_status": ipo_stats[i]["ipo_break_status"],
            "ipo_break_sample": ipo_stats[i]["ipo_break_sample"],
            "ipo_count_90d_pctl_5y": _pctl(ipo_count_pctl, i)["pctl_5y"],
            "ipo_raise_90d_yi_pctl_5y": _pctl(ipo_raise_pctl, i)["pctl_5y"],
            "pmi_mfg": _num(pmi_row.get("pmi_mfg")) if pmi_row else None,
            "pmi_non_mfg": _num(pmi_row.get("pmi_non_mfg")) if pmi_row else None,
            "pmi_effective_month": pmi_row.get("report_month") if pmi_row else None,
            "m1_yoy": _num(money_row.get("m1_yoy")) if money_row else None,
            "m2_yoy": _num(money_row.get("m2_yoy")) if money_row else None,
            "m1_m2_scissors": _num(money_row.get("m1_m2_scissors")) if money_row else None,
            "m1_m2_down_streak": money_row.get("_down_streak") if money_row else None,
            "m1_m2_effective_month": money_row.get("report_month") if money_row else None,
            "lpr1y": _num(lpr_row.get("lpr1y")) if lpr_row else None,
            "lpr5y": _num(lpr_row.get("lpr5y")) if lpr_row else None,
            "cn_10y_pctl_5y": cn_p5,
            "cn_10y_pctl_all": _pctl(cn_10y_pctl, i)["pctl_all"],
            "pctl_window_days": window,
            "min_history_days": min_history,
            **policy[i],
        }

        # --- ERP blunting guardrail (erp_dividend is None pending CSIndex) ---
        erp_vals = [v for v in (ee_p5,) if v is not None]
        high_odds = (max(erp_vals) >= float(blunting_cfg["high_odds_pctl"])) if erp_vals else None
        low_yield = cn_p5 is not None and cn_p5 <= float(blunting_cfg["low_yield_pctl"])
        pmi_weak = rec["pmi_mfg"] is not None and rec["pmi_mfg"] < float(
            blunting_cfg["pmi_weak_threshold"]
        )
        sc = rec["m1_m2_scissors"]
        down_months = int(blunting_cfg["m1_m2_down_months"])
        scissors_weak = bool(
            sc is not None
            and sc < float(blunting_cfg["m1_m2_weak_threshold"])
            and (rec["m1_m2_down_streak"] or 0) >= down_months
        )
        if pmi_weak or scissors_weak:
            credit_weak: bool | None = True
        elif rec["pmi_mfg"] is None and rec["m1_m2_scissors"] is None:
            credit_weak = None
        else:
            credit_weak = False
        if high_odds is False or not low_yield:
            flag: bool | None = False
        elif high_odds is None or credit_weak is None:
            flag = None
        else:
            flag = bool(high_odds and low_yield and credit_weak)
        reasons: list[str] = []
        if high_odds:
            reasons.append("HIGH_ODDS_ERP_PCTL_GE_0.80")
        if low_yield:
            reasons.append("CN_10Y_PCTL_LE_0.15")
        if pmi_weak:
            reasons.append("PMI_MFG_BELOW_50")
        if scissors_weak:
            reasons.append("M1_M2_SCISSORS_DOWN_AND_BELOW_-2")
        rec["erp_blunting_flag"] = flag
        rec["erp_blunting_reasons"] = reasons
        rec["erp_blunting_label"] = "ERP_BLUNTING_CREDIT_WEAK" if flag else None

        # --- slow-clock zone -------------------------------------------
        leverage_hot_min_pct = float(m4.get("leverage_hot_min_pct", 3.0))
        leverage_pctl_elevated = bool(
            rec["rzyezb_pctl_5y"] is not None
            and rec["rzyezb_pctl_5y"] >= float(m4["leverage_hot_pctl"])
        )
        leverage_hot = bool(
            (
                leverage_pctl_elevated
                and rec["rzyezb_pct"] is not None
                and rec["rzyezb_pct"] >= leverage_hot_min_pct
            )
            or (
                rec["rzyezb_pct"] is not None and rec["rzyezb_pct"] >= float(m4["leverage_hot_pct"])
            )
        )
        has_val_pctl = pe_p5 is not None and bool(erp_vals)
        deep_value = bool(
            erp_vals
            and max(erp_vals) >= float(m4["deep_value_erp_pctl"])
            and pe_p5 is not None
            and pe_p5 <= float(m4["deep_value_pe_pctl"])
            and not leverage_hot
        )
        overheated = bool(
            (
                ee_p5 is not None
                and ee_p5 <= float(m4["overheated_erp_pctl"])
                and pe_p5 is not None
                and pe_p5 >= float(m4["overheated_pe_pctl"])
            )
            or (
                leverage_hot
                and pe_p5 is not None
                and pe_p5 >= float(m4["overheated_leverage_pe_pctl"])
            )
        )
        if not has_val_pctl:
            zone = "UNKNOWN"
        elif deep_value:
            zone = "DEEP_VALUE_ZONE"
        elif overheated:
            zone = "OVERHEATED_ALERT_ZONE"
        else:
            zone = "NEUTRAL_ZONE"
        rec["slow_clock_zone"] = zone
        rec["slow_clock_zone_details"] = {
            "deep_value_erp_pctl": max(erp_vals) if erp_vals else None,
            "pe_ttm_pctl_5y": pe_p5,
            "pb_pctl_5y": pb_p5,
            "erp_earnings_pctl_5y": ee_p5,
            "leverage_pctl_elevated": leverage_pctl_elevated,
            "leverage_hot": leverage_hot,
            "deep_value_condition": deep_value,
            "overheated_condition": overheated,
        }
        records.append(rec)

    return {
        "timeline": timeline,
        "records": records,
        "metrics_by_code": metrics_by_code,
        "primary_code": primary_code,
        "active_deposit": active_deposit,
        "ipo_stats": ipo_stats,
        "treasury_aligned": treasury_aligned,
        "snapshot": snapshot,
        "price_axis_dates": sorted(axis_map),
    }


# ---------------------------------------------------------------------------
# Fast clock + 2x2 dual-clock synthesis
# ---------------------------------------------------------------------------
def synthesize_dual_clock(
    slow_zone: str,
    blunting_flag: bool | None,
    fast_coverage: str,
    fast_tradability: str | None,
    fast_trend: str | None,
    fast_breakdown: str | None,
) -> dict[str, Any]:
    """2x2 slow/fast synthesis.  Never fabricates frozen TDX lights."""
    base = {
        "slow_zone": slow_zone,
        "erp_blunting_flag": blunting_flag,
        "fast_clock_coverage": fast_coverage,
        "fast_tradability": fast_tradability,
        "fast_trend_bias": fast_trend,
        "fast_breakdown": fast_breakdown,
    }
    if slow_zone == "UNKNOWN":
        return {
            **base,
            "regime": "UNKNOWN",
            "basis": "SLOW_CLOCK_UNKNOWN",
            "note": "慢时钟估值分位不足，无法合成",
        }
    if slow_zone == "OVERHEATED_ALERT_ZONE":
        return {
            **base,
            "regime": "CYCLE_TOP_RISK_ALERT",
            "basis": "OVERHEATED_SLOW_CLOCK",
            "note": "慢时钟过热/泡沫警戒区；不以快时钟掩盖",
        }
    if fast_coverage in {
        "NOT_AVAILABLE_BEFORE_2024",
        "FAST_CLOCK_MISSING_FOR_DATE",
        "NOT_AVAILABLE",
    }:
        return {
            **base,
            "regime": "UNKNOWN",
            "basis": "FAST_CLOCK_NOT_AVAILABLE",
            "note": "快时钟在 2024 前无可用记录；仅输出慢时钟气候带",
        }
    if slow_zone == "DEEP_VALUE_ZONE":
        if fast_coverage == "FULL_TDX":
            if fast_tradability == "ACTIVE" or (
                fast_tradability != "DEFENSIVE"
                and fast_breakdown != "CONFIRMED"
                and fast_trend == "BULL_BIAS"
            ):
                return {
                    **base,
                    "regime": "CYCLE_BOTTOM_RESONANCE",
                    "basis": "DEEP_VALUE_AND_FAST_CONFIRMED",
                    "note": "深度价值 + 快时钟确认（右腿共振）",
                }
            if fast_tradability == "DEFENSIVE" or fast_trend == "BEAR_BIAS":
                return {
                    **base,
                    "regime": "LEFT_VALUE_WAIT_RIGHT",
                    "basis": "DEEP_VALUE_FAST_DEFENSIVE_OR_BEAR",
                    "note": "深度价值但快时钟防御/空头；左侧价值，等待右侧",
                }
            return {
                **base,
                "regime": "LEFT_VALUE_WAIT_RIGHT",
                "basis": "DEEP_VALUE_WAIT_CONFIRMATION",
                "note": "深度价值但快时钟未确认；左侧价值，等待右侧",
            }
        if fast_coverage == "PARTIAL_PRICE_ONLY":
            if fast_trend == "BULL_BIAS" and fast_breakdown != "CONFIRMED":
                return {
                    **base,
                    "regime": "CYCLE_BOTTOM_RESONANCE",
                    "basis": "DEEP_VALUE_PARTIAL_BULL_NO_CONFIRMED_BREAKDOWN",
                    "note": "深度价值 + 价格维度快时钟多头（PARTIAL_PRICE_ONLY）",
                }
            if fast_trend == "BEAR_BIAS":
                return {
                    **base,
                    "regime": "LEFT_VALUE_WAIT_RIGHT",
                    "basis": "DEEP_VALUE_PARTIAL_BEAR",
                    "note": "深度价值但价格维度空头（PARTIAL_PRICE_ONLY）；左侧等待",
                }
            return {
                **base,
                "regime": "LEFT_VALUE_WAIT_RIGHT",
                "basis": "DEEP_VALUE_PARTIAL_WAIT",
                "note": "深度价值但快时钟仅价格维度且未确认；左侧等待",
            }
    if slow_zone == "NEUTRAL_ZONE":
        basis = (
            "NEUTRAL_ZONE_FULL_FAST"
            if fast_coverage == "FULL_TDX"
            else "NEUTRAL_ZONE_PARTIAL_PRICE_ONLY"
        )
        return {
            **base,
            "regime": "STRUCTURAL_SWING_REGIME",
            "basis": basis,
            "note": "慢时钟中性区 + 有效快时钟；结构性摆动",
        }
    return {**base, "regime": "UNKNOWN", "basis": "UNMAPPED", "note": "未映射组合"}


def attach_fast_dual(
    context: dict[str, Any],
    cache: Mapping[str, Any],
    fast_dashboard: Mapping[str, Any],
    config: Mapping[str, Any],
    v1_config: Mapping[str, Any],
    end_date: str,
) -> None:
    records: list[dict[str, Any]] = context["records"]
    frozen_date = str(config["dual_clock"].get("fast_tdx_frozen_date", "2026-09-29"))
    fast_by_date: dict[str, dict[str, Any]] = {}
    for rec in fast_dashboard.get("records", []):
        trends = rec.get("trends") or {}
        trend_obj = (trends.get("000300.SH") or {}).get("trend") or {}
        breakdown_obj = (trends.get("000300.SH") or {}).get("breakdown") or {}
        lights = rec.get("three_lights") or {}
        fast_by_date[str(rec.get("date"))] = {
            "tradability": (rec.get("tradability") or {}).get("rating"),
            "trend_bias": trend_obj.get("state"),
            "breakdown": breakdown_obj.get("state") or "NONE",
            "lights": {
                key: (lights.get(key) or {}).get("light")
                for key in ("volume", "leadership", "profit")
            },
            "source": "MARKET_DASHBOARD_2024_2026_JSON",
        }

    # Price-only fast clock after the TDX freeze: local 000300.SH price axis
    # (shared_data + Tencent).  No amount -> breakdown volume condition will
    # be UNKNOWN/not-triggered; we do not fabricate TDX lights.
    axis = context.get("price_axis") or []
    price_bars = [
        BarRow(date.fromisoformat(str(day)), float(close), None)
        for day, close in axis
        if str(day) <= end_date and close is not None and close > 0
    ]
    price_series = Series("000300.SH", price_bars)
    price_breakdown = breakdown_states(price_series, v1_config) if price_bars else {}
    price_dates = set(price_series.dates)

    for rec in records:
        t = str(rec["date"])
        price_as_of: str | None = None
        if t < "2024-01-01":
            coverage = "NOT_AVAILABLE_BEFORE_2024"
            tradability = trend = breakdown = None
            lights = None
            ladder = None
            fast_source = None
        elif t <= frozen_date:
            fb = fast_by_date.get(t)
            if fb is None:
                coverage = "FAST_CLOCK_MISSING_FOR_DATE"
                tradability = trend = breakdown = None
                lights = None
                ladder = None
                fast_source = None
            else:
                coverage = "FULL_TDX"
                tradability = fb["tradability"]
                trend = fb["trend_bias"]
                breakdown = fb["breakdown"]
                lights = fb["lights"]
                ladder = None
                fast_source = fb["source"]
        else:
            td = date.fromisoformat(t)
            max_fill = int(config["dual_clock"].get("fast_price_max_fill_days", 5))
            if td in price_dates:
                price_as_of = t
            else:
                # Use the latest available price date if within max_fill days
                # (e.g. 2026-12-15..17 have treasury data but Tencent cache
                # stops at 2026-12-14); label the price_as_of date honestly.
                prior = [d for d in price_dates if d <= td]
                if prior:
                    last_price = max(prior)
                    if (td - last_price).days <= max_fill:
                        price_as_of = last_price.isoformat()
            if price_as_of is not None:
                pdate = date.fromisoformat(price_as_of)
                coverage = "PARTIAL_PRICE_ONLY"
                tradability = "TDX_FROZEN_AT_2026-09-29"
                trend = trend_state(price_series, pdate, v1_config, calendar=price_series.dates)[
                    "state"
                ]
                breakdown = price_breakdown.get(pdate, {}).get("state", "NONE")
                ladder = defense_ladder(price_series, pdate, v1_config)["layer"]
                lights = "TDX_FROZEN_AT_2026-09-29"
                fast_source = "LOCAL_000300_PRICE_AXIS_NO_AMOUNT"
                if price_as_of != t:
                    fast_source += "_FORWARD_FILLED_PRICE"
            else:
                coverage = "NOT_AVAILABLE"
                tradability = trend = breakdown = None
                lights = None
                ladder = None
                fast_source = None
                price_as_of = None
        rec["fast_clock"] = {
            "coverage": coverage,
            "tradability": tradability,
            "trend_bias": trend,
            "breakdown": breakdown,
            "lights": lights,
            "ladder": ladder,
            "source": fast_source,
            "price_as_of": price_as_of,
            "frozen_note": (
                "TDX 三灯/全市场宽度止于 2026-09-29；2026-09-29 后仅价格维度，不伪造三灯"
                if t > frozen_date
                else None
            ),
        }
        rec["dual_clock"] = synthesize_dual_clock(
            rec.get("slow_clock_zone", "UNKNOWN"),
            rec.get("erp_blunting_flag"),
            coverage,
            tradability,
            trend,
            breakdown,
        )


def comparison_at(
    context: Mapping[str, Any], config: Mapping[str, Any], date_str: str
) -> dict[str, Any]:
    timeline = context["timeline"]
    idx = bisect.bisect_left(timeline, date_str)
    if idx >= len(timeline) or timeline[idx] != date_str:
        return {}
    out: dict[str, Any] = {}
    codes = [str(config["m1"]["primary_index"])] + [c for c in config["m1"]["comparison_indices"]]
    for code in codes:
        m = context["metrics_by_code"].get(code)
        if not m:
            continue
        out[code] = {
            "close": m["close"][idx],
            "pe_ttm": m["pe_ttm"][idx],
            "pb": m["pb"][idx],
            "value_source": m["value_source"],
            "earnings_yield": m["earnings_yield"][idx],
            "erp_earnings": m["erp_earnings"][idx],
            "erp_earnings_pctl_5y": _pctl(m["pctl"]["erp_earnings"], idx)["pctl_5y"],
            "pe_ttm_pctl_5y": _pctl(m["pctl"]["pe_ttm"], idx)["pctl_5y"],
            "pb_pctl_5y": _pctl(m["pctl"]["pb"], idx)["pctl_5y"],
            "dividend_yield_pending": DY_PENDING_REASON,
        }
    return out


def _blunting_stats(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    valid = [r for r in records if r.get("erp_blunting_flag") is not None]
    triggered = [r for r in valid if r.get("erp_blunting_flag") is True]
    return {
        "days": len(records),
        "valid_days": len(valid),
        "trigger_days": len(triggered),
        "trigger_rate_valid": (len(triggered) / len(valid)) if valid else None,
        "trigger_rate_all": (len(triggered) / len(records)) if records else None,
        "first_trigger": triggered[0]["date"] if triggered else None,
        "last_trigger": triggered[-1]["date"] if triggered else None,
        "sample_trigger_dates": [r["date"] for r in triggered[:12]],
    }


def _counts(
    records: Sequence[Mapping[str, Any]],
    getter: Callable[[Mapping[str, Any]], object],
) -> dict[str, int]:
    counts: dict[str, int] = {}
    for rec in records:
        key = str(getter(rec))
        counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))


def evaluate_market_cycle(
    cache: Mapping[str, Any],
    config: Mapping[str, Any],
    ledger: Mapping[str, Any],
    fast_dashboard: Mapping[str, Any],
    v1_config: Mapping[str, Any],
    *,
    end_date: str,
    key_nodes: Sequence[tuple[str, str]],
    price_axis: Sequence[tuple[str, float]] | None = None,
) -> dict[str, Any]:
    context = build_context(cache, config, ledger, end_date, price_axis=price_axis)
    if not context.get("timeline"):
        raise ValueError("empty timeline")
    context["price_axis"] = list(price_axis) if price_axis is not None else []
    attach_fast_dual(context, cache, fast_dashboard, config, v1_config, end_date)
    records = context["records"]
    timeline = context["timeline"]
    latest = records[-1]
    price_dates_avail = [r["date"] for r in records if r.get("close_000300") is not None]
    last_price_date = price_dates_avail[-1] if price_dates_avail else None
    last_price_close = None
    if last_price_date is not None:
        last_price_close = next(r["close_000300"] for r in records if r["date"] == last_price_date)
    latest = {
        **latest,
        "comparison": comparison_at(context, config, latest["date"]),
        "snapshot": context.get("snapshot", {}),
        "latest_snapshot_date": max(
            (
                str(item.get("date"))
                for item in (context.get("snapshot") or {}).values()
                if item.get("date")
            ),
            default=None,
        ),
        "last_price_date": last_price_date,
        "last_price_close": last_price_close,
    }

    nodes = []
    for requested, label in key_nodes:
        idx = bisect.bisect_right(timeline, requested) - 1
        if idx < 0:
            nodes.append(
                {
                    "label": label,
                    "requested_date": requested,
                    "actual_date": None,
                    "node_status": "NOT_FOUND",
                }
            )
            continue
        actual = timeline[idx]
        gap_days = abs((date.fromisoformat(actual) - date.fromisoformat(requested)).days)
        node = {
            **dict(records[idx]),
            "node_label": label,
            "requested_date": requested,
            "actual_date": actual,
            "node_status": "EXACT" if actual == requested else "NEAREST_PRIOR",
            "node_gap_days": gap_days,
            "comparison": comparison_at(context, config, actual),
        }
        nodes.append(node)

    rec_2022_2024 = [r for r in records if "2022-01-01" <= r["date"] <= "2024-12-31"]
    rec_2024_2026 = [r for r in records if r["date"] >= "2024-01-01"]
    distribution = {
        "slow_clock_zone_all": _counts(records, lambda r: r["slow_clock_zone"]),
        "slow_clock_zone_2024_2026": _counts(rec_2024_2026, lambda r: r["slow_clock_zone"]),
        "dual_clock_regime_2024_2026": _counts(rec_2024_2026, lambda r: r["dual_clock"]["regime"]),
        "fast_clock_coverage_2024_2026": _counts(
            rec_2024_2026, lambda r: r["fast_clock"]["coverage"]
        ),
        "erp_blunting_flag_all": _counts(records, lambda r: r["erp_blunting_flag"]),
        "policy_freshness_all": _counts(records, lambda r: r["policy_freshness"]),
    }
    blunting_stats = {
        "window_2022_2024": _blunting_stats(rec_2022_2024),
        "full_2010_2026": _blunting_stats(records),
    }
    limitations = [
        (
            "估值来源：蛋卷公开接口（pe_history/pb_history/dj，周频 2016-12-19 起）；"
            "2010-2016 期间 PE/PB/ERP 如实为 null/MISSING，不编造。"
        ),
        (
            "中证指数官网 index-perf 在 2026-12-17 触发 403 限流，本轮未调用；"
            "csindex 仅保留为可选 --source 插件。"
        ),
        (
            "股息率：历史日频 erp_dividend 标 MISSING_PENDING_CSINDEX_TRI"
            "（未拉到中证全收益前不倒推伪造）；最新快照展示蛋卷官方股息率。"
        ),
        (
            "蛋卷周频 PE/PB 对交易日 t 仅前向填充 <= t 且距 t <=10 自然日的最近一期；"
            "超窗标 MISSING。"
        ),
        (
            "滚动分位：5 年窗口 "
            f"{int(config['pit']['rolling_days'])} 交易日、"
            f"min_history {int(config['pit']['min_history_days'])} 交易日；"
            "蛋卷历史自 2016-12-19 起，2018-12 后（约 2019-01）才启动 5 年分位，"
            "2021-12 后满窗。"
        ),
        "美股 10Y 收益率在部分日期为 null（保留 None）；LPR 数据从 2018-10-15 起。",
        "两融数据从 2010-03-31 起；交易日 T 仅使用 DIM_DATE < T 的记录。",
        (
            "IPO 募资额优先 DEC_SUMFINA；因东财单位在 CNY/亿元间混用，"
            "已按发行价×发行量交叉校验统一为 CNY 并记录 raise_source。"
        ),
        "ETF 净流入、回购注销、基金发行月度：UNKNOWN_PENDING_IDEA008（不伪造）。",
        (
            "政策台账为 PUBLIC_MILESTONE_LEDGER，human_signed_off=false；"
            "2026 样例模板为 UNKNOWN/待人工签认；不生成政策分数。"
        ),
        "大行 2026 挂牌利率未获取，使用最后已知公开里程碑并标 PENDING_HUMAN_REVIEW。",
        (
            "快时钟在 2024-01-01 前无可用记录；"
            "2026-09-29 后为 PARTIAL_PRICE_ONLY（三灯冻结，不伪造）。"
        ),
        "所有阈值仍为 V2_MACRO_CANDIDATE_UNCALIBRATED；产品不是交易指令、投资建议或收益预测。",
    ]
    return {
        "schema": "idea007.macro-cycle@0.1",
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "param_status": "V2_MACRO_CANDIDATE_UNCALIBRATED",
        "labels": LABELS,
        "config_ref": "configs/v2_macro_cycle.json",
        "ledger_ref": "configs/macro_policy_ledger.json",
        "fast_dashboard_ref": "outputs/market_dashboard_2024_2026.json",
        "end_date": end_date,
        "timeline": {
            "first": timeline[0],
            "last": timeline[-1],
            "trading_days": len(timeline),
        },
        "coverage": cache.get("coverage"),
        "records": records,
        "latest": latest,
        "key_nodes": nodes,
        "erp_blunting_stats": blunting_stats,
        "state_distribution": distribution,
        "limitations": limitations,
    }
