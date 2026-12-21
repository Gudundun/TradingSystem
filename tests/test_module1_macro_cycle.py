"""Module 1 macro-cycle tests (all offline; no network or external research paths)."""

from __future__ import annotations

import copy
import json
import urllib.error
from datetime import date, timedelta
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from trading_system.market_radar import macro_cycle as macro
from trading_system.market_radar import macro_fetch as fetch
from trading_system.market_radar.market_dashboard import load_market_config

CONFIG = macro.load_macro_cycle_config()
LEDGER = macro.load_macro_policy_ledger()
V1_CONFIG = load_market_config("v1_1_tuned")


def small_config() -> dict[str, Any]:
    cfg = copy.deepcopy(CONFIG)
    cfg["pit"]["rolling_days"] = 10
    cfg["pit"]["min_history_days"] = 5
    cfg["pit"]["dy_min_trading_days"] = 10
    cfg["pit"]["dy_max_trading_days"] = 40
    return cfg


def make_dates(start: date, n: int) -> list[str]:
    out: list[str] = []
    cur = start
    while len(out) < n:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


def make_series_rows(
    dates: list[str],
    base: float = 3000.0,
    step: float = 5.0,
    pe_start: float | None = 12.0,
) -> list[dict[str, Any]]:
    rows = []
    pe = pe_start
    for i, d in enumerate(dates):
        pe_val = None if pe is None else round(pe + 0.05 * i, 2)
        rows.append(
            {
                "trade_date": d,
                "close": base + step * i,
                "change": step,
                "change_pct": 0.1,
                "trading_value": 1000.0,
                "pe_ttm": pe_val,
            }
        )
    return rows


def make_cache(dates: list[str], *, pe_2010_2012_none: bool = False) -> dict[str, Any]:
    rows = make_series_rows(dates)
    if pe_2010_2012_none:
        for r in rows:
            if r["trade_date"] < "2013-01-01":
                r["pe_ttm"] = None
    tr = make_series_rows(dates, base=5000.0, step=10.0)
    for r in tr:
        r["pe_ttm"] = None
    csindex = {
        "000300": rows,
        "H00300": tr,
        "000016": make_series_rows(dates, base=2500.0, step=4.0),
        "H00016": make_series_rows(dates, base=4000.0, step=8.0),
        "000922": make_series_rows(dates, base=5000.0, step=6.0),
        "H00922": make_series_rows(dates, base=8000.0, step=12.0),
    }
    treasury = []
    for i, d in enumerate(dates):
        treasury.append(
            {
                "date": d,
                "cn_2y": 2.0,
                "cn_5y": 2.5,
                "cn_10y": 3.0 - 0.01 * i if i < 100 else 2.0,
                "cn_30y": 3.5,
                "us_10y": 4.0,
            }
        )
    margin = []
    for i, d in enumerate(dates):
        # T-1 visibility: record at date d is only visible strictly after d.
        margin.append(
            {
                "date": d,
                "ltsz": 1e13,
                "rzye": 1e11,
                "rzyezb_pct": 1.0 + 0.01 * i,
                "rqye": 1e9,
                "rzrqye": 1.01e11,
            }
        )
    money = []
    pmi = []
    months = []
    cur = date(2023, 1, 1)
    while cur <= date(2025, 12, 1):
        months.append(cur.strftime("%Y-%m"))
        cur = date(cur.year + (cur.month // 12), cur.month % 12 + 1, 1)
    for m in months:
        money.append({"report_month": m, "m2_yoy": 8.0, "m1_yoy": 5.0, "m1_m2_scissors": -3.0})
        pmi.append({"report_month": m, "pmi_mfg": 49.0, "pmi_non_mfg": 50.5})
    lpr = [{"trade_date": dates[0], "lpr1y": 3.0, "lpr5y": 3.5}]
    deposit = [{"report_date": "2015-10-24", "deposit_rate_ba": 1.5}]
    ipo = []
    for i, d in enumerate(dates[::10]):
        ipo.append(
            {
                "code": f"600{i:03d}",
                "name": f"IPO{i}",
                "listing_date": d,
                "issue_price": 10.0,
                "total_issue_num": 1000.0,
                "dec_sumfina_raw": 1e8,
                "netsumfina_raw": 9e7,
                "ld_close_change": -5.0 if i % 2 == 0 else 10.0,
                "market_type": "主板",
                "raise_cny": 1e8,
                "raise_source": "DEC_SUMFINA_CNY",
                "raise_unit_normalized": False,
            }
        )
    sources = {
        "treasury": treasury,
        "csindex": csindex,
        "margin": margin,
        "money_supply": money,
        "pmi": pmi,
        "lpr": lpr,
        "deposit_rate": deposit,
        "ipo": ipo,
    }
    return {
        "schema": fetch.CACHE_SCHEMA,
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "param_status": "V2_MACRO_CANDIDATE_UNCALIBRATED",
        "sources": sources,
        "coverage": fetch.build_coverage(sources),
    }


def make_fast_dashboard(dates: list[str]) -> dict[str, Any]:
    records = []
    for i, d in enumerate(dates):
        if d < "2024-01-01":
            continue
        if i % 3 == 0:
            tradability, trend, breakdown = "ACTIVE", "BULL_BIAS", "NONE"
        elif i % 3 == 1:
            tradability, trend, breakdown = "DEFENSIVE", "BEAR_BIAS", "CONFIRMED"
        else:
            tradability, trend, breakdown = "NEUTRAL", "MIXED", "NONE"
        records.append(
            {
                "date": d,
                "tradability": {"rating": tradability},
                "trends": {
                    "000300.SH": {
                        "trend": {"state": trend},
                        "breakdown": {"state": breakdown},
                    }
                },
                "three_lights": {
                    "volume": {"light": "YELLOW"},
                    "leadership": {"light": "YELLOW"},
                    "profit": {"light": "YELLOW"},
                },
            }
        )
    return {"records": records}


# ---------------------------------------------------------------------------
# Fetch helpers
# ---------------------------------------------------------------------------
def test_iso_day_accepts_compact_and_iso() -> None:
    assert fetch._iso_day("20100101") == "2010-01-01"
    assert fetch._iso_day("2010-01-04 00:00:00") == "2010-01-04"
    assert fetch._iso_day("bad") is None
    assert fetch._iso_day(None) is None


def test_normalize_ipo_raise_units() -> None:
    # DEC_SUMFINA in 亿元 (1.5) while issue price x num x 10000 = 1.509e8
    raise_cny, source, normalized = fetch.normalize_ipo_raise(5.03, 3000.0, 1.509)
    assert raise_cny == pytest.approx(1.509e8)
    assert source == "DEC_SUMFINA_UNIT_NORMALIZED_CNY"
    assert normalized is True
    # DEC_SUMFINA already in CNY
    raise_cny2, source2, normalized2 = fetch.normalize_ipo_raise(13.49, 5168.0, 697163200.0)
    assert raise_cny2 == pytest.approx(697163200.0)
    assert source2 == "DEC_SUMFINA_CNY"
    assert normalized2 is False
    # fallback only
    raise_cny3, source3, _ = fetch.normalize_ipo_raise(10.0, 1000.0, None)
    assert raise_cny3 == pytest.approx(1e8)
    assert source3 == "ISSUE_PRICE_X_TOTAL_ISSUE_NUM_X10000"
    # missing
    assert fetch.normalize_ipo_raise(None, None, None) == (None, "MISSING", False)


def test_csindex_holiday_duplicate_cleanup() -> None:
    rows = [
        {
            "trade_date": "2014-01-01",
            "close": 2321.98,
            "change": -8.05,
            "change_pct": -0.35,
            "trading_value": 490.12,
        },
        {
            "trade_date": "2014-01-02",
            "close": 2321.98,
            "change": -8.05,
            "change_pct": -0.35,
            "trading_value": 490.12,
        },
        {
            "trade_date": "2014-01-03",
            "close": 2290.78,
            "change": -31.2,
            "change_pct": -1.34,
            "trading_value": 577.4,
        },
    ]
    cleaned = fetch._clean_csindex_rows(rows, "2014-01-01")
    assert [r["trade_date"] for r in cleaned] == ["2014-01-02", "2014-01-03"]
    # Weekend rows are always dropped.
    rows2 = [
        {"trade_date": "2014-01-04", "close": 1, "change": 0, "change_pct": 0, "trading_value": 0}
    ]
    assert fetch._clean_csindex_rows(rows2, "2014-01-04") == []


def test_polite_fetcher_retry_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    sleeps: list[float] = []

    def fake_open(request: Any, timeout: float) -> bytes:
        calls.append(1)
        if len(calls) < 3:
            raise OSError("boom")
        return json.dumps({"ok": True}).encode()

    fetcher = fetch.PoliteFetcher(
        min_interval=0.35, max_retries=3, sleep=sleeps.append, clock=lambda: 0.0, opener=fake_open
    )
    assert fetcher.get_json("http://x", label="t") == {"ok": True}
    assert len(calls) == 3
    backoffs = [value for value in sleeps if value >= 1.0]
    assert backoffs == [1.0, 2.0]


def test_polite_fetcher_does_not_retry_403() -> None:
    calls: list[int] = []
    sleeps: list[float] = []

    def fake_open(request: Any, timeout: float) -> bytes:
        calls.append(1)
        raise urllib.error.HTTPError("http://x", 403, "Forbidden", Message(), None)

    fetcher = fetch.PoliteFetcher(
        min_interval=0.35,
        max_retries=3,
        sleep=sleeps.append,
        clock=lambda: 0.0,
        opener=fake_open,
    )
    with pytest.raises(fetch.RateLimitedError):
        fetcher.get_json("http://x/csindex", label="csindex")
    assert len(calls) == 1
    assert sleeps == []


# ---------------------------------------------------------------------------
# PIT rules
# ---------------------------------------------------------------------------
def test_margin_t_minus_1_pit() -> None:
    dates = make_dates(date(2024, 1, 1), 5)
    cache = make_cache(dates)
    ctx = macro.build_context(cache, small_config(), LEDGER, dates[-1])
    idx = ctx["timeline"].index(dates[2])
    rec = ctx["records"][idx]
    # margin record dated dates[2] must NOT be visible at dates[2]
    expected = cache["sources"]["margin"][1]["rzyezb_pct"]
    assert rec["rzyezb_pct"] == pytest.approx(expected)
    idx0 = ctx["timeline"].index(dates[0])
    assert ctx["records"][idx0]["rzyezb_pct"] is None


def test_m1m2_effective_next_month_16() -> None:
    dates = make_dates(date(2024, 1, 1), 60)
    cache = make_cache(dates)
    # report month 2024-01 -> effective 2024-02-16
    ctx = macro.build_context(cache, small_config(), LEDGER, dates[-1])
    rec_before = next(r for r in ctx["records"] if r["date"] == "2024-02-15")
    rec_on = next(r for r in ctx["records"] if r["date"] == "2024-02-16")
    assert (
        rec_before["m1_m2_effective_month"] is None
        or rec_before["m1_m2_effective_month"] < "2024-01"
    )
    assert rec_on["m1_m2_effective_month"] == "2024-01"


def test_pmi_effective_next_month_01() -> None:
    dates = make_dates(date(2024, 1, 1), 60)
    cache = make_cache(dates)
    ctx = macro.build_context(cache, small_config(), LEDGER, dates[-1])
    rec_before = next(r for r in ctx["records"] if r["date"] == "2024-01-31")
    rec_on = next(r for r in ctx["records"] if r["date"] == "2024-02-01")
    assert (
        rec_before["pmi_effective_month"] is None or rec_before["pmi_effective_month"] < "2024-01"
    )
    assert rec_on["pmi_effective_month"] == "2024-01"


def test_ipo_listing_strictly_before_t_and_window() -> None:
    dates = make_dates(date(2024, 1, 1), 80)
    cache = make_cache(dates)
    listing_day = cache["sources"]["ipo"][0]["listing_date"]
    ctx = macro.build_context(cache, small_config(), LEDGER, dates[-1])
    rec_on = next(r for r in ctx["records"] if r["date"] == listing_day)
    rec_next = next(r for r in ctx["records"] if r["date"] > listing_day)
    assert rec_on["ipo_count_90d"] == 0
    assert rec_next["ipo_count_90d"] >= 1
    # Break rate requires sample >= 5; early days are SAMPLE_TOO_SMALL
    assert rec_on["ipo_break_status"] == "SAMPLE_TOO_SMALL"
    assert rec_on["ipo_break_rate_90d"] is None


def test_pe_missing_stays_none_and_insufficient_history() -> None:
    dates = make_dates(date(2010, 1, 4), 80)
    cache = make_cache(dates, pe_2010_2012_none=True)
    cfg = small_config()
    cfg["pit"]["min_history_days"] = 100
    ctx = macro.build_context(cache, cfg, LEDGER, dates[-1])
    for rec in ctx["records"]:
        if rec["date"] < "2013-01-01":
            assert rec["pe_ttm"] is None
            assert rec["earnings_yield"] is None
            assert rec["pe_ttm_pctl_status"] == "MISSING"
            assert rec["slow_clock_zone"] == "UNKNOWN"

    # With PE values present but fewer than min_history_days, percentile is
    # explicitly INSUFFICIENT_HISTORY (never computed from future data).
    cache2 = make_cache(dates, pe_2010_2012_none=False)
    cfg2 = small_config()
    cfg2["pit"]["min_history_days"] = 500
    ctx2 = macro.build_context(cache2, cfg2, LEDGER, dates[-1])
    rec2 = ctx2["records"][-1]
    assert rec2["pe_ttm"] is not None
    assert rec2["pe_ttm_pctl_status"] == "INSUFFICIENT_HISTORY"
    assert rec2["pe_ttm_pctl_5y"] is None
    assert rec2["erp_earnings_pctl_status"] == "INSUFFICIENT_HISTORY"


def test_rolling_percentile_prefix_and_insufficient() -> None:
    values = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
    res = macro.rolling_percentiles(values, window=4, min_history=4)
    assert res[2]["status"] == "INSUFFICIENT_HISTORY"  # 3 values < 4
    assert res[2]["pctl_5y"] is None and res[2]["pctl_all"] is None
    assert res[3]["status"] == "OK"  # 4 valid values in window
    assert res[3]["pctl_5y"] == pytest.approx(1.0)
    assert res[3]["pctl_all"] == pytest.approx(1.0)
    # None stays None / MISSING, never 0
    res_none = macro.rolling_percentiles([1.0, 2.0, 3.0, None, 4.0], window=4, min_history=3)
    assert res_none[3]["value"] is None and res_none[3]["status"] == "MISSING"
    # strict prefix: pctl at i must not change if future values are appended
    base = macro.rolling_percentiles(values, window=4, min_history=3)
    appended = macro.rolling_percentiles(values + [100.0, 200.0], window=4, min_history=3)
    for i in range(len(values)):
        assert base[i] == appended[i]


def test_dividend_yield_formula_and_window() -> None:
    dates = make_dates(date(2024, 1, 1), 300)
    price = [{"trade_date": d, "close": 100.0} for d in dates]
    tr = [{"trade_date": d, "close": 100.0 * (1.03 ** (i / 250.0))} for i, d in enumerate(dates)]
    cfg = small_config()
    cfg["pit"]["dy_min_trading_days"] = 200
    cfg["pit"]["dy_max_trading_days"] = 280
    out = macro.compute_dividend_yield(price, tr, dates, cfg)
    # first ~250 days are None until the 365-day lookback has >= 200 trading days
    assert all(v is None for v in out[:200])
    last = out[-1]
    assert last is not None and last > 0
    # verify formula with explicit t_prev
    t = dates[-1]
    cutoff = (date.fromisoformat(t) - timedelta(days=365)).isoformat()
    import bisect

    j = bisect.bisect_right(dates, cutoff) - 1
    expected = (
        (tr[-1]["close"] / price[-1]["close"]) / (tr[j]["close"] / price[j]["close"]) - 1
    ) * 100
    assert last == pytest.approx(expected)


# ---------------------------------------------------------------------------
# ERP blunting guardrail
# ---------------------------------------------------------------------------
def _blunting_setup(
    erp_high: bool,
    low_yield: bool,
    pmi_weak: bool,
    scissors_weak: bool,
) -> dict[str, Any]:
    # Build a synthetic context and evaluate the blunting logic via build_context.
    dates = make_dates(date(2024, 1, 1), 120)
    cache = make_cache(dates)
    cfg = small_config()
    # Make PE fall strongly so ERP percentile is high at the end.
    for i, r in enumerate(cache["sources"]["csindex"]["000300"]):
        r["pe_ttm"] = 20.0 - 0.12 * i if erp_high else 20.0 + 0.01 * i
    if low_yield:
        for i, r in enumerate(cache["sources"]["treasury"]):
            r["cn_10y"] = 3.5 - 0.025 * i
    for row in cache["sources"]["pmi"]:
        row["pmi_mfg"] = 48.0 if pmi_weak else 52.0
    for row in cache["sources"]["money_supply"]:
        row["m1_m2_scissors"] = -3.5 if scissors_weak else 0.5
    ctx = macro.build_context(cache, cfg, LEDGER, dates[-1])
    record: dict[str, Any] = ctx["records"][-1]
    return record


def test_erp_blunting_triggers() -> None:
    rec = _blunting_setup(True, True, True, False)
    assert rec["erp_blunting_flag"] is True
    assert rec["erp_blunting_label"] == "ERP_BLUNTING_CREDIT_WEAK"
    assert "PMI_MFG_BELOW_50" in rec["erp_blunting_reasons"]


def test_erp_blunting_does_not_trigger_when_pmi_ok() -> None:
    rec = _blunting_setup(True, True, False, False)
    assert rec["erp_blunting_flag"] is False
    assert rec["erp_blunting_label"] is None


def test_erp_blunting_does_not_trigger_when_yield_not_low() -> None:
    rec = _blunting_setup(True, False, True, True)
    assert rec["erp_blunting_flag"] is False


# ---------------------------------------------------------------------------
# Policy ledger
# ---------------------------------------------------------------------------
def test_policy_freshness_and_future_event_blocking() -> None:
    events = [
        {
            "event_id": "OLD",
            "label": "old",
            "policy_direction": "EASING",
            "announced_at": "2024-01-01",
            "last_reviewed_at": "2024-01-01",
            "review_ttl_days": 90,
            "human_signed_off": False,
            "is_template": False,
        },
        {
            "event_id": "FUTURE",
            "label": "future",
            "policy_direction": "TIGHTENING",
            "announced_at": "2025-01-01",
            "last_reviewed_at": "2025-01-01",
            "review_ttl_days": 90,
            "human_signed_off": False,
            "is_template": False,
        },
    ]
    timeline = ["2024-01-01", "2024-03-31", "2024-04-01", "2024-12-31", "2025-01-01", "2025-01-02"]
    out = macro.evaluate_policy_ledger(events, timeline)
    assert out[0]["latest_policy_event_id"] is None  # announced_at < t strict
    assert out[1]["latest_policy_event_id"] == "OLD" and out[1]["policy_freshness"] == "FRESH"
    assert out[2]["policy_freshness"] == "STALE_NEEDS_REVIEW"  # 2024 leap year: 91 days
    assert out[3]["policy_freshness"] == "STALE_NEEDS_REVIEW"
    assert out[4]["latest_policy_event_id"] == "OLD"  # 2025-01-01 not visible on same day
    assert out[5]["latest_policy_event_id"] == "FUTURE"


def test_policy_freshness_exact_boundary() -> None:
    events = [
        {
            "event_id": "E",
            "announced_at": "2024-01-01",
            "last_reviewed_at": "2024-01-01",
            "review_ttl_days": 90,
            "policy_direction": "NEUTRAL",
        }
    ]
    out = macro.evaluate_policy_ledger(events, ["2024-03-31", "2024-04-01"])
    assert out[0]["days_since_review"] == 90
    assert out[0]["policy_freshness"] == "FRESH"
    assert out[1]["days_since_review"] == 91
    assert out[1]["policy_freshness"] == "STALE_NEEDS_REVIEW"


def test_big4_deposit_rate_ledger_switch() -> None:
    timeline = ["2015-10-23", "2015-10-24", "2024-10-18", "2026-12-16"]
    out = macro.big4_deposit_rate(LEDGER, timeline, CONFIG)
    assert out[0]["source"] == "PBOC_BENCHMARK_PRE_2015_10_24"
    assert out[1]["rate_1y"] == pytest.approx(1.75)
    assert out[2]["rate_1y"] == pytest.approx(1.10)
    # 2026-12-16 entry has null value -> keep last known and flag pending review
    assert out[3]["rate_1y"] == pytest.approx(0.95)
    assert out[3]["review_status"] == "PENDING_HUMAN_REVIEW"


# ---------------------------------------------------------------------------
# Dual-clock synthesis
# ---------------------------------------------------------------------------
def test_dual_clock_all_four_regimes() -> None:
    r1 = macro.synthesize_dual_clock(
        "DEEP_VALUE_ZONE", False, "FULL_TDX", "ACTIVE", "BULL_BIAS", "NONE"
    )
    assert r1["regime"] == "CYCLE_BOTTOM_RESONANCE"
    r2 = macro.synthesize_dual_clock(
        "DEEP_VALUE_ZONE", False, "FULL_TDX", "DEFENSIVE", "BEAR_BIAS", "NONE"
    )
    assert r2["regime"] == "LEFT_VALUE_WAIT_RIGHT"
    r3 = macro.synthesize_dual_clock("NEUTRAL_ZONE", False, "FULL_TDX", "NEUTRAL", "MIXED", "NONE")
    assert r3["regime"] == "STRUCTURAL_SWING_REGIME"
    r4 = macro.synthesize_dual_clock(
        "OVERHEATED_ALERT_ZONE", False, "FULL_TDX", "ACTIVE", "BULL_BIAS", "NONE"
    )
    assert r4["regime"] == "CYCLE_TOP_RISK_ALERT"


def test_dual_clock_partial_price_only_and_unknown() -> None:
    # 2026-09-29+ frozen lights: PARTIAL_PRICE_ONLY must be passed through honestly
    p1 = macro.synthesize_dual_clock(
        "DEEP_VALUE_ZONE",
        False,
        "PARTIAL_PRICE_ONLY",
        "TDX_FROZEN_AT_2026-09-29",
        "BEAR_BIAS",
        "NONE",
    )
    assert p1["regime"] == "LEFT_VALUE_WAIT_RIGHT"
    assert p1["fast_clock_coverage"] == "PARTIAL_PRICE_ONLY"
    assert p1["fast_tradability"] == "TDX_FROZEN_AT_2026-09-29"
    p2 = macro.synthesize_dual_clock(
        "DEEP_VALUE_ZONE",
        False,
        "PARTIAL_PRICE_ONLY",
        "TDX_FROZEN_AT_2026-09-29",
        "BULL_BIAS",
        "NONE",
    )
    assert p2["regime"] == "CYCLE_BOTTOM_RESONANCE"
    p3 = macro.synthesize_dual_clock(
        "NEUTRAL_ZONE", False, "PARTIAL_PRICE_ONLY", "TDX_FROZEN_AT_2026-09-29", "BEAR_BIAS", "NONE"
    )
    assert p3["regime"] == "STRUCTURAL_SWING_REGIME"
    assert p3["basis"] == "NEUTRAL_ZONE_PARTIAL_PRICE_ONLY"
    u = macro.synthesize_dual_clock("UNKNOWN", None, "NOT_AVAILABLE_BEFORE_2024", None, None, None)
    assert u["regime"] == "UNKNOWN"
    u2 = macro.synthesize_dual_clock(
        "DEEP_VALUE_ZONE", False, "NOT_AVAILABLE_BEFORE_2024", None, None, None
    )
    assert u2["regime"] == "UNKNOWN"


# ---------------------------------------------------------------------------
# Prefix invariance (no lookahead)
# ---------------------------------------------------------------------------
def test_prefix_invariance_full_pipeline() -> None:
    dates = make_dates(date(2024, 1, 1), 160)
    cache = make_cache(dates)
    fast = make_fast_dashboard(dates)
    cfg = small_config()
    end = dates[-1]
    base = macro.evaluate_market_cycle(
        cache,
        cfg,
        LEDGER,
        fast,
        V1_CONFIG,
        end_date=end,
        key_nodes=[(dates[50], "t50"), (end, "end")],
    )
    cut = 100
    t = dates[cut]
    # Tamper every data source strictly after t.
    tampered = copy.deepcopy(cache)
    for row in tampered["sources"]["treasury"]:
        if row["date"] > t:
            row["cn_10y"] = 99.0
    for code, rows in tampered["sources"]["csindex"].items():
        for row in rows:
            if row["trade_date"] > t:
                row["close"] = 999999.0
                row["pe_ttm"] = 1.0 if code == "000300" else row["pe_ttm"]
    for row in tampered["sources"]["margin"]:
        if row["date"] > t:
            row["rzyezb_pct"] = 99.0
    t_date = date.fromisoformat(t)
    for row in tampered["sources"]["money_supply"]:
        eff = macro._next_month_day(row["report_month"], 16)
        if eff > t_date:
            row["m1_m2_scissors"] = 99.0
    for row in tampered["sources"]["pmi"]:
        eff = macro._next_month_day(row["report_month"], 1)
        if eff > t_date:
            row["pmi_mfg"] = 99.0
    for row in tampered["sources"]["ipo"]:
        if row["listing_date"] > t:
            row["raise_cny"] = 9e12
            row["ld_close_change"] = -99.0
    fast_tampered = copy.deepcopy(fast)
    for rec in fast_tampered["records"]:
        if rec["date"] > t:
            rec["tradability"] = {"rating": "DEFENSIVE"}
            rec["trends"]["000300.SH"]["trend"] = {"state": "BEAR_BIAS"}
            rec["trends"]["000300.SH"]["breakdown"] = {"state": "CONFIRMED"}
    ledger_tampered = copy.deepcopy(LEDGER)
    ledger_tampered["policy_events"].append(
        {
            "event_id": "FUTURE_TAMPER",
            "label": "future",
            "policy_direction": "TIGHTENING",
            "announced_at": dates[cut + 1],
            "last_reviewed_at": dates[cut + 1],
            "review_ttl_days": 90,
            "human_signed_off": True,
            "is_template": False,
        }
    )
    tampered_result = macro.evaluate_market_cycle(
        tampered,
        cfg,
        ledger_tampered,
        fast_tampered,
        V1_CONFIG,
        end_date=t,
        key_nodes=[(dates[50], "t50"), (t, "t")],
    )
    base_t = next(r for r in base["records"] if r["date"] == t)
    tampered_t = tampered_result["records"][-1]
    assert base_t == tampered_t
    # Also compare all fields <= t
    for i, d in enumerate(dates):
        if d > t:
            break
        assert base["records"][i] == tampered_result["records"][i], d


def test_attach_fast_dual_after_freeze_is_partial_price_only() -> None:
    dates = make_dates(date(2024, 1, 1), 120)
    cache = make_cache(dates)
    fast = make_fast_dashboard(dates)
    cfg = small_config()
    cfg["dual_clock"]["fast_tdx_frozen_date"] = "2024-03-01"
    price_axis = [(d, 3000.0 + 5.0 * i) for i, d in enumerate(dates)]
    res = macro.evaluate_market_cycle(
        cache,
        cfg,
        LEDGER,
        fast,
        V1_CONFIG,
        end_date=dates[-1],
        key_nodes=[(dates[-1], "end")],
        price_axis=price_axis,
    )
    frozen_rec = next(r for r in res["records"] if r["date"] == "2024-03-01")
    after_rec = next(r for r in res["records"] if r["date"] > "2024-03-01")
    assert frozen_rec["fast_clock"]["coverage"] == "FULL_TDX"
    assert after_rec["fast_clock"]["coverage"] == "PARTIAL_PRICE_ONLY"
    assert after_rec["fast_clock"]["tradability"] == "TDX_FROZEN_AT_2026-09-29"
    assert after_rec["fast_clock"]["lights"] == "TDX_FROZEN_AT_2026-09-29"


# ---------------------------------------------------------------------------
# HTML / governance labels
# ---------------------------------------------------------------------------
def test_governance_labels() -> None:
    dates = make_dates(date(2024, 1, 1), 120)
    cache = make_cache(dates)
    fast = make_fast_dashboard(dates)
    res = macro.evaluate_market_cycle(
        cache,
        small_config(),
        LEDGER,
        fast,
        V1_CONFIG,
        end_date=dates[-1],
        key_nodes=[(dates[-1], "end")],
    )
    assert res["status"] == "PROPOSED"
    assert res["authority"] is False
    assert res["investment_value"] == "UNKNOWN"
    assert res["param_status"] == "V2_MACRO_CANDIDATE_UNCALIBRATED"
    assert res["labels"]["param_status"] == "V2_MACRO_CANDIDATE_UNCALIBRATED"
    serialized = json.dumps(res, ensure_ascii=False)
    assert '"authority": false' in serialized
    assert '"investment_value": "UNKNOWN"' in serialized


# ---------------------------------------------------------------------------
# Danjuan weekly PE/PB PIT and local price axis
# ---------------------------------------------------------------------------
def test_align_danjuan_weekly_strict_pit_and_window() -> None:
    rows = [
        {"date": "2024-01-05", "pe": 11.0},
        {"date": "2024-01-12", "pe": 12.0},
        {"date": "2024-02-02", "pe": 13.0},
    ]
    timeline = [
        "2024-01-04",  # before first weekly point -> None
        "2024-01-05",  # exact point
        "2024-01-10",  # gap 5d -> forward fill 2024-01-05
        "2024-01-16",  # gap 4d -> forward fill 2024-01-12
        "2024-02-01",  # gap 20d > 10 -> None
        "2024-02-02",  # exact
    ]
    out = macro.align_danjuan_weekly(rows, timeline, "pe")
    assert out[0][0] is None and out[0][2] == "BEFORE_DANJUAN_START"
    assert out[1] == (11.0, "2024-01-05", "OK")
    assert out[2] == (11.0, "2024-01-05", "OK")
    assert out[3] == (12.0, "2024-01-12", "OK")
    assert out[4][0] is None and out[4][2] == "BEYOND_WEEKLY_FILL_WINDOW"
    assert out[5] == (13.0, "2024-02-02", "OK")


def test_danjuan_value_used_and_dividend_pending() -> None:
    dates = make_dates(date(2024, 1, 1), 120)
    cache = make_cache(dates)
    cache["sources"].pop("csindex", None)
    cache["sources"]["danjuan"] = {
        "pe_history": {
            "SH000300": [{"date": d, "pe": 12.0 + 0.01 * i} for i, d in enumerate(dates[::5])],
            "SH000016": [{"date": d, "pe": 10.0} for d in dates[::5]],
            "SH000922": [{"date": d, "pe": 8.0} for d in dates[::5]],
        },
        "pb_history": {
            "SH000300": [{"date": d, "pb": 1.2 + 0.001 * i} for i, d in enumerate(dates[::5])],
            "SH000016": [{"date": d, "pb": 1.1} for d in dates[::5]],
            "SH000922": [{"date": d, "pb": 0.9} for d in dates[::5]],
        },
        "snapshot": {
            "SH000300": {
                "date": dates[-1],
                "pe": 13.0,
                "pb": 1.3,
                "dividend_yield": 0.0283,
                "dividend_yield_pct": 2.83,
                "roe": 0.10,
                "pe_percentile": 0.5,
                "pb_percentile": 0.4,
                "eva_type": "mid",
                "bond_yield": 0.05,
            },
            "SH000016": {
                "date": dates[-1],
                "pe": 11.8,
                "pb": 1.28,
                "dividend_yield": 0.0324,
                "dividend_yield_pct": 3.24,
                "roe": 0.11,
            },
            "SH000922": {
                "date": dates[-1],
                "pe": 8.9,
                "pb": 0.87,
                "dividend_yield": 0.0432,
                "dividend_yield_pct": 4.32,
                "roe": 0.10,
            },
        },
    }
    fast = make_fast_dashboard(dates)
    price_axis = [(d, 3000.0 + 5.0 * i) for i, d in enumerate(dates)]
    res = macro.evaluate_market_cycle(
        cache,
        small_config(),
        LEDGER,
        fast,
        V1_CONFIG,
        end_date=dates[-1],
        key_nodes=[(dates[-1], "end")],
        price_axis=price_axis,
    )
    latest = res["latest"]
    assert latest["value_source"] == "DANJUAN_WEEKLY_PE_PB"
    assert latest["pe_ttm"] is not None and latest["pb"] is not None
    assert latest["pb_pctl_5y"] is not None
    # daily dividend ERP is not fabricated
    assert latest["dy_12m_implied"] is None
    assert latest["erp_dividend"] is None
    assert latest["dy_method"] == "MISSING_PENDING_CSINDEX_TRI"
    # snapshot carries official dividend yields
    assert latest["snapshot"]["000300"]["dividend_yield_pct"] == pytest.approx(2.83)
    assert latest["snapshot"]["000016"]["dividend_yield_pct"] == pytest.approx(3.24)
    assert latest["snapshot"]["000922"]["dividend_yield_pct"] == pytest.approx(4.32)


def test_local_price_axis_merges_shared_and_tencent(tmp_path: Path) -> None:
    import sqlite3

    db = tmp_path / "pit.sqlite"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE index_daily_bars (code TEXT, trade_date TEXT, close REAL)")
    conn.executemany(
        "INSERT INTO index_daily_bars VALUES (?, ?, ?)",
        [("000300.SH", "2024-01-02", 3000.0), ("000300.SH", "2024-01-03", 3010.0)],
    )
    conn.commit()
    conn.close()
    tc = tmp_path / "tc.json"
    tc.write_text(
        json.dumps(
            {
                "items": {
                    "sh000300": {
                        "rows": [
                            {"trade_date": "2024-01-02", "close": 3001.0},
                            {"trade_date": "2024-01-04", "close": 3020.0},
                        ]
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    axis = macro.load_local_price_axis(db, tc)
    mapping = dict(axis)
    assert mapping["2024-01-02"] == pytest.approx(3001.0)  # Tencent overrides shared
    assert mapping["2024-01-03"] == pytest.approx(3010.0)
    assert mapping["2024-01-04"] == pytest.approx(3020.0)


def test_offline_rerun_is_byte_identical() -> None:
    dates = make_dates(date(2024, 1, 1), 120)
    cache = make_cache(dates)
    fast = make_fast_dashboard(dates)
    price_axis = [(d, 3000.0 + 5.0 * i) for i, d in enumerate(dates)]
    first = macro.evaluate_market_cycle(
        cache,
        small_config(),
        LEDGER,
        fast,
        V1_CONFIG,
        end_date=dates[-1],
        key_nodes=[(dates[-1], "end")],
        price_axis=price_axis,
    )
    second = macro.evaluate_market_cycle(
        cache,
        small_config(),
        LEDGER,
        fast,
        V1_CONFIG,
        end_date=dates[-1],
        key_nodes=[(dates[-1], "end")],
        price_axis=price_axis,
    )
    assert json.dumps(first, ensure_ascii=False, sort_keys=True) == json.dumps(
        second, ensure_ascii=False, sort_keys=True
    )


def test_narrow_band_margin_percentile_does_not_false_trigger_leverage_hot() -> None:
    """Coordinator audit regression: 2.43% margin at pctl>=0.90 in a narrow
    quiet band must NOT trigger systemic leverage_hot or block DEEP_VALUE_ZONE;
    systemic leverage (>=3.0% with pctl>=0.90, or >=3.5%) MUST trigger it.
    """
    dates = make_dates(date(2024, 1, 1), 80)
    cache = make_cache(dates, pe_2010_2012_none=False)
    # Build deep-value valuation on final day (low PE, high ERP) and narrow-band
    # margin rising gently from 2.0% to 2.45% (pctl=1.0, still < 3.0% floor).
    for i, row in enumerate(cache["sources"]["csindex"]["000300"]):
        row["pe_ttm"] = 14.0 - 0.05 * i
    for i, row in enumerate(cache["sources"]["margin"]):
        row["rzyezb_pct"] = 2.0 + 0.005 * i
    cfg = small_config()
    cfg["m4"]["leverage_hot_min_pct"] = 3.0
    ctx = macro.build_context(cache, cfg, LEDGER, dates[-1])
    last = ctx["records"][-1]
    assert last["rzyezb_pctl_5y"] >= 0.90
    assert last["rzyezb_pct"] < 3.0
    assert last["slow_clock_zone_details"]["leverage_pctl_elevated"] is True
    assert last["slow_clock_zone_details"]["leverage_hot"] is False
    assert last["slow_clock_zone"] == "DEEP_VALUE_ZONE"

    # Now push systemic leverage above 3.0% with high percentile -> leverage_hot blocks deep value
    cache["sources"]["margin"][-2]["rzyezb_pct"] = 3.15
    ctx2 = macro.build_context(cache, cfg, LEDGER, dates[-1])
    last2 = ctx2["records"][-1]
    assert last2["slow_clock_zone_details"]["leverage_hot"] is True
    assert last2["slow_clock_zone"] != "DEEP_VALUE_ZONE"
