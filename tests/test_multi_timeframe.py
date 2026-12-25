"""Tests for multi-timeframe adaptive horizon V1.1 (Batch 4 · PR-B4-1).

Ported from IDEA-009 ``test_idea009_multi_timeframe.py`` with research-workspace
paths and pre-built replay output artifacts removed; every test is pure offline
and reproducible.

Covers:
  1. Externalized V1 rules + parameter debt ledger + LF-normalised config hash.
  2. Strictly causal daily → weekly / monthly aggregation (zero look-ahead).
  3. Weinstein weekly stage + honest insufficient-sample handling.
  4. Four-profile dynamic horizon routing (dividend / cycle / trend weekly / tactical daily).
  5. Anti-self-deception guardrails (no horizon lengthening while losing / without cushion).
  6. Hard-stop floor never cancelled by weekly/monthly horizons.
  7. Timeframe stance diagnostics (daily break vs weekly intact washout warning, etc.).
  8. Pure-daily vs adaptive multi-timeframe exit simulator determinism & causality.
  9. Offline renderers & governance: 0 external links, node --check PASS,
     forbidden words = 0 in source/config/output, strict prefix causality.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import pytest

from trading_system.research_audit import multi_timeframe as mt
from trading_system.supply_demand.config_paths import lf_sha256_short

SOURCE_PATH = Path(mt.__file__).resolve()
CONFIG_PATH = mt.RULES_PATH


# ---------------------------------------------------------------------------
# Synthetic data helpers
# ---------------------------------------------------------------------------


def _make_weekday_bars(start: str, closes: list[float]) -> list[dict[str, Any]]:
    """Weekday-only daily bars; one bar per close value."""
    d = dt.date.fromisoformat(start)
    while d.weekday() >= 5:
        d += dt.timedelta(days=1)
    bars: list[dict[str, Any]] = []
    for c in closes:
        while d.weekday() >= 5:
            d += dt.timedelta(days=1)
        bars.append(
            {
                "trade_date": d.isoformat(),
                "open": round(c * 0.999, 4),
                "high": round(c * 1.005, 4),
                "low": round(c * 0.995, 4),
                "close": round(c, 4),
                "volume": 1000.0,
            }
        )
        d += dt.timedelta(days=1)
    return bars


def _weekly_flat_daily(
    weekly_closes: list[float], start: str = "2024-01-01"
) -> list[dict[str, Any]]:
    """Each week has 5 flat weekday bars at the weekly close."""
    return _make_weekday_bars(start, [c for c in weekly_closes for _ in range(5)])


def _gen_weekly(
    start_date: str,
    weekly_returns: list[float],
    intra: dict[int, list[float]] | None = None,
) -> list[dict[str, Any]]:
    """Generate weekday-only daily bars from per-week (or per-day) returns."""
    d = dt.date.fromisoformat(start_date)
    while d.weekday() != 0:
        d += dt.timedelta(days=1)
    bars: list[dict[str, Any]] = []
    price = 100.0
    for wi, wr in enumerate(weekly_returns):
        days = intra[wi] if (intra and wi in intra) else [wr] * 5
        for dr in days:
            while d.weekday() >= 5:
                d += dt.timedelta(days=1)
            price *= 1.0 + dr
            bars.append(
                {
                    "trade_date": d.isoformat(),
                    "open": round(price * 0.999, 4),
                    "high": round(price * 1.005, 4),
                    "low": round(price * 0.995, 4),
                    "close": round(price, 4),
                    "volume": 1000,
                }
            )
            d += dt.timedelta(days=1)
    return bars


def _bars_from_weekly_daily(
    start_monday: str, weekly_daily: list[list[float]]
) -> list[dict[str, Any]]:
    """Explicit 5-weekday-per-week closes (weekends skipped); each week has 5 values."""
    d = dt.date.fromisoformat(start_monday)
    while d.weekday() != 0:
        d += dt.timedelta(days=1)
    bars: list[dict[str, Any]] = []
    for week in weekly_daily:
        assert len(week) == 5
        for c in week:
            while d.weekday() >= 5:
                d += dt.timedelta(days=1)
            bars.append(
                {
                    "trade_date": d.isoformat(),
                    "open": round(c * 0.999, 4),
                    "high": round(c * 1.005, 4),
                    "low": round(c * 0.995, 4),
                    "close": round(c, 4),
                    "volume": 1000.0,
                }
            )
            d += dt.timedelta(days=1)
    return bars


def _scenario_high_gain_split(peak_daily_ret: float = 0.012) -> list[dict[str, Any]]:
    """14 pre-weeks slow rise, 5 weeks fast rise (peak ~+33% / ~+10%), a 2-day
    daily MA20 breakdown with Friday recovery (weekly still intact), then a
    multi-week decline that confirms a weekly MA10 breakdown."""
    weeks: list[list[float]] = []
    p = 100.0
    for _ in range(14):
        week = []
        for _ in range(5):
            p *= 1.001
            week.append(p)
        weeks.append(week)
    for _ in range(5):
        week = []
        for _ in range(5):
            p *= 1.0 + peak_daily_ret
            week.append(p)
        weeks.append(week)
    # dip week: Mon -4%, Tue -4%, Wed -4%, Thu +2%, Fri +6% (Friday weekly close intact)
    weeks.append([p * 0.96, p * 0.92, p * 0.88, p * 0.90, p * 0.95])
    for facs in (
        [0.93, 0.92, 0.91, 0.90, 0.89],
        [0.88, 0.87, 0.86, 0.85, 0.84],
        [0.83, 0.82, 0.81, 0.80, 0.79],
        [0.78, 0.77, 0.76, 0.75, 0.74],
    ):
        weeks.append([p * f for f in facs])
    return _bars_from_weekly_daily("2024-01-01", weeks)


def _scenario_cycle_stage4() -> list[dict[str, Any]]:
    """40 weeks steady decline -> weekly Weinstein Stage 4."""
    weeks: list[list[float]] = []
    p = 200.0
    for _ in range(40):
        week = []
        for _ in range(5):
            p *= 0.996
            week.append(p)
        weeks.append(week)
    return _bars_from_weekly_daily("2023-01-02", weeks)


def _scenario_cycle_stage2() -> list[dict[str, Any]]:
    """40 weeks steady rise -> weekly Weinstein Stage 2."""
    weeks: list[list[float]] = []
    p = 100.0
    for _ in range(40):
        week = []
        for _ in range(5):
            p *= 1.004
            week.append(p)
        weeks.append(week)
    return _bars_from_weekly_daily("2023-01-02", weeks)


def _scenario_cycle_walk_forward() -> list[dict[str, Any]]:
    """Stage 2 uptrend, decline, rebound above weekly MA20 while still below
    weekly MA30 with negative slope (Stage 4), then decline again."""
    weeks: list[list[float]] = []
    p = 100.0
    for n, r in ((40, 0.004), (15, -0.008), (6, 0.015), (12, -0.01)):
        for _ in range(n):
            week = []
            for _ in range(5):
                p *= 1.0 + r
                week.append(p)
            weeks.append(week)
    return _bars_from_weekly_daily("2023-01-02", weeks)


def _scenario_washout() -> list[dict[str, Any]]:
    """Weekly uptrend with a sharp intra-week daily dip in week 15 (Fri rebound),
    then a confirmed weekly MA10 breakdown in week 19 (Friday close)."""
    w = [0.005] * 7 + [0.02] * 5 + [0.0, 0.0, 0.0] + [0.0] + [0.01, 0.01, 0.01] + [-0.06]
    return _gen_weekly("2025-01-06", w, intra={15: [-0.045, -0.045, 0.005, 0.005, 0.085]})


def _scenario_hard_stop() -> list[dict[str, Any]]:
    """Flat weeks then a single -12% day: breaches the -10% hard-stop floor."""
    return _gen_weekly("2025-01-06", [0.0] * 11, intra={10: [-0.12, 0.0, 0.0, 0.0, 0.0]})


@pytest.fixture(scope="session")
def rules() -> dict[str, Any]:
    return mt.load_rules()


# ---------------------------------------------------------------------------
# 1. Rules config & parameter debt ledger
# ---------------------------------------------------------------------------


def test_rules_config_externalized_governance_and_ledger(rules: dict[str, Any]) -> None:
    assert rules["schema"] == "idea009.multi-timeframe-rules@0.1"
    assert rules["status"] == "PROPOSED"
    assert rules["authority"] is False
    assert rules["investment_value"] == "UNKNOWN"
    assert rules["param_status"] == "V1_CANDIDATE_UNCALIBRATED"
    assert rules["live_execution_blocked"] is True
    assert rules["broker_connected"] is False

    ma = rules["moving_averages"]
    assert ma["daily_ma_fast"] == 10
    assert ma["daily_ma_life"] == 20
    assert ma["daily_ma_long"] == 60
    assert ma["weekly_ma_guard"] == 10
    assert ma["weekly_ma_life"] == 20
    assert ma["weekly_ma_stage"] == 30
    assert ma["weekly_slope_lookback"] == 4
    assert ma["monthly_ma_guard"] == 10
    assert ma["monthly_ma_life"] == 20

    g = rules["guardrails"]
    assert g["upgrade_min_profit_cushion_pct"] == 0.15
    assert g["max_hard_stop_loss_pct"] == -0.10
    assert g["sector_rs_min_for_weekly"] == 60.0
    assert (
        g["anti_self_deception_message_cn"]
        == "禁止套牢或无安全垫时从日线短线临时切换长周期合理化死扛！"
    )
    assert "永不被周/月线取消" in g["hard_stop_message_cn"]

    ind = rules["industry_defaults"]
    for kw in ("银行", "公用事业", "国有大型银行", "股份制银行", "水电", "红利"):
        assert kw in ind["dividend_industries"]
    for kw in ("化工", "基础化工", "有色", "有色金属", "煤炭", "石油", "钢铁", "建材", "航运"):
        assert kw in ind["cycle_industries"]

    assert set(rules["profiles"].keys()) == {
        "TACTICAL_DAILY",
        "TREND_WEEKLY",
        "CYCLE_WEEKLY_MONTHLY",
        "DIVIDEND_MONTHLY",
    }
    assert "短线博弈" in rules["profiles"]["TACTICAL_DAILY"]["profile_cn"]
    assert "趋势主升" in rules["profiles"]["TREND_WEEKLY"]["profile_cn"]
    assert "周期资源" in rules["profiles"]["CYCLE_WEEKLY_MONTHLY"]["profile_cn"]
    assert "长线红利" in rules["profiles"]["DIVIDEND_MONTHLY"]["profile_cn"]
    assert "仅周五收盘确认" in rules["profiles"]["TREND_WEEKLY"]["exit_rule_cn"]

    assert "1% 单笔风险尺子" in rules["fixed_guardrail_note_cn"]
    assert "不篡改 IDEA-009 原日线主裁判" in rules["fixed_guardrail_note_cn"]

    ledger = rules["parameter_debt_ledger"]
    assert len(ledger) >= 12
    keys = {e["param_key"] for e in ledger}
    for required in (
        "daily_ma_life",
        "weekly_ma_guard",
        "weekly_ma_life",
        "weekly_ma_stage",
        "weekly_slope_lookback",
        "monthly_ma_guard",
        "monthly_ma_life",
        "upgrade_min_profit_cushion_pct",
        "max_hard_stop_loss_pct",
        "sector_rs_min_for_weekly",
    ):
        assert required in keys, required
    for e in ledger:
        assert e["status"] == "V1_CANDIDATE_UNCALIBRATED"
        assert e["param_cn"] and e["debt_reason_cn"] and e["planned_calibration_cn"]


# ---------------------------------------------------------------------------
# 2. Strictly causal weekly aggregation
# ---------------------------------------------------------------------------


def test_weekly_aggregation_strict_causal_wednesday_excludes_thu_fri(rules: dict[str, Any]) -> None:
    closes = [10.0 + 0.1 * i for i in range(60)]  # 12 weeks of weekdays
    bars = _make_weekday_bars("2026-01-05", closes)

    wed = next(b for b in bars if b["trade_date"] == "2026-02-11")
    fri = next(b for b in bars if b["trade_date"] == "2026-02-13")
    assert dt.date.fromisoformat(wed["trade_date"]).weekday() == 2
    assert dt.date.fromisoformat(fri["trade_date"]).weekday() == 4

    w_wed = mt.aggregate_weekly_bars_causal(bars, "2026-02-11", rules=rules)
    assert w_wed["as_of"] == "2026-02-11"
    assert w_wed["last_bar_confirmed"] is False
    assert w_wed["last_bar_status_cn"] == "本周未收盘（盘中暂态）"
    assert w_wed["confirm_basis"] == "NON_FRIDAY_INTRADAY_UNCONFIRMED"
    last_bar = w_wed["bars"][-1]
    assert last_bar["close"] == wed["close"]
    assert last_bar["last_trade_date"] == "2026-02-11"
    assert last_bar["trade_days"] == 3
    week_mon_tue_wed = [b for b in bars if "2026-02-09" <= b["trade_date"] <= "2026-02-11"]
    assert last_bar["high"] == max(b["high"] for b in week_mon_tue_wed)
    assert last_bar["low"] == min(b["low"] for b in week_mon_tue_wed)
    assert last_bar["open"] == week_mon_tue_wed[0]["open"]
    assert all(b["is_confirmed"] for b in w_wed["bars"][:-1])

    # Zero look-ahead: wildly mutate Thu/Fri (future) prices; as_of Wednesday result unchanged.
    mutated = [dict(b) for b in bars]
    for b in mutated:
        if b["trade_date"] > "2026-02-11":
            b["close"] = b["close"] * 50.0
            b["high"] = b["high"] * 50.0
            b["low"] = b["low"] * 0.1
            b["open"] = b["open"] * 50.0
    w_wed_mut = mt.aggregate_weekly_bars_causal(mutated, "2026-02-11", rules=rules)
    assert w_wed_mut["bars"] == w_wed["bars"]
    assert w_wed_mut["weekly_ma_guard"] == w_wed["weekly_ma_guard"]
    assert w_wed_mut["weinstein_stage"] == w_wed["weinstein_stage"]

    # Friday close confirms the week.
    w_fri = mt.aggregate_weekly_bars_causal(bars, "2026-02-13", rules=rules)
    assert w_fri["last_bar_confirmed"] is True
    assert w_fri["last_bar_status_cn"] == "本周已收盘确认"
    assert w_fri["confirm_basis"] == "FRIDAY_RULE"
    assert w_fri["bars"][-1]["close"] == fri["close"]
    assert w_fri["bars"][-1]["trade_days"] == 5
    assert w_fri["confirmed_count"] == w_wed["confirmed_count"] + 1

    # Explicit trading calendar proves Thursday is the week's last trading day (Fri holiday).
    cal = ["2026-02-12", "2026-02-16", "2026-02-17"]
    w_thu_cal = mt.aggregate_weekly_bars_causal(
        bars, "2026-02-12", trading_calendar=cal, rules=rules
    )
    assert w_thu_cal["last_bar_confirmed"] is True
    assert w_thu_cal["confirm_basis"] == "TRADING_CALENDAR_CONFIRMED_LAST_TRADING_DAY_OF_WEEK"
    w_thu = mt.aggregate_weekly_bars_causal(bars, "2026-02-12", rules=rules)
    assert w_thu["last_bar_confirmed"] is False
    assert w_thu["last_bar_status_cn"] == "本周未收盘（盘中暂态）"

    # Calendar with a later trading day in the same week keeps it unconfirmed.
    w_thu_cal2 = mt.aggregate_weekly_bars_causal(
        bars, "2026-02-12", trading_calendar=["2026-02-13", "2026-02-16"], rules=rules
    )
    assert w_thu_cal2["last_bar_confirmed"] is False
    assert w_thu_cal2["confirm_basis"] == "TRADING_CALENDAR_LATER_TRADING_DAY_IN_WEEK"


def test_weekly_aggregation_ohlcv_and_ma_uses_confirmed_bars_only(rules: dict[str, Any]) -> None:
    bars = _make_weekday_bars("2026-01-05", [10.0 + 0.5 * i for i in range(80)])  # 16 weeks
    w_fri = mt.aggregate_weekly_bars_causal(bars, "2026-03-13", rules=rules)  # Friday of week 10
    first = w_fri["bars"][0]
    week1 = [b for b in bars if b["trade_date"] <= first["last_trade_date"]]
    assert first["open"] == week1[0]["open"]
    assert first["high"] == max(b["high"] for b in week1)
    assert first["low"] == min(b["low"] for b in week1)
    assert first["close"] == week1[-1]["close"]
    assert first["volume"] == pytest.approx(sum(b["volume"] for b in week1))

    confirmed = [b["close"] for b in w_fri["bars"] if b["is_confirmed"]]
    assert len(confirmed) == 10
    assert w_fri["weekly_ma_guard"] == pytest.approx(round(sum(confirmed[-10:]) / 10, 4), abs=1e-3)
    assert w_fri["weekly_ma_life"] is None and w_fri["weekly_ma_stage"] is None
    assert w_fri["weinstein_stage"] == "INSUFFICIENT_WEEKLY_BARS"

    # Unconfirmed current-week bar must not leak into MA: spike the Wednesday close.
    w_wed = mt.aggregate_weekly_bars_causal(bars, "2026-03-18", rules=rules)  # Wednesday of week 11
    assert w_wed["confirmed_count"] == 10
    assert w_wed["last_bar_confirmed"] is False
    spiked = [dict(b) for b in bars]
    for b in spiked:
        if b["trade_date"] == "2026-03-18":
            b["close"] = 999.0
    w_wed_spike = mt.aggregate_weekly_bars_causal(spiked, "2026-03-18", rules=rules)
    assert w_wed["weekly_ma_guard"] is not None
    assert w_wed_spike["weekly_ma_guard"] == pytest.approx(w_wed["weekly_ma_guard"])
    assert w_wed_spike["current_price"] == 999.0
    assert w_wed_spike["last_bar_confirmed"] is False


# ---------------------------------------------------------------------------
# 3. Strictly causal monthly aggregation & insufficient samples
# ---------------------------------------------------------------------------


def test_monthly_aggregation_strict_causal_and_insufficient(rules: dict[str, Any]) -> None:
    closes = [100.0 + 0.5 * i for i in range(600)]  # covers 2025-01-02 .. ~2027-04
    bars = _make_weekday_bars("2025-01-02", closes)

    mid = "2026-06-15"
    m_mid = mt.aggregate_monthly_bars_causal(bars, mid, rules=rules)
    assert m_mid["last_bar_confirmed"] is False
    assert m_mid["last_bar_status_cn"] == "本月未收盘（月中暂态）"
    last_daily = [b for b in bars if b["trade_date"] <= mid][-1]
    assert m_mid["bars"][-1]["close"] == last_daily["close"]
    assert m_mid["bars"][-1]["last_trade_date"] == last_daily["trade_date"]

    # Zero look-ahead: mutate all later prices, as_of mid-month unchanged.
    mutated = [dict(b) for b in bars]
    for b in mutated:
        if b["trade_date"] > mid:
            b["close"] *= 10.0
            b["high"] *= 10.0
    m_mid_mut = mt.aggregate_monthly_bars_causal(mutated, mid, rules=rules)
    assert m_mid_mut["bars"] == m_mid["bars"]

    # Month-end last weekday (2026-06-30 is Tuesday) confirms.
    m_end = mt.aggregate_monthly_bars_causal(bars, "2026-06-30", rules=rules)
    assert m_end["last_bar_confirmed"] is True
    assert m_end["last_bar_status_cn"] == "本月已收盘确认"
    assert m_end["confirm_basis"] == "MONTH_LAST_WEEKDAY_APPROX"
    assert m_end["confirmed_count"] == m_mid["confirmed_count"] + 1

    # Trading calendar: 2026-06-29 confirmed when calendar proves next trading day is July.
    m_cal = mt.aggregate_monthly_bars_causal(
        bars, "2026-06-29", trading_calendar=["2026-06-29", "2026-07-01"], rules=rules
    )
    assert m_cal["last_bar_confirmed"] is True
    assert m_cal["confirm_basis"] == "TRADING_CALENDAR_CONFIRMED_LAST_TRADING_DAY_OF_MONTH"
    m_cal_later = mt.aggregate_monthly_bars_causal(
        bars, "2026-06-29", trading_calendar=["2026-06-30", "2026-07-01"], rules=rules
    )
    assert m_cal_later["last_bar_confirmed"] is False

    # Honest insufficient monthly sample labels.
    short_bars = [b for b in bars if b["trade_date"] <= "2025-06-30"]  # 6 months
    m_short = mt.aggregate_monthly_bars_causal(short_bars, "2025-06-30", rules=rules)
    assert m_short["confirmed_count"] == 6
    assert m_short["monthly_ma_status"] == "INSUFFICIENT_MONTHLY_BARS"
    assert m_short["monthly_ma_guard"] is None and m_short["monthly_ma_life"] is None
    assert m_short["monthly_ma10_available"] is False and m_short["monthly_ma20_available"] is False
    assert m_short["confirmed_breakdown_ma_guard"] is None
    assert "样本不足" in m_short["monthly_ma_status_cn"]

    thirteen = [b for b in bars if b["trade_date"] <= "2026-01-30"]  # 13 months
    m13 = mt.aggregate_monthly_bars_causal(thirteen, "2026-01-30", rules=rules)
    assert m13["confirmed_count"] == 13
    assert m13["monthly_ma_status"] == "INSUFFICIENT_MONTHLY_BARS"
    assert m13["monthly_ma_guard"] is not None and m13["monthly_ma_life"] is None
    assert m13["monthly_ma10_available"] is True and m13["monthly_ma20_available"] is False
    assert m13["confirmed_breakdown_ma_life"] is None

    twenty = [b for b in bars if b["trade_date"] <= "2026-08-31"]  # 20 months
    m20 = mt.aggregate_monthly_bars_causal(twenty, "2026-08-31", rules=rules)
    assert m20["confirmed_count"] == 20
    assert m20["monthly_ma_status"] == "OK"
    assert m20["monthly_ma_guard"] is not None and m20["monthly_ma_life"] is not None
    assert m20["confirmed_breakdown_ma_guard"] is not None
    assert m20["confirmed_breakdown_ma_life"] is not None


# ---------------------------------------------------------------------------
# 4. Weinstein weekly stage & sample sufficiency
# ---------------------------------------------------------------------------


def test_weinstein_stage_classification_and_insufficient_bars() -> None:
    # Stage 2: steady 60-week uptrend.
    b2 = _weekly_flat_daily([100.0 * (1.01**i) for i in range(60)])
    r2 = mt.aggregate_weekly_bars_causal(b2, b2[-1]["trade_date"])
    assert r2["weinstein_stage"] == "STAGE_2_ADVANCING"
    assert "主升" in r2["weinstein_stage_cn"]
    assert r2["weekly_ma_stage"] is not None and r2["stage_slope"] > 0

    # Stage 4: steady 60-week decline.
    b4 = _weekly_flat_daily([100.0 * (0.99**i) for i in range(60)])
    r4 = mt.aggregate_weekly_bars_causal(b4, b4[-1]["trade_date"])
    assert r4["weinstein_stage"] == "STAGE_4_DECLINING"
    assert "下跌" in r4["weinstein_stage_cn"]
    assert r4["stage_slope"] < 0

    # Stage 3: 50-week rise then 10-week plateau (above MA30, MA30 flat/rolling over).
    w3 = [100.0 * (1.01**i) for i in range(50)]
    w3 += [w3[-1] * 0.999 for _ in range(10)]
    b3 = _weekly_flat_daily(w3)
    r3 = mt.aggregate_weekly_bars_causal(b3, b3[-1]["trade_date"])
    assert r3["weinstein_stage"] == "STAGE_3_TOPPING"
    assert "筑顶" in r3["weinstein_stage_cn"]

    # Stage 1: 25-week decline + 5 flat weeks (30 confirmed weeks, flat MA30, below MA30).
    w1 = [100.0 * (0.99**i) for i in range(25)]
    w1 += [w1[-1]] * 5
    b1 = _weekly_flat_daily(w1)
    r1 = mt.aggregate_weekly_bars_causal(b1, b1[-1]["trade_date"])
    assert r1["confirmed_count"] == 30
    assert r1["stage_slope"] == 0.0
    assert r1["weinstein_stage"] == "STAGE_1_BASING"
    assert "筑底" in r1["weinstein_stage_cn"]

    # Insufficient: 29 weeks must honestly refuse to judge.
    b_short = _weekly_flat_daily([100.0 * (1.01**i) for i in range(29)])
    r_short = mt.aggregate_weekly_bars_causal(b_short, b_short[-1]["trade_date"])
    assert r_short["confirmed_count"] == 29
    assert r_short["weinstein_stage"] == "INSUFFICIENT_WEEKLY_BARS"
    assert "不足30周" in r_short["weinstein_stage_cn"]
    assert r_short["weekly_ma_stage"] is None
    assert r_short["stage_slope"] is None
    assert r_short["weekly_ma_status"] == "PARTIAL_WEEKLY_BARS"


def test_confirmed_period_tracker_matches_causal_aggregators(rules: dict[str, Any]) -> None:
    bars = _make_weekday_bars("2025-01-02", [100.0 + 0.4 * i for i in range(500)])
    dates = [mt._iso(b["trade_date"]) for b in bars]
    closes = [b["close"] for b in bars]
    wt = mt._ConfirmedPeriodTracker("W")
    mt_tracker = mt._ConfirmedPeriodTracker("M")
    samples = {30, 80, 150, 220, 333, len(bars) - 1}
    for i, (d, c) in enumerate(zip(dates, closes, strict=True)):
        wt.update(d, c)
        mt_tracker.update(d, c)
        if i in samples:
            as_of = d.isoformat()
            w = mt.aggregate_weekly_bars_causal(bars, as_of, rules=rules)
            assert wt.confirmed_closes == [b["close"] for b in w["bars"] if b["is_confirmed"]]
            if w["weekly_ma_guard"] is not None:
                assert wt.ma(10) == pytest.approx(w["weekly_ma_guard"], abs=1e-4)
            m = mt.aggregate_monthly_bars_causal(bars, as_of, rules=rules)
            assert mt_tracker.confirmed_closes == [
                b["close"] for b in m["bars"] if b["is_confirmed"]
            ]
            if m["monthly_ma_guard"] is not None:
                assert mt_tracker.ma(10) == pytest.approx(m["monthly_ma_guard"], abs=1e-4)


# ---------------------------------------------------------------------------
# 5. Four-profile dynamic horizon routing
# ---------------------------------------------------------------------------

ACTIVE_MACRO = {
    "fast_tradability": "ACTIVE",
    "fast_trend_bias": "BULL_BIAS",
    "fast_breakdown": "NONE",
}
DEFENSIVE_MACRO = {
    "fast_tradability": "DEFENSIVE",
    "fast_trend_bias": "BEAR_BIAS",
    "fast_breakdown": "CONFIRMED",
}
TREND_INPUTS: dict[str, Any] = dict(
    industry="半导体",
    asset_kind="STOCK",
    fundamental_grade="FUND_OK",
    industry_supply=None,
    macro=ACTIVE_MACRO,
    sector_rs_score=70.0,
    weekly_stage="STAGE_2_ADVANCING",
    weekly_above_ma10=True,
)


def test_route_dividend_and_cycle_by_industry(rules: dict[str, Any]) -> None:
    r_div = mt.route_horizon_profile(
        industry="国有大型银行",
        fundamental_grade="FUND_OK",
        weekly_stage="STAGE_4_DECLINING",
        macro=DEFENSIVE_MACRO,
        rules=rules,
    )
    assert r_div["industry_class"] == "DIVIDEND"
    assert r_div["natural_recommended_profile"] == "DIVIDEND_MONTHLY"
    assert r_div["effective_profile"] == "DIVIDEND_MONTHLY"
    assert any("规则1" in x for x in r_div["routing_reasons_cn"])
    assert r_div["anti_self_deception_alert"] is False
    assert r_div["hard_stop_red_alert"] is False
    assert r_div["fixed_guardrail_note_cn"] == mt.FIXED_GUARDRAIL_NOTE_CN

    # V1.1 improvement 2: strong-cycle stock in weekly Stage 4 decline is downgraded to daily.
    r_cyc = mt.route_horizon_profile(
        industry="基础化工",
        fundamental_grade="UNKNOWN",
        weekly_stage="STAGE_4_DECLINING",
        macro=DEFENSIVE_MACRO,
        rules=rules,
    )
    assert r_cyc["industry_class"] == "CYCLE"
    assert r_cyc["cycle_stage_gate_triggered"] is True
    assert r_cyc["natural_recommended_profile"] == "TACTICAL_DAILY"
    assert r_cyc["effective_profile"] == "TACTICAL_DAILY"
    assert "CYCLE_STAGE_GATE_STAGE4_DOWNGRADED" in r_cyc["guardrail_triggers"]
    assert any("规则2" in x for x in r_cyc["routing_reasons_cn"])
    assert any("V1.1 强周期股" in x for x in r_cyc["routing_reasons_cn"])

    # V1.0 reproduction via the flag: Stage 4 still routes CYCLE_WEEKLY_MONTHLY.
    r_cyc_v10 = mt.route_horizon_profile(
        industry="基础化工",
        fundamental_grade="UNKNOWN",
        weekly_stage="STAGE_4_DECLINING",
        macro=DEFENSIVE_MACRO,
        rules=rules,
        enable_v11_improvements=False,
    )
    assert r_cyc_v10["cycle_stage_gate_triggered"] is False
    assert r_cyc_v10["natural_recommended_profile"] == "CYCLE_WEEKLY_MONTHLY"
    assert r_cyc_v10["effective_profile"] == "CYCLE_WEEKLY_MONTHLY"

    # V1.1: weekly Stage 2 main uptrend keeps CYCLE_WEEKLY_MONTHLY.
    r_cyc_s2 = mt.route_horizon_profile(
        industry="基础化工",
        fundamental_grade="UNKNOWN",
        weekly_stage="STAGE_2_ADVANCING",
        weekly_above_ma10=True,
        macro=DEFENSIVE_MACRO,
        rules=rules,
    )
    assert r_cyc_s2["cycle_stage_gate_triggered"] is False
    assert r_cyc_s2["natural_recommended_profile"] == "CYCLE_WEEKLY_MONTHLY"
    assert r_cyc_s2["effective_profile"] == "CYCLE_WEEKLY_MONTHLY"

    # Individual stock override: non-listed industry falls to general.
    r_other = mt.route_horizon_profile(
        industry="国防军工",
        fundamental_grade="UNKNOWN",
        weekly_stage="STAGE_4_DECLINING",
        macro=DEFENSIVE_MACRO,
        rules=rules,
    )
    assert r_other["industry_class"] == "GENERAL"
    assert r_other["effective_profile"] == "TACTICAL_DAILY"

    # FUND_RISK dividend/cycle stocks lose the industry-priority rules.
    for ind in ("银行", "化工"):
        r_risk = mt.route_horizon_profile(
            industry=ind,
            fundamental_grade="FUND_RISK",
            weekly_stage="STAGE_4_DECLINING",
            macro=DEFENSIVE_MACRO,
            rules=rules,
        )
        assert r_risk["natural_recommended_profile"] == "TACTICAL_DAILY"
        assert r_risk["effective_profile"] == "TACTICAL_DAILY"
        assert any("已证伪" in x for x in r_risk["routing_reasons_cn"])


def test_route_trend_weekly_conditions_and_tactical_fallback(rules: dict[str, Any]) -> None:
    r_ok = mt.route_horizon_profile(**TREND_INPUTS, rules=rules)
    assert r_ok["natural_recommended_profile"] == "TREND_WEEKLY"
    assert r_ok["effective_profile"] == "TREND_WEEKLY"
    assert r_ok["primary_timeframe_cn"] == "周线"
    joined = "".join(r_ok["routing_reasons_cn"])
    for token in ("条件①", "条件②", "条件③", "规则3"):
        assert token in joined
    assert r_ok["anti_self_deception_alert"] is False
    for reason in r_ok["routing_reasons_cn"]:
        assert isinstance(reason, str) and reason
        assert re.search(r"[\u4e00-\u9fff]", reason)

    # Defensive macro can still allow weekly when sector RS >= 60.
    r_rs = mt.route_horizon_profile(
        **{**TREND_INPUTS, "macro": DEFENSIVE_MACRO, "sector_rs_score": 60.0}, rules=rules
    )
    assert r_rs["natural_recommended_profile"] == "TREND_WEEKLY"
    # ... but not below the 60 threshold.
    r_rs_low = mt.route_horizon_profile(
        **{**TREND_INPUTS, "macro": DEFENSIVE_MACRO, "sector_rs_score": 59.9}, rules=rules
    )
    assert r_rs_low["natural_recommended_profile"] == "TACTICAL_DAILY"
    assert any("条件①" in x for x in r_rs_low["routing_reasons_cn"])

    # Weekly stage must be Stage 2 and price must not be below weekly MA10.
    for patch in (
        {"weekly_stage": "STAGE_3_TOPPING"},
        {"weekly_stage": "STAGE_1_BASING"},
        {"weekly_stage": "INSUFFICIENT_WEEKLY_BARS"},
        {"weekly_above_ma10": False},
    ):
        r_bad = mt.route_horizon_profile(**{**TREND_INPUTS, **patch}, rules=rules)
        assert r_bad["natural_recommended_profile"] == "TACTICAL_DAILY"

    # FUND_WATCH without supply support -> tactical; with unconfirmed supply hook -> tactical.
    r_watch = mt.route_horizon_profile(
        industry="通信",
        fundamental_grade="FUND_WATCH",
        weekly_stage="STAGE_2_ADVANCING",
        weekly_above_ma10=True,
        macro=ACTIVE_MACRO,
        rules=rules,
    )
    assert r_watch["natural_recommended_profile"] == "TACTICAL_DAILY"
    assert any("条件②" in x for x in r_watch["routing_reasons_cn"])

    supply_unconfirmed = {
        "supply_stage": "SHORTAGE",
        "supply_exit_warn": False,
        "resonance_state": "LOGIC_INTACT_PULLBACK",
        "human_signed_off": False,
    }
    r_unconf = mt.route_horizon_profile(
        industry="通信",
        fundamental_grade="FUND_WATCH",
        industry_supply=supply_unconfirmed,
        weekly_stage="STAGE_2_ADVANCING",
        weekly_above_ma10=True,
        macro=ACTIVE_MACRO,
        rules=rules,
    )
    assert r_unconf["natural_recommended_profile"] == "TACTICAL_DAILY"
    assert any("未人工签认" in x for x in r_unconf["routing_reasons_cn"])

    supply_confirmed = {**supply_unconfirmed, "human_signed_off": True}
    r_conf = mt.route_horizon_profile(
        industry="通信",
        fundamental_grade="FUND_WATCH",
        industry_supply=supply_confirmed,
        weekly_stage="STAGE_2_ADVANCING",
        weekly_above_ma10=True,
        macro=ACTIVE_MACRO,
        rules=rules,
    )
    assert r_conf["natural_recommended_profile"] == "TREND_WEEKLY"

    # Short-term chaotic theme case -> tactical daily with full reasoning chain.
    r_tac = mt.route_horizon_profile(
        industry="计算机",
        fundamental_grade="UNKNOWN",
        weekly_stage="INSUFFICIENT_WEEKLY_BARS",
        macro=DEFENSIVE_MACRO,
        sector_rs_score=None,
        rules=rules,
    )
    assert r_tac["natural_recommended_profile"] == "TACTICAL_DAILY"
    assert r_tac["effective_profile"] == "TACTICAL_DAILY"
    joined = "".join(r_tac["routing_reasons_cn"])
    for token in ("规则4", "条件①", "条件②", "条件③"):
        assert token in joined
    assert r_tac["primary_timeframe_cn"] == "日线"


# ---------------------------------------------------------------------------
# 6. Anti-self-deception guardrails
# ---------------------------------------------------------------------------


def test_anti_self_deception_blocks_upgrade_while_losing_or_no_cushion(
    rules: dict[str, Any],
) -> None:
    r = mt.route_horizon_profile(
        **TREND_INPUTS,
        entry_locked_profile="TACTICAL_DAILY",
        current_pnl_pct=-0.08,
        rules=rules,
    )
    assert r["natural_recommended_profile"] == "TREND_WEEKLY"
    assert r["effective_profile"] == "TACTICAL_DAILY"
    assert r["anti_self_deception_alert"] is True
    assert (
        r["anti_self_deception_alert_cn"]
        == "禁止套牢或无安全垫时从日线短线临时切换长周期合理化死扛！"
    )
    assert r["upgraded_from_daily"] is False
    assert "UPGRADE_BLOCKED_INSUFFICIENT_CUSHION" in r["guardrail_triggers"]
    assert any("硬拦截" in x and "防自我欺骗护栏" in x for x in r["routing_reasons_cn"])

    # Cushion boundary: below +15% or None must be hard-blocked.
    for pnl in (-0.01, 0.0, 0.10, 0.149, None):
        rr = mt.route_horizon_profile(
            **TREND_INPUTS, entry_locked_profile="TACTICAL_DAILY", current_pnl_pct=pnl, rules=rules
        )
        assert rr["natural_recommended_profile"] == "TREND_WEEKLY"
        assert rr["effective_profile"] == "TACTICAL_DAILY"
        assert rr["anti_self_deception_alert"] is True
        assert rr["upgraded_from_daily"] is False


def test_anti_self_deception_allows_upgrade_with_cushion_and_weekly_stage2(
    rules: dict[str, Any],
) -> None:
    r = mt.route_horizon_profile(
        **TREND_INPUTS,
        entry_locked_profile="TACTICAL_DAILY",
        current_pnl_pct=0.20,
        rules=rules,
    )
    assert r["natural_recommended_profile"] == "TREND_WEEKLY"
    assert r["effective_profile"] == "TREND_WEEKLY"
    assert r["upgraded_from_daily"] is True
    assert r["anti_self_deception_alert"] is False
    assert r["anti_self_deception_alert_cn"] is None
    assert "UPGRADE_ALLOWED_WITH_CUSHION" in r["guardrail_triggers"]

    # Exactly at +15% cushion boundary: allowed.
    r_eq = mt.route_horizon_profile(
        **TREND_INPUTS, entry_locked_profile="TACTICAL_DAILY", current_pnl_pct=0.15, rules=rules
    )
    assert r_eq["effective_profile"] == "TREND_WEEKLY"
    assert r_eq["upgraded_from_daily"] is True

    # Cushion ok but weekly not Stage 2 -> stays daily, no red alert.
    rr = mt.route_horizon_profile(
        industry="银行",
        fundamental_grade="FUND_OK",
        weekly_stage="STAGE_4_DECLINING",
        macro=DEFENSIVE_MACRO,
        sector_rs_score=30.0,
        entry_locked_profile="TACTICAL_DAILY",
        current_pnl_pct=0.25,
        rules=rules,
    )
    assert rr["natural_recommended_profile"] == "DIVIDEND_MONTHLY"
    assert rr["effective_profile"] == "TACTICAL_DAILY"
    assert rr["upgraded_from_daily"] is False
    assert rr["anti_self_deception_alert"] is False
    assert "UPGRADE_DENIED_TREND_NOT_READY" in rr["guardrail_triggers"]


def test_manual_override_lengthening_blocked_when_losing(rules: dict[str, Any]) -> None:
    r = mt.route_horizon_profile(
        **TREND_INPUTS,
        entry_locked_profile="TACTICAL_DAILY",
        current_pnl_pct=-0.08,
        requested_override_profile="TREND_WEEKLY",
        rules=rules,
    )
    assert r["manual_override_requested_profile"] == "TREND_WEEKLY"
    assert r["manual_override_blocked"] is True
    assert r["manual_override_applied"] is False
    assert r["effective_profile"] == "TACTICAL_DAILY"
    assert r["anti_self_deception_alert"] is True
    assert any("手动请求" in x and "被拦截" in x for x in r["routing_reasons_cn"])

    # Explicit manual attempt from a tactical natural route to cycle while losing.
    r2 = mt.route_horizon_profile(
        industry="化工",
        fundamental_grade="FUND_RISK",
        weekly_stage="STAGE_4_DECLINING",
        macro=DEFENSIVE_MACRO,
        entry_locked_profile="TACTICAL_DAILY",
        current_pnl_pct=-0.03,
        requested_override_profile="CYCLE_WEEKLY_MONTHLY",
        rules=rules,
    )
    assert r2["manual_override_blocked"] is True
    assert r2["effective_profile"] == "TACTICAL_DAILY"
    assert r2["anti_self_deception_alert"] is True

    # No silent pass even when requested profile equals the blocked natural upgrade target.
    r3 = mt.route_horizon_profile(
        industry="半导体",
        fundamental_grade="FUND_OK",
        weekly_stage="STAGE_2_ADVANCING",
        weekly_above_ma10=True,
        macro=ACTIVE_MACRO,
        entry_locked_profile="TACTICAL_DAILY",
        current_pnl_pct=-0.02,
        requested_override_profile="TREND_WEEKLY",
        rules=rules,
    )
    assert r3["effective_profile"] == "TACTICAL_DAILY"
    assert r3["anti_self_deception_alert"] is True


def test_manual_override_allowed_with_non_loss_and_cushion(rules: dict[str, Any]) -> None:
    r = mt.route_horizon_profile(
        **TREND_INPUTS,
        entry_locked_profile="TACTICAL_DAILY",
        current_pnl_pct=0.20,
        requested_override_profile="TREND_WEEKLY",
        rules=rules,
    )
    assert r["manual_override_applied"] is True
    assert r["manual_override_blocked"] is False
    assert r["effective_profile"] == "TREND_WEEKLY"
    assert r["anti_self_deception_alert"] is False


# ---------------------------------------------------------------------------
# 7. Hard-stop floor never cancelled by weekly/monthly horizons
# ---------------------------------------------------------------------------


def test_hard_stop_floor_never_cancelled_by_weekly_or_monthly(rules: dict[str, Any]) -> None:
    # Unset stop and floating loss -10.00% (at floor) under DIVIDEND_MONTHLY:
    # profile stays monthly but hard-stop red alert fires.
    r = mt.route_horizon_profile(
        industry="银行",
        fundamental_grade="FUND_OK",
        weekly_stage="STAGE_2_ADVANCING",
        weekly_above_ma10=True,
        macro=ACTIVE_MACRO,
        current_pnl_pct=-0.10,
        rules=rules,
    )
    assert r["effective_profile"] == "DIVIDEND_MONTHLY"
    assert r["hard_stop_red_alert"] is True
    assert r["hard_stop_basis"] == "UNSET_STOP_LOSS_EXCEEDED_FLOOR"
    assert r["hard_stop_red_alert_cn"] == mt.HARD_STOP_ALERT_CN
    assert "永不被周/月线取消" in r["hard_stop_red_alert_cn"]
    assert "HARD_STOP_RED_ALERT" in r["guardrail_triggers"]

    # -12% with the strongest weekly trend conditions still fires.
    r2 = mt.route_horizon_profile(
        **TREND_INPUTS,
        entry_locked_profile="TACTICAL_DAILY",
        current_pnl_pct=-0.12,
        rules=rules,
    )
    assert r2["hard_stop_red_alert"] is True
    assert r2["hard_stop_basis"] == "UNSET_STOP_LOSS_EXCEEDED_FLOOR"

    # Just above the floor (-9.9%): no alert.
    r3 = mt.route_horizon_profile(
        industry="银行", fundamental_grade="FUND_OK", current_pnl_pct=-0.099, rules=rules
    )
    assert r3["hard_stop_red_alert"] is False
    assert r3["hard_stop_red_alert_cn"] is None
    assert r3["hard_stop_basis"] is None

    # Locked stop hit even while in floating profit.
    r4 = mt.route_horizon_profile(
        industry="银行",
        fundamental_grade="FUND_OK",
        weekly_stage="STAGE_2_ADVANCING",
        macro=ACTIVE_MACRO,
        current_pnl_pct=0.05,
        locked_stop_price=20.0,
        current_price=19.9,
        rules=rules,
    )
    assert r4["effective_profile"] == "DIVIDEND_MONTHLY"
    assert r4["hard_stop_red_alert"] is True
    assert r4["hard_stop_basis"] == "LOCKED_STOP_TRIGGERED"

    # Explicit hard_stop_triggered flag.
    r5 = mt.route_horizon_profile(
        industry="银行", fundamental_grade="FUND_OK", hard_stop_triggered=True, rules=rules
    )
    assert r5["hard_stop_red_alert"] is True
    assert r5["hard_stop_basis"] == "LOCKED_STOP_TRIGGERED"

    # Locked stop set and not hit -> unset-stop floor clause does not apply.
    r6 = mt.route_horizon_profile(
        industry="银行",
        fundamental_grade="FUND_OK",
        current_pnl_pct=-0.15,
        locked_stop_price=15.0,
        current_price=16.0,
        rules=rules,
    )
    assert r6["hard_stop_red_alert"] is False


# ---------------------------------------------------------------------------
# 8. Timeframe stance diagnosis
# ---------------------------------------------------------------------------


def test_daily_signal_and_divergence_diagnostics() -> None:
    bars = _scenario_washout()

    # 2025-04-22 (Tuesday): 2nd consecutive close below daily MA20, but weekly intact & unconfirmed.
    st_tr = mt.evaluate_timeframe_stance(bars, "2025-04-22", "TREND_WEEKLY")
    ds = st_tr["daily_signal"]
    assert ds["daily_breakdown_confirmed"] is True
    assert ds["below_ma20_today"] is True
    assert ds["below_ma20_consecutive_days"] >= 2
    assert "日线跌破MA20" in ds["status_cn"]
    assert st_tr["weekly_signal"]["confirmed_breakdown_ma_guard"] is False
    assert st_tr["weekly_signal"]["last_bar_status_cn"] == "本周未收盘（盘中暂态）"
    assert st_tr["divergence_status"] == "DAILY_BREAK_WEEKLY_INTACT"
    assert st_tr["weekly_daily_divergence"] is True
    assert "洗盘预警" in st_tr["divergence_status_cn"]
    assert "勿轻易被日线洗出" in st_tr["action_guidance_cn"]
    assert "周MA10" in st_tr["action_guidance_cn"]
    assert st_tr["monthly_signal"]["last_bar_status_cn"] == "本月未收盘（月中暂态）"
    assert st_tr["monthly_signal"]["monthly_ma_status"] == "INSUFFICIENT_MONTHLY_BARS"
    assert st_tr["guardrail_note_cn"] == mt.FIXED_GUARDRAIL_NOTE_CN
    assert "不篡改 IDEA-009 原日线主裁判" in st_tr["guardrail_note_cn"]

    # Same data under TACTICAL_DAILY: strict daily discipline, fast exit guidance.
    st_tac = mt.evaluate_timeframe_stance(bars, "2025-04-22", "TACTICAL_DAILY")
    assert st_tac["divergence_status"] == "TACTICAL_DAILY_BREAKDOWN"
    assert "严格执行日线纪律快跑" in st_tac["divergence_status_cn"]
    assert "日线主视角破位" in st_tac["divergence_status_cn"]
    assert st_tac["weekly_daily_divergence"] is False

    # Cycle / dividend profile: daily break with weekly & monthly intact.
    st_cyc = mt.evaluate_timeframe_stance(bars, "2025-04-22", "CYCLE_WEEKLY_MONTHLY")
    assert st_cyc["divergence_status"] == "DAILY_BREAK_WEEKLY_MONTHLY_INTACT"
    assert "周/月线完好" in st_cyc["divergence_status_cn"]
    assert "周MA20" in st_cyc["action_guidance_cn"] and "月MA10" in st_cyc["action_guidance_cn"]

    # Friday 2025-05-23: confirmed weekly close below weekly MA10 -> major breakdown.
    st_brk = mt.evaluate_timeframe_stance(bars, "2025-05-23", "TREND_WEEKLY")
    assert st_brk["weekly_signal"]["last_bar_confirmed"] is True
    assert st_brk["weekly_signal"]["last_bar_status_cn"] == "本周已收盘确认"
    assert st_brk["weekly_signal"]["confirmed_breakdown_ma_guard"] is True
    assert st_brk["divergence_status"] == "MAJOR_TIMEFRAME_BREAKDOWN"
    assert "大级别趋势终结" in st_brk["divergence_status_cn"]
    assert st_brk["weekly_daily_divergence"] is False

    # Uptrend: all aligned intact.
    st_ok = mt.evaluate_timeframe_stance(bars, "2025-02-07", "TREND_WEEKLY")
    assert st_ok["divergence_status"] == "ALL_ALIGNED_INTACT"
    assert st_ok["daily_signal"]["daily_breakdown_confirmed"] is False

    # Single-day daily dip (no 2-day confirmation) -> warning, not confirmed breakdown.
    st_warn = mt.evaluate_timeframe_stance(bars, "2025-04-21", "TACTICAL_DAILY")
    assert st_warn["daily_signal"]["daily_breakdown_confirmed"] is False
    assert st_warn["divergence_status"] == "TACTICAL_DAILY_SINGLE_DAY_WARNING"


# ---------------------------------------------------------------------------
# 9. Exit simulator: determinism, causality, washout vs hard stop
# ---------------------------------------------------------------------------


def test_exit_simulator_washout_scenario_and_determinism(rules: dict[str, Any]) -> None:
    bars = _scenario_washout()
    entry = bars[0]["trade_date"]

    # V1.0 behaviour is reproduced exactly by disabling V1.1 improvements.
    sim1 = mt.simulate_daily_vs_adaptive_exit(
        bars, entry, "TREND_WEEKLY", rules=rules, enable_v11_improvements=False
    )
    sim2 = mt.simulate_daily_vs_adaptive_exit(
        bars, entry, "TREND_WEEKLY", rules=rules, enable_v11_improvements=False
    )
    assert sim1 == sim2  # deterministic

    a, b = sim1["baseline_daily"], sim1["adaptive"]
    assert a["exit_date"] == "2025-04-22"
    assert a["exit_reason"] == "DAILY_MA20_2DAY"
    assert a["exit_reason_cn"] == "日线收盘跌破MA20连续2日确认"
    assert b["exit_date"] == "2025-05-23"
    assert b["exit_reason"] == "WEEKLY_MA10_CONFIRMED"
    assert b["exit_reason_cn"] == "周五收盘确认跌破周MA10"
    assert b["half_trim_triggered"] is False
    assert b["holding_trading_days"] > a["holding_trading_days"]
    assert b["daily_below_ma20_warning_episodes"] >= 1
    assert b["daily_below_ma20_warning_days"] >= 2
    cmp_ = sim1["comparison"]
    assert cmp_["same_exit"] is False
    assert cmp_["adaptive_held_longer"] is True
    assert cmp_["holding_days_diff"] == b["holding_trading_days"] - a["holding_trading_days"]
    assert cmp_["exit_return_diff_pct"] == round(b["exit_return_pct"] - a["exit_return_pct"], 2)
    assert "晚" in cmp_["verdict_cn"] and "多周期尺子" in cmp_["verdict_cn"]
    # first exit (pure daily) leaves money on the table: later 20d/60d max close above exit
    assert a["post_exit_20d_max_gain_pct"] is not None
    assert a["post_exit_60d_max_gain_pct"] is not None
    assert a["post_exit_60d_max_gain_pct"] > 0
    assert a["max_drawdown_during_hold_pct"] <= 0
    assert b["max_drawdown_during_hold_pct"] <= 0
    assert sim1["guardrail_note_cn"] == mt.FIXED_GUARDRAIL_NOTE_CN

    # Same profile as tactical daily: adaptive == baseline exactly.
    sim_tac = mt.simulate_daily_vs_adaptive_exit(bars, entry, "TACTICAL_DAILY", rules=rules)
    assert sim_tac["comparison"]["same_exit"] is True
    assert sim_tac["comparison"]["exit_return_diff_pct"] == 0.0
    assert sim_tac["baseline_daily"]["exit_date"] == sim_tac["adaptive"]["exit_date"]

    # Strict causality: truncating at the early exit date must not leak the later weekly exit.
    early = mt.simulate_daily_vs_adaptive_exit(
        bars, entry, "TREND_WEEKLY", rules=rules, as_of="2025-04-22", enable_v11_improvements=False
    )
    assert early["baseline_daily"]["exit_date"] == "2025-04-22"
    assert early["baseline_daily"]["exit_reason"] == "DAILY_MA20_2DAY"
    assert early["adaptive"]["exit_reason"] == "WINDOW_END_STILL_HELD"
    assert early["adaptive"]["exit_date"] == "2025-04-22"
    # Mutating data after 2025-04-22 must not change results as of 2025-04-22.
    mutated = [dict(x) for x in bars]
    for x in mutated:
        if x["trade_date"] > "2025-04-22":
            x["close"] = x["close"] * 0.2
    early_mut = mt.simulate_daily_vs_adaptive_exit(
        mutated,
        entry,
        "TREND_WEEKLY",
        rules=rules,
        as_of="2025-04-22",
        enable_v11_improvements=False,
    )
    assert early_mut["baseline_daily"] == early["baseline_daily"]
    assert early_mut["adaptive"] == early["adaptive"]


def test_exit_simulator_hard_stop_floor_never_waived_by_any_profile(rules: dict[str, Any]) -> None:
    bars = _scenario_hard_stop()
    entry = bars[0]["trade_date"]
    for prof in ("TACTICAL_DAILY", "TREND_WEEKLY", "CYCLE_WEEKLY_MONTHLY", "DIVIDEND_MONTHLY"):
        sim = mt.simulate_daily_vs_adaptive_exit(bars, entry, prof, rules=rules)
        assert sim["baseline_daily"]["exit_reason"] == "HARD_STOP_FLOOR"
        assert sim["adaptive"]["exit_reason"] == "HARD_STOP_FLOOR"
        assert sim["baseline_daily"]["exit_return_pct"] <= -10.0
        assert sim["adaptive"]["exit_return_pct"] <= -10.0
        assert sim["adaptive"]["exit_date"] == sim["baseline_daily"]["exit_date"]
        assert sim["comparison"]["same_exit"] is True
        assert sim["adaptive"]["hard_stop_price"] == pytest.approx(90.0, abs=0.05)


def test_walk_forward_simulator_deterministic_and_tactical_equivalent(
    rules: dict[str, Any],
) -> None:
    bars = _scenario_washout()
    w1 = mt.simulate_daily_vs_adaptive_walk_forward(bars, "TREND_WEEKLY", rules=rules)
    w2 = mt.simulate_daily_vs_adaptive_walk_forward(bars, "TREND_WEEKLY", rules=rules)
    assert w1 == w2
    assert w1["adaptive"]["trade_count"] >= 1
    assert w1["adaptive"]["trade_count"] <= w1["baseline_daily"]["trade_count"]
    assert w1["adaptive"]["compound_return_pct"] is not None
    assert "reentry_rule_cn" in w1 and w1["reentry_rule_cn"]
    for t in w1["adaptive"]["trades"]:
        for k in (
            "entry_date",
            "exit_date",
            "holding_trading_days",
            "return_pct",
            "exit_reason_cn",
        ):
            assert k in t

    wt = mt.simulate_daily_vs_adaptive_walk_forward(bars, "TACTICAL_DAILY", rules=rules)
    assert wt["baseline_daily"] == wt["adaptive"]
    assert wt["comparison"]["compound_return_diff_pct"] == 0.0
    assert "未发生慢跑" in wt["comparison"]["verdict_cn"]

    # Hard-stop floor also respected across rolling waves.
    wh = mt.simulate_daily_vs_adaptive_walk_forward(
        _scenario_hard_stop(), "TREND_WEEKLY", rules=rules
    )
    assert wh["adaptive"]["hard_stop_count"] >= 1
    assert wh["baseline_daily"]["hard_stop_count"] >= 1


# ---------------------------------------------------------------------------
# 9b. V1.1 improvements: high-gain half trim + cycle stage/supply gate
# ---------------------------------------------------------------------------


def test_v11_rules_blocks_externalized_and_ledger(rules: dict[str, Any]) -> None:
    hg = rules["high_gain_split_exit"]
    assert hg["enabled"] is True
    assert hg["applies_to_profiles"] == ["TREND_WEEKLY"]
    assert hg["min_peak_profit_pct"] == 0.25
    assert hg["half_trim_ratio"] == 0.50
    assert hg["daily_confirm_days"] == 2
    assert hg["high_bias_ma20_threshold"] == 0.15
    assert "半仓" in hg["description_cn"]

    cg = rules["cycle_stage_gate"]
    assert cg["enabled"] is True
    assert cg["block_on_weekly_stage4"] is True
    assert cg["block_on_supply_exit_warn"] is True
    assert cg["target_profile"] == "CYCLE_WEEKLY_MONTHLY"
    assert cg["fallback_profile"] == "TACTICAL_DAILY"

    ledger_keys = {e["param_key"] for e in rules["parameter_debt_ledger"]}
    for required in (
        "high_gain_split_exit.enabled",
        "high_gain_split_exit.min_peak_profit_pct",
        "high_gain_split_exit.high_bias_ma20_threshold",
        "high_gain_split_exit.half_trim_ratio",
        "high_gain_split_exit.daily_confirm_days",
        "cycle_stage_gate.enabled",
        "cycle_stage_gate.block_on_weekly_stage4",
        "cycle_stage_gate.block_on_supply_exit_warn",
    ):
        assert required in ledger_keys, required


def test_v11_high_gain_split_exit_weighted_return_and_low_gain_no_trigger(
    rules: dict[str, Any],
) -> None:
    bars = _scenario_high_gain_split(0.012)
    entry_idx = 14 * 5
    entry = bars[entry_idx]["trade_date"]
    sim_b0 = mt.simulate_daily_vs_adaptive_exit(
        bars, entry, "TREND_WEEKLY", rules=rules, enable_v11_improvements=False
    )
    sim_b1 = mt.simulate_daily_vs_adaptive_exit(
        bars, entry, "TREND_WEEKLY", rules=rules, enable_v11_improvements=True
    )
    b0, b1 = sim_b0["adaptive"], sim_b1["adaptive"]

    assert b0["half_trim_triggered"] is False
    assert b1["half_trim_triggered"] is True
    assert b1["half_trim_date"] == "2024-05-16"
    assert b1["exit_date"] == b0["exit_date"] == "2024-05-31"
    assert b1["exit_reason"] == "WEEKLY_MA10_CONFIRMED"
    assert "半仓" in b1["exit_reason_cn"]
    assert b1["half_trim_ratio"] == 0.5
    assert b1["peak_profit_at_half_trim_pct"] >= 25.0

    # Exact weighted total return: 0.5 * half_trim_ret + 0.5 * remaining_ret.
    closes = [b["close"] for b in bars]
    dates = [b["trade_date"] for b in bars]
    ti = dates.index(b1["half_trim_date"])
    ei = dates.index(b1["exit_date"])
    entry_close = closes[entry_idx]
    trim_close = closes[ti]
    exit_close = closes[ei]
    expected_ret = (0.5 * trim_close + 0.5 * exit_close) / entry_close - 1.0
    assert b1["exit_return_pct"] == round(expected_ret * 100.0, 2)
    assert b1["half_trim_price"] == round(trim_close, 4)
    assert b1["half_trim_return_pct"] == round((trim_close / entry_close - 1.0) * 100.0, 2)
    assert b1["remaining_half_return_pct"] == round((exit_close / entry_close - 1.0) * 100.0, 2)
    assert (
        abs(
            b1["exit_return_pct"]
            - round(0.5 * b1["half_trim_return_pct"] + 0.5 * b1["remaining_half_return_pct"], 2)
        )
        <= 0.02
    )
    assert b1["exit_return_pct"] > b0["exit_return_pct"]

    # Exact equity-curve max drawdown (50% position + 50% cash after trim).
    eq_peak = 0.0
    max_dd = 0.0
    trim_unit = 0.5 * (trim_close / entry_close)
    for k in range(entry_idx, ei + 1):
        eq = closes[k] / entry_close if k < ti else trim_unit + 0.5 * (closes[k] / entry_close)
        if eq > eq_peak:
            eq_peak = eq
        dd = eq / eq_peak - 1.0 if eq_peak > 0 else 0.0
        if dd < max_dd:
            max_dd = dd
    assert b1["max_drawdown_during_hold_pct"] == round(max_dd * 100.0, 2)
    assert b1["max_drawdown_during_hold_pct"] > b0["max_drawdown_during_hold_pct"]
    assert "50% 现金" in b1["max_drawdown_basis_cn"]

    # Low gain (~+10% peak, no high bias): half trim must NOT trigger; B1 == B0.
    low_bars = _scenario_high_gain_split(0.004)
    low_entry = low_bars[entry_idx]["trade_date"]
    low_b0 = mt.simulate_daily_vs_adaptive_exit(
        low_bars, low_entry, "TREND_WEEKLY", rules=rules, enable_v11_improvements=False
    )["adaptive"]
    low_b1 = mt.simulate_daily_vs_adaptive_exit(
        low_bars, low_entry, "TREND_WEEKLY", rules=rules, enable_v11_improvements=True
    )["adaptive"]
    assert low_b1["half_trim_triggered"] is False
    assert low_b1["half_trim_date"] is None
    for key in ("exit_date", "exit_reason", "exit_return_pct", "max_drawdown_during_hold_pct"):
        assert low_b1[key] == low_b0[key], key


def test_v11_high_gain_split_exit_strict_causality(rules: dict[str, Any]) -> None:
    bars = _scenario_high_gain_split(0.012)
    entry_idx = 14 * 5
    entry = bars[entry_idx]["trade_date"]
    sim = mt.simulate_daily_vs_adaptive_exit(
        bars, entry, "TREND_WEEKLY", rules=rules, enable_v11_improvements=True
    )
    assert sim["adaptive"]["half_trim_date"] == "2024-05-16"

    # Truncated at the trigger day: half trim decided from <= t data only.
    early = mt.simulate_daily_vs_adaptive_exit(
        bars, entry, "TREND_WEEKLY", rules=rules, as_of="2024-05-16", enable_v11_improvements=True
    )
    assert early["adaptive"]["half_trim_triggered"] is True
    assert early["adaptive"]["half_trim_date"] == "2024-05-16"
    assert early["adaptive"]["exit_reason"] == "WINDOW_END_STILL_HELD"
    assert early["baseline_daily"]["exit_reason"] == "DAILY_MA20_2DAY"

    # Mutating every bar after 2024-05-16 must not change the as-of result.
    mutated = [dict(x) for x in bars]
    for x in mutated:
        if x["trade_date"] > "2024-05-16":
            x["close"] = x["close"] * 5.0
    early_mut = mt.simulate_daily_vs_adaptive_exit(
        mutated,
        entry,
        "TREND_WEEKLY",
        rules=rules,
        as_of="2024-05-16",
        enable_v11_improvements=True,
    )
    assert early_mut["adaptive"] == early["adaptive"]
    assert early_mut["baseline_daily"] == early["baseline_daily"]

    # Future-peak trap: at the first 2-day daily breakdown the peak profit so far
    # is only ~+10% (< +25%) and recent bias is negative; a huge future rally
    # arrives later.  A future-peeking implementation would trim at the dip;
    # strict causality must not.
    weeks: list[list[float]] = []
    p = 100.0
    for _ in range(14):
        week = []
        for _ in range(5):
            p *= 1.001
            week.append(p)
        weeks.append(week)
    for _ in range(5):
        week = []
        for _ in range(5):
            p *= 1.004
            week.append(p)
        weeks.append(week)
    weeks.append([p * 0.97, p * 0.94, p * 0.92, p * 0.93, p * 0.96])  # 2-day daily break
    for _ in range(3):
        week = []
        for _ in range(5):
            p *= 1.08
            week.append(p)
        weeks.append(week)
    for facs in ([0.85, 0.84, 0.83, 0.82, 0.81], [0.80, 0.79, 0.78, 0.77, 0.76]):
        weeks.append([p * f for f in facs])
    trap_bars = _bars_from_weekly_daily("2024-01-01", weeks)
    trap_entry = trap_bars[entry_idx]["trade_date"]
    trap = mt.simulate_daily_vs_adaptive_exit(
        trap_bars, trap_entry, "TREND_WEEKLY", rules=rules, enable_v11_improvements=True
    )
    assert trap["baseline_daily"]["exit_reason"] == "DAILY_MA20_2DAY"
    assert trap["baseline_daily"]["exit_date"] == "2024-05-15"
    assert trap["adaptive"]["half_trim_triggered"] is False
    trap_early = mt.simulate_daily_vs_adaptive_exit(
        trap_bars,
        trap_entry,
        "TREND_WEEKLY",
        rules=rules,
        as_of="2024-05-15",
        enable_v11_improvements=True,
    )
    assert trap_early["adaptive"]["half_trim_triggered"] is False
    assert trap_early["adaptive"]["exit_reason"] == "WINDOW_END_STILL_HELD"


def test_v11_cycle_stage_gate_routing_and_single_exit(rules: dict[str, Any]) -> None:
    # Route: Stage 4 decline -> downgrade; Stage 2 uptrend -> keep cycle profile.
    r_s4 = mt.route_horizon_profile(
        industry="化工",
        fundamental_grade="UNKNOWN",
        weekly_stage="STAGE_4_DECLINING",
        macro=DEFENSIVE_MACRO,
        rules=rules,
    )
    assert r_s4["cycle_stage_gate_triggered"] is True
    assert r_s4["natural_recommended_profile"] == "TACTICAL_DAILY"
    assert r_s4["effective_profile"] == "TACTICAL_DAILY"
    assert "CYCLE_STAGE_GATE_STAGE4_DOWNGRADED" in r_s4["guardrail_triggers"]
    assert any("强周期股周线/产业撤退窗门禁触发" in x for x in r_s4["routing_reasons_cn"])

    r_s2 = mt.route_horizon_profile(
        industry="化工",
        fundamental_grade="UNKNOWN",
        weekly_stage="STAGE_2_ADVANCING",
        weekly_above_ma10=True,
        macro=ACTIVE_MACRO,
        rules=rules,
    )
    assert r_s2["cycle_stage_gate_triggered"] is False
    assert r_s2["natural_recommended_profile"] == "CYCLE_WEEKLY_MONTHLY"
    assert r_s2["effective_profile"] == "CYCLE_WEEKLY_MONTHLY"

    # Route: close < weekly MA20 with weekly MA30 slope <= 0 also downgrades.
    r_slope = mt.route_horizon_profile(
        industry="化工",
        fundamental_grade="UNKNOWN",
        weekly_stage="STAGE_1_BASING",
        weekly_close_below_ma20=True,
        weekly_ma30_slope=-0.01,
        macro=ACTIVE_MACRO,
        rules=rules,
    )
    assert r_slope["cycle_stage_gate_triggered"] is True
    assert r_slope["natural_recommended_profile"] == "TACTICAL_DAILY"
    assert "CYCLE_STAGE_GATE_BELOW_MA20_SLOPE_DOWN_DOWNGRADED" in r_slope["guardrail_triggers"]
    r_slope_ok = mt.route_horizon_profile(
        industry="化工",
        fundamental_grade="UNKNOWN",
        weekly_stage="STAGE_1_BASING",
        weekly_close_below_ma20=True,
        weekly_ma30_slope=0.01,
        macro=ACTIVE_MACRO,
        rules=rules,
    )
    assert r_slope_ok["cycle_stage_gate_triggered"] is False
    assert r_slope_ok["natural_recommended_profile"] == "CYCLE_WEEKLY_MONTHLY"

    # V1.0 flag reproduces old routing even in Stage 4.
    r_v10 = mt.route_horizon_profile(
        industry="化工",
        fundamental_grade="UNKNOWN",
        weekly_stage="STAGE_4_DECLINING",
        macro=DEFENSIVE_MACRO,
        rules=rules,
        enable_v11_improvements=False,
    )
    assert r_v10["cycle_stage_gate_triggered"] is False
    assert r_v10["effective_profile"] == "CYCLE_WEEKLY_MONTHLY"

    # Single-exit simulator: Stage 4 entry downgrades adaptive to daily (== baseline A).
    bars_s4 = _scenario_cycle_stage4()
    entry_s4 = bars_s4[38 * 5]["trade_date"]
    w_s4 = mt.aggregate_weekly_bars_causal(bars_s4, entry_s4, rules=rules)
    assert w_s4["weinstein_stage"] == "STAGE_4_DECLINING"
    sim_v11 = mt.simulate_daily_vs_adaptive_exit(
        bars_s4, entry_s4, "CYCLE_WEEKLY_MONTHLY", rules=rules, enable_v11_improvements=True
    )
    assert sim_v11["cycle_stage_gate_triggered"] is True
    assert sim_v11["effective_adaptive_profile"] == "TACTICAL_DAILY"
    assert sim_v11["adaptive"]["profile"] == "TACTICAL_DAILY"
    assert sim_v11["comparison"]["same_exit"] is True
    assert "CYCLE_STAGE_GATE_STAGE4_DOWNGRADED" in sim_v11["cycle_stage_gate_triggers"]
    assert "V1.1 强周期股门禁触发" in sim_v11["comparison"]["verdict_cn"]

    sim_v10 = mt.simulate_daily_vs_adaptive_exit(
        bars_s4, entry_s4, "CYCLE_WEEKLY_MONTHLY", rules=rules, enable_v11_improvements=False
    )
    assert sim_v10["cycle_stage_gate_triggered"] is False
    assert sim_v10["effective_adaptive_profile"] == "CYCLE_WEEKLY_MONTHLY"
    assert sim_v10["adaptive"]["profile"] == "CYCLE_WEEKLY_MONTHLY"
    assert sim_v10["comparison"]["same_exit"] is False
    assert sim_v10["adaptive"]["exit_return_pct"] != sim_v11["adaptive"]["exit_return_pct"]

    # Stage 2 main uptrend keeps CYCLE_WEEKLY_MONTHLY.
    bars_s2 = _scenario_cycle_stage2()
    entry_s2 = bars_s2[38 * 5]["trade_date"]
    w_s2 = mt.aggregate_weekly_bars_causal(bars_s2, entry_s2, rules=rules)
    assert w_s2["weinstein_stage"] == "STAGE_2_ADVANCING"
    sim_s2 = mt.simulate_daily_vs_adaptive_exit(
        bars_s2, entry_s2, "CYCLE_WEEKLY_MONTHLY", rules=rules, enable_v11_improvements=True
    )
    assert sim_s2["cycle_stage_gate_triggered"] is False
    assert sim_s2["effective_adaptive_profile"] == "CYCLE_WEEKLY_MONTHLY"
    assert sim_s2["adaptive"]["profile"] == "CYCLE_WEEKLY_MONTHLY"


def test_v11_cycle_stage_gate_supply_exit_warn_signed_only(rules: dict[str, Any]) -> None:
    signed_warn = {
        "supply_stage": "SHORTAGE",
        "supply_exit_warn": True,
        "resonance_state": "LOGIC_INTACT_PULLBACK",
        "human_signed_off": True,
    }
    r_warn = mt.route_horizon_profile(
        industry="化工",
        fundamental_grade="UNKNOWN",
        industry_supply=signed_warn,
        weekly_stage="STAGE_2_ADVANCING",
        weekly_above_ma10=True,
        macro=ACTIVE_MACRO,
        rules=rules,
    )
    assert r_warn["cycle_stage_gate_triggered"] is True
    assert r_warn["natural_recommended_profile"] == "TACTICAL_DAILY"
    assert r_warn["effective_profile"] == "TACTICAL_DAILY"
    assert "CYCLE_STAGE_GATE_SUPPLY_EXIT_DOWNGRADED" in r_warn["guardrail_triggers"]
    assert any("已人工签认并触发撤退窗警示" in x for x in r_warn["routing_reasons_cn"])

    # Unsigned seed card must NOT trigger the supply gate.
    r_unsigned = mt.route_horizon_profile(
        industry="化工",
        fundamental_grade="UNKNOWN",
        industry_supply={**signed_warn, "human_signed_off": False},
        weekly_stage="STAGE_2_ADVANCING",
        weekly_above_ma10=True,
        macro=ACTIVE_MACRO,
        rules=rules,
    )
    assert r_unsigned["cycle_stage_gate_triggered"] is False
    assert r_unsigned["effective_profile"] == "CYCLE_WEEKLY_MONTHLY"

    # Signed but no exit warning: no gate.
    r_no_warn = mt.route_horizon_profile(
        industry="化工",
        fundamental_grade="UNKNOWN",
        industry_supply={**signed_warn, "supply_exit_warn": False},
        weekly_stage="STAGE_2_ADVANCING",
        weekly_above_ma10=True,
        macro=ACTIVE_MACRO,
        rules=rules,
    )
    assert r_no_warn["cycle_stage_gate_triggered"] is False
    assert r_no_warn["effective_profile"] == "CYCLE_WEEKLY_MONTHLY"

    # V1.0 flag ignores the supply gate.
    r_v10 = mt.route_horizon_profile(
        industry="化工",
        fundamental_grade="UNKNOWN",
        industry_supply=signed_warn,
        weekly_stage="STAGE_2_ADVANCING",
        weekly_above_ma10=True,
        macro=ACTIVE_MACRO,
        rules=rules,
        enable_v11_improvements=False,
    )
    assert r_v10["cycle_stage_gate_triggered"] is False
    assert r_v10["effective_profile"] == "CYCLE_WEEKLY_MONTHLY"

    # Single-exit simulator honours the signed supply exit warning too.
    bars_s2 = _scenario_cycle_stage2()
    entry_s2 = bars_s2[38 * 5]["trade_date"]
    sim = mt.simulate_daily_vs_adaptive_exit(
        bars_s2,
        entry_s2,
        "CYCLE_WEEKLY_MONTHLY",
        rules=rules,
        enable_v11_improvements=True,
        industry_supply=signed_warn,
    )
    assert sim["cycle_stage_gate_triggered"] is True
    assert sim["effective_adaptive_profile"] == "TACTICAL_DAILY"
    assert "CYCLE_STAGE_GATE_SUPPLY_EXIT_DOWNGRADED" in sim["cycle_stage_gate_triggers"]
    assert sim["comparison"]["same_exit"] is True


def test_v11_cycle_stage_gate_walk_forward_per_round_causal(rules: dict[str, Any]) -> None:
    bars = _scenario_cycle_walk_forward()
    mw_v11 = mt.simulate_daily_vs_adaptive_walk_forward(
        bars, "CYCLE_WEEKLY_MONTHLY", rules=rules, enable_v11_improvements=True
    )
    mw_v11_again = mt.simulate_daily_vs_adaptive_walk_forward(
        bars, "CYCLE_WEEKLY_MONTHLY", rules=rules, enable_v11_improvements=True
    )
    assert mw_v11 == mw_v11_again  # deterministic
    mw_v10 = mt.simulate_daily_vs_adaptive_walk_forward(
        bars, "CYCLE_WEEKLY_MONTHLY", rules=rules, enable_v11_improvements=False
    )
    trades_v11 = mw_v11["adaptive"]["trades"]
    trades_v10 = mw_v10["adaptive"]["trades"]
    assert len(trades_v11) >= 2
    assert mw_v10["adaptive"]["tactical_downgraded_round_count"] == 0
    assert all(not t["cycle_stage_gate_triggered"] for t in trades_v10)
    assert all(t["round_profile"] == "CYCLE_WEEKLY_MONTHLY" for t in trades_v10)
    assert mw_v11["adaptive"]["tactical_downgraded_round_count"] >= 1
    assert any(t["cycle_stage_gate_triggered"] for t in trades_v11)

    # Per-round decision must equal the causal weekly context as of entry_date.
    for t in trades_v11:
        w = mt.aggregate_weekly_bars_causal(bars, t["entry_date"], rules=rules)
        blocked = w["weinstein_stage"] == "STAGE_4_DECLINING" or (
            w["weekly_ma_life"] is not None
            and w["current_price"] < w["weekly_ma_life"]
            and w["stage_slope"] is not None
            and w["stage_slope"] <= 0
        )
        assert t["cycle_stage_gate_triggered"] == blocked, t["entry_date"]
        assert t["round_profile"] == ("TACTICAL_DAILY" if blocked else "CYCLE_WEEKLY_MONTHLY")
        if blocked:
            assert t["exit_reason"] == "DAILY_MA20_2DAY"
            assert "CYCLE_STAGE_GATE" in "".join(t["cycle_stage_gate_triggers"])

    # The Stage 4 rebound round is downgraded to daily and exits earlier than V1.0.
    downgraded = [t for t in trades_v11 if t["cycle_stage_gate_triggered"]]
    v10_by_entry = {t["entry_date"]: t for t in trades_v10}
    for t in downgraded:
        if t["entry_date"] in v10_by_entry:
            assert v10_by_entry[t["entry_date"]]["round_profile"] == "CYCLE_WEEKLY_MONTHLY"
    assert mw_v11["comparison"]["tactical_downgraded_round_count"] == len(downgraded)


def test_v11_stance_high_gain_advice(rules: dict[str, Any]) -> None:
    bars = _scenario_washout()
    st_hi = mt.evaluate_timeframe_stance(
        bars, "2025-04-22", "TREND_WEEKLY", rules=rules, current_pnl_pct=0.30
    )
    assert st_hi["daily_signal"]["daily_breakdown_confirmed"] is True
    assert st_hi["weekly_signal"]["confirmed_breakdown_ma_guard"] is False
    assert st_hi["divergence_status"] == "DAILY_BREAK_WEEKLY_INTACT_HIGH_GAIN_SPLIT"
    assert (
        "高位日线破位：建议先按日线锁定半仓利润，余下半仓守周五周 MA10 生命线"
        in st_hi["action_guidance_cn"]
    )
    assert st_hi["high_gain_split_exit_advice"]["triggered"] is True
    assert st_hi["high_gain_split_exit_advice_cn"]

    # Low profit (+10%) and no high bias -> plain washout warning, no high-gain advice.
    st_low = mt.evaluate_timeframe_stance(
        bars, "2025-04-22", "TREND_WEEKLY", rules=rules, current_pnl_pct=0.10
    )
    assert st_low["divergence_status"] == "DAILY_BREAK_WEEKLY_INTACT"
    assert "勿轻易被日线洗出" in st_low["action_guidance_cn"]
    assert st_low["high_gain_split_exit_advice"]["triggered"] is False
    assert st_low["high_gain_split_exit_advice_cn"] is None

    # V1.0 reproduction via flag: no high-gain upgrade even at +30%.
    st_v10 = mt.evaluate_timeframe_stance(
        bars,
        "2025-04-22",
        "TREND_WEEKLY",
        rules=rules,
        current_pnl_pct=0.30,
        enable_v11_improvements=False,
    )
    assert st_v10["divergence_status"] == "DAILY_BREAK_WEEKLY_INTACT"
    assert st_v10["high_gain_split_exit_advice"] is None
    assert "洗盘预警" in st_v10["action_guidance_cn"]

    # TACTICAL_DAILY never gets the high-gain split advice.
    st_tac = mt.evaluate_timeframe_stance(
        bars, "2025-04-22", "TACTICAL_DAILY", rules=rules, current_pnl_pct=0.30
    )
    assert st_tac["high_gain_split_exit_advice"]["triggered"] is False


# ---------------------------------------------------------------------------
# 10. Renderer-level offline checks (synthetic minimal payload)
# ---------------------------------------------------------------------------


def test_render_functions_work_on_empty_payload_and_count_forbidden_words() -> None:
    html = mt.render_html({})
    md = mt.render_markdown({})
    assert "http://" not in html and "https://" not in html
    assert "overflow-wrap:anywhere" in html
    assert "1% 单笔风险尺子" in html
    for word in mt.FORBIDDEN_WORDS:
        assert word not in html and word not in md
    counts = mt.count_forbidden_words("测试\u4e3b\u529b与\u5e84\u5bb6")
    assert counts["\u4e3b\u529b"] == 1 and counts["\u5e84\u5bb6"] == 1
    assert counts["\u6563\u6237\u6050\u614c"] == 0


# ---------------------------------------------------------------------------
# 11. Offline governance, config hash, forbidden words & renderer compliance
# ---------------------------------------------------------------------------


def _sample_render_payload(rules: dict[str, Any]) -> dict[str, Any]:
    bars = _scenario_washout()
    as_of = "2025-04-22"
    entry = bars[0]["trade_date"]
    plain_stance = mt.evaluate_timeframe_stance(
        bars, as_of, "TREND_WEEKLY", rules=rules, current_pnl_pct=0.10
    )
    high_stance = mt.evaluate_timeframe_stance(
        bars, as_of, "TREND_WEEKLY", rules=rules, current_pnl_pct=0.30
    )
    route = mt.route_horizon_profile(**TREND_INPUTS, rules=rules)
    sim_v10 = mt.simulate_daily_vs_adaptive_exit(
        bars, entry, "TREND_WEEKLY", rules=rules, enable_v11_improvements=False
    )
    sim_v11 = mt.simulate_daily_vs_adaptive_exit(
        bars, entry, "TREND_WEEKLY", rules=rules, enable_v11_improvements=True
    )
    cmp_v11 = mt.compare_v10_vs_v11(sim_v10["adaptive"], sim_v11["adaptive"])
    case = {
        "case_id": "CASE-SYN-01",
        "name": "合成示例标的",
        "code": "000000.SZ",
        "industry": "半导体",
        "role_cn": "合成测试",
        "driver_type_cn": "合成节奏",
        "tempo_rhythm_cn": "合成节奏",
        "regime_cn": "合成环境",
        "base_date": entry,
        "entry_date": entry,
        "entry_selection_basis_cn": "合成入场",
        "entry_close": sim_v11["baseline_daily"]["entry_close"],
        "fundamental_grade_input_cn": "基本面通过",
        "fundamental_input_note_cn": "合成输入",
        "macro_input_cn": "合成大盘",
        "sector_rs_input_cn": "合成板块强弱",
        "weekly_context_at_entry": {"summary_cn": "合成周线上下文"},
        "route": route,
        "baseline_daily": sim_v11["baseline_daily"],
        "adaptive_v10": sim_v10["adaptive"],
        "adaptive": sim_v11["adaptive"],
        "v11_vs_v10": cmp_v11,
        "comparison": sim_v11["comparison"],
    }
    symbol_common = {
        "symbol": "000000.SZ",
        "name": "合成示例标的",
        "kind_cn": "个股",
        "industry": "半导体",
        "holding_status": "HOLDING",
        "holding_status_cn": "持仓",
        "pnl_display_cn": "+30.00%",
        "pnl_pct_raw": 30.0,
        "cost_note_cn": "合成口径",
        "fundamental_grade": "FUND_OK",
        "fundamental_grade_cn": "基本面通过",
        "fundamental_summary_cn": "合成摘要",
        "sector_rs_score": 70.0,
        "sector_rs_source_cn": "合成来源",
        "industry_supply_cn": "未提供",
        "route": route,
        "route_v10": route,
        "weekly_stage": "STAGE_2_ADVANCING",
        "v11_route_changed": False,
        "hard_stop_red_alert": False,
    }
    symbols = [
        {**symbol_common, "stance": high_stance, "pure_daily_stance": high_stance},
        {
            **symbol_common,
            "symbol": "000001.SZ",
            "name": "合成洗盘示例",
            "stance": plain_stance,
            "pure_daily_stance": plain_stance,
        },
    ]
    return {
        "title": "多周期动态主视角离线合成渲染校验",
        "as_of_date": as_of,
        "generated_at_local": "2025-04-22T15:00:00",
        "network_requests": 0,
        "fixed_guardrail_note_cn": mt.FIXED_GUARDRAIL_NOTE_CN,
        "version": "V1.1",
        "rules_ref": rules,
        "v11_comparison_card": {
            "title_cn": "V1.0 → V1.1 改进前后客观对照卡",
            "subtitle_cn": "同口径合成对照",
            "verdict_cn": "合成对照结论",
            "improvements_cn": ["合成改进项"],
            "unchanged_cn": ["合成保持项"],
            "side_effects_cn": ["合成副作用"],
            "key_symbols": [
                {
                    "name": "合成示例标的",
                    "source_cn": "合成",
                    "profile_cn": "趋势主升·周线主视角",
                    "a_cn": "合成 A",
                    "b0_cn": "合成 B0",
                    "b1_cn": "合成 B1",
                    "b1_vs_b0_cn": "合成差异",
                    "note_cn": "合成说明",
                }
            ],
        },
        "section1_classic_cases": {
            "title_cn": "12 个经典案例：纯日线尺子 vs 动态多周期尺子",
            "methodology_cn": ["合成方法说明"],
            "history_stitch_check": [],
            "summary": {
                "routed_profile_counts_cn": {"趋势主升·周线主视角": "1 例"},
                "honest_findings_cn": ["合成诚实披露"],
            },
            "cases": [case],
        },
        "section2_cycle_dividend_3y": {
            "title_cn": "化工周期 & 红利长牛 3.5 年周月线回放",
            "methodology_cn": ["合成方法说明"],
            "window": {
                "start": entry,
                "end": bars[-1]["trade_date"],
                "trading_days": len(bars),
            },
            "summary": {"honest_findings_cn": ["合成诚实披露"]},
            "symbols": [],
        },
        "section3_user_portfolio": {
            "title_cn": "用户真实标的当前多周期体检",
            "methodology_cn": ["合成方法说明"],
            "as_of_date": as_of,
            "macro_context": {"summary_cn": "合成大盘环境"},
            "symbols": symbols,
            "signals_summary": {
                "v11_vs_v10_note_cn": "合成：V1.1 路由无变化",
                "v11_route_changed_count": 0,
            },
            "anti_self_deception_demos": [],
            "positive_control_demo": None,
        },
        "validation": {
            "forbidden_words_total": 0,
            "forbidden_word_terms_checked": len(mt.FORBIDDEN_WORDS),
            "forbidden_words_by_artifact_total": {"payload": 0, "markdown": 0, "html": 0},
            "html_external_links": 0,
            "html_node_check": "PASS",
            "bare_enum_leak_check": "PASS",
        },
        "input_refs": {},
        "notes": [
            "本原型全部参数为『候选未校准研究参数』（V1 候选）；参数欠账单见 ① 页。",
            "防自我欺骗护栏与硬止损底线始终有效；零网络请求、零券商连接、零实盘执行。",
        ],
    }


def test_config_lf_hash_governance_and_ledger(rules: dict[str, Any]) -> None:
    assert lf_sha256_short(CONFIG_PATH) == "f30443f64ba5"
    assert rules["config_id"] == "v1_multi_timeframe_rules"
    assert rules["schema"] == "idea009.multi-timeframe-rules@0.1"
    assert rules["status"] == "PROPOSED"
    assert rules["authority"] is False
    assert rules["investment_value"] == "UNKNOWN"
    assert rules["param_status"] == "V1_CANDIDATE_UNCALIBRATED"
    assert rules["live_execution_blocked"] is True
    assert rules["broker_connected"] is False
    ledger = rules["parameter_debt_ledger"]
    assert len(ledger) == 28
    assert all(entry["status"] == "V1_CANDIDATE_UNCALIBRATED" for entry in ledger)
    assert mt.GOVERNANCE_LABELS == {
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "param_status": "V1_CANDIDATE_UNCALIBRATED",
        "live_execution_blocked": True,
        "broker_connected": False,
    }
    bars = _make_weekday_bars("2026-01-05", [10.0 + 0.1 * i for i in range(40)])
    washout = _scenario_washout()
    outputs = [
        mt.aggregate_weekly_bars_causal(bars, "2026-02-13", rules=rules),
        mt.aggregate_monthly_bars_causal(bars, "2026-02-13", rules=rules),
        mt.evaluate_timeframe_stance(bars, "2026-02-13", "TREND_WEEKLY", rules=rules),
        mt.route_horizon_profile(**TREND_INPUTS, rules=rules),
        mt.simulate_daily_vs_adaptive_exit(
            washout, washout[0]["trade_date"], "TREND_WEEKLY", rules=rules
        ),
        mt.simulate_daily_vs_adaptive_walk_forward(washout, "TREND_WEEKLY", rules=rules),
    ]
    for out in outputs:
        assert out["governance"] == mt.GOVERNANCE_LABELS


def test_source_and_config_forbidden_words_zero(rules: dict[str, Any]) -> None:
    source_text = SOURCE_PATH.read_text(encoding="utf-8")
    config_text = CONFIG_PATH.read_text(encoding="utf-8")
    zero = {word: 0 for word in mt.FORBIDDEN_WORDS}
    assert mt.count_forbidden_words(source_text) == zero
    assert mt.count_forbidden_words(config_text) == zero
    assert len(mt.FORBIDDEN_WORDS) == 6
    payload = _sample_render_payload(rules)
    blob = json.dumps(payload, ensure_ascii=False)
    md = mt.render_markdown(payload)
    html = mt.render_html(payload)
    assert mt.count_forbidden_words(blob) == zero
    assert mt.count_forbidden_words(md) == zero
    assert mt.count_forbidden_words(html) == zero
    assert mt.scan_forbidden_in_payload(payload) == zero
    assert mt.scan_forbidden_in_text(md) == zero


def test_strict_prefix_causality_invariance(rules: dict[str, Any]) -> None:
    bars = _scenario_high_gain_split(0.012)
    for as_of in ("2024-05-15", "2024-05-16", "2024-05-31", "2024-06-07"):
        mutated = [dict(b) for b in bars]
        for b in mutated:
            if b["trade_date"] > as_of:
                b["close"] = b["close"] * 7.0
                b["high"] = b["high"] * 7.0
                b["low"] = b["low"] * 0.2
                b["open"] = b["open"] * 7.0
                b["volume"] = b["volume"] * 13.0
        base = {
            "daily": mt.evaluate_daily_signal(bars, as_of, rules),
            "weekly": mt.aggregate_weekly_bars_causal(bars, as_of, rules=rules),
            "monthly": mt.aggregate_monthly_bars_causal(bars, as_of, rules=rules),
            "stance": mt.evaluate_timeframe_stance(bars, as_of, "TREND_WEEKLY", rules=rules),
        }
        mutated_out = {
            "daily": mt.evaluate_daily_signal(mutated, as_of, rules),
            "weekly": mt.aggregate_weekly_bars_causal(mutated, as_of, rules=rules),
            "monthly": mt.aggregate_monthly_bars_causal(mutated, as_of, rules=rules),
            "stance": mt.evaluate_timeframe_stance(mutated, as_of, "TREND_WEEKLY", rules=rules),
        }
        assert mutated_out == base, as_of


def test_section1_classic_cases_contract_offline(rules: dict[str, Any]) -> None:
    bars = _scenario_washout()
    entry = bars[0]["trade_date"]
    route = mt.route_horizon_profile(**TREND_INPUTS, rules=rules)
    sim = mt.simulate_daily_vs_adaptive_exit(bars, entry, "TREND_WEEKLY", rules=rules)
    assert route["governance"] == mt.GOVERNANCE_LABELS
    assert route["routing_reasons_cn"]
    for side in ("baseline_daily", "adaptive"):
        run = sim[side]
        for key in (
            "entry_date",
            "entry_close",
            "exit_date",
            "exit_reason",
            "exit_reason_cn",
            "holding_trading_days",
            "exit_return_pct",
            "max_drawdown_during_hold_pct",
            "post_exit_20d_max_gain_pct",
            "post_exit_60d_max_gain_pct",
        ):
            assert key in run, (side, key)
        assert run["governance"] == mt.GOVERNANCE_LABELS
    assert sim["baseline_daily"]["entry_date"] <= sim["baseline_daily"]["exit_date"]
    assert sim["comparison"]["verdict_cn"]
    assert sim["guardrail_note_cn"] == mt.FIXED_GUARDRAIL_NOTE_CN
    sim_tac = mt.simulate_daily_vs_adaptive_exit(bars, entry, "TACTICAL_DAILY", rules=rules)
    assert sim_tac["comparison"]["same_exit"] is True
    assert sim_tac["baseline_daily"]["exit_date"] == sim_tac["adaptive"]["exit_date"]
    assert sim_tac["adaptive"]["exit_reason"] != "WEEKLY_MA10_CONFIRMED"
    assert sim["adaptive"]["exit_date"] > sim["baseline_daily"]["exit_date"]


def test_section2_cycle_dividend_contract_offline(rules: dict[str, Any]) -> None:
    bars = _scenario_cycle_stage2()
    entry = bars[0]["trade_date"]
    sim = mt.simulate_daily_vs_adaptive_exit(
        bars, entry, "CYCLE_WEEKLY_MONTHLY", rules=rules, enable_v11_improvements=True
    )
    assert sim["requested_profile"] == "CYCLE_WEEKLY_MONTHLY"
    assert sim["effective_adaptive_profile"] == "CYCLE_WEEKLY_MONTHLY"
    assert sim["adaptive"]["exit_return_pct"] is not None
    assert sim["comparison"]["verdict_cn"]
    assert sim["guardrail_note_cn"] == mt.FIXED_GUARDRAIL_NOTE_CN
    mw = mt.simulate_daily_vs_adaptive_walk_forward(bars, "CYCLE_WEEKLY_MONTHLY", rules=rules)
    assert mw["adaptive"]["trade_count"] >= 1
    assert mw["adaptive"]["compound_return_pct"] is not None
    assert mw["comparison"]["verdict_cn"]
    r_div = mt.route_horizon_profile(
        industry="招商银行",
        fundamental_grade="FUND_OK",
        weekly_stage="STAGE_2_ADVANCING",
        weekly_above_ma10=True,
        macro=ACTIVE_MACRO,
        rules=rules,
    )
    assert r_div["effective_profile"] == "DIVIDEND_MONTHLY"
    assert r_div["governance"] == mt.GOVERNANCE_LABELS
    st = mt.evaluate_timeframe_stance(bars, bars[-1]["trade_date"], "DIVIDEND_MONTHLY", rules=rules)
    assert st["profile"] == "DIVIDEND_MONTHLY"
    assert st["governance"] == mt.GOVERNANCE_LABELS
    assert st["guardrail_note_cn"] == mt.FIXED_GUARDRAIL_NOTE_CN


def test_section3_user_portfolio_equivalent_guard_demos_offline(rules: dict[str, Any]) -> None:
    for pnl in (-0.1176, -0.21):
        r = mt.route_horizon_profile(
            industry="半导体",
            fundamental_grade="FUND_WATCH",
            weekly_stage="STAGE_2_ADVANCING",
            weekly_above_ma10=True,
            macro=ACTIVE_MACRO,
            entry_locked_profile="TACTICAL_DAILY",
            current_pnl_pct=pnl,
            rules=rules,
        )
        assert r["hard_stop_red_alert"] is True
        assert "永不被周/月线取消" in r["hard_stop_red_alert_cn"]
        assert r["effective_profile"] == "TACTICAL_DAILY"
        stress = mt.route_horizon_profile(
            **TREND_INPUTS,
            entry_locked_profile="TACTICAL_DAILY",
            current_pnl_pct=pnl,
            rules=rules,
        )
        assert stress["natural_recommended_profile"] == "TREND_WEEKLY"
        assert stress["effective_profile"] == "TACTICAL_DAILY"
        assert stress["anti_self_deception_alert"] is True
        assert stress["upgraded_from_daily"] is False
        assert "禁止套牢或无安全垫" in stress["anti_self_deception_alert_cn"]
        assert stress["hard_stop_red_alert"] is True
        manual = mt.route_horizon_profile(
            **TREND_INPUTS,
            entry_locked_profile="TACTICAL_DAILY",
            current_pnl_pct=pnl,
            requested_override_profile="TREND_WEEKLY",
            rules=rules,
        )
        assert manual["manual_override_blocked"] is True
        assert manual["effective_profile"] == "TACTICAL_DAILY"
        assert manual["anti_self_deception_alert"] is True
    r_watch = mt.route_horizon_profile(
        industry="汽车零部件",
        fundamental_grade="FUND_WATCH",
        weekly_stage="STAGE_2_ADVANCING",
        weekly_above_ma10=True,
        macro=ACTIVE_MACRO,
        sector_rs_score=55.0,
        rules=rules,
    )
    assert r_watch["effective_profile"] == "TACTICAL_DAILY"
    r_stage3 = mt.route_horizon_profile(
        industry="仪器仪表",
        fundamental_grade="FUND_OK",
        weekly_stage="STAGE_3_TOPPING",
        weekly_above_ma10=True,
        macro=ACTIVE_MACRO,
        sector_rs_score=68.42,
        rules=rules,
    )
    assert r_stage3["effective_profile"] == "TACTICAL_DAILY"
    pos = mt.route_horizon_profile(
        **TREND_INPUTS,
        entry_locked_profile="TACTICAL_DAILY",
        current_pnl_pct=0.20,
        rules=rules,
    )
    assert pos["natural_recommended_profile"] == "TREND_WEEKLY"
    assert pos["effective_profile"] == "TREND_WEEKLY"
    assert pos["upgraded_from_daily"] is True
    assert pos["anti_self_deception_alert"] is False


def test_v11_three_way_comparison_contract_offline(rules: dict[str, Any]) -> None:
    bars = _scenario_high_gain_split(0.012)
    entry = bars[14 * 5]["trade_date"]
    sim_v10 = mt.simulate_daily_vs_adaptive_exit(
        bars, entry, "TREND_WEEKLY", rules=rules, enable_v11_improvements=False
    )
    sim_v11 = mt.simulate_daily_vs_adaptive_exit(
        bars, entry, "TREND_WEEKLY", rules=rules, enable_v11_improvements=True
    )
    cmp_v11 = mt.compare_v10_vs_v11(sim_v10["adaptive"], sim_v11["adaptive"])
    assert cmp_v11["half_trim_triggered"] is True
    assert cmp_v11["half_trim_date"] == "2024-05-16"
    assert cmp_v11["return_diff_pct"] > 0
    assert cmp_v11["verdict_cn"]
    for key in (
        "same_exit",
        "exit_date_v10",
        "exit_date_v11",
        "exit_reason_v10_cn",
        "exit_reason_v11_cn",
        "holding_days_diff",
        "max_drawdown_diff_pct",
        "half_trim_return_pct",
    ):
        assert key in cmp_v11
    bars_s4 = _scenario_cycle_stage4()
    entry_s4 = bars_s4[38 * 5]["trade_date"]
    sim_s4_v10 = mt.simulate_daily_vs_adaptive_exit(
        bars_s4, entry_s4, "CYCLE_WEEKLY_MONTHLY", rules=rules, enable_v11_improvements=False
    )
    sim_s4_v11 = mt.simulate_daily_vs_adaptive_exit(
        bars_s4, entry_s4, "CYCLE_WEEKLY_MONTHLY", rules=rules, enable_v11_improvements=True
    )
    assert sim_s4_v10["effective_adaptive_profile"] == "CYCLE_WEEKLY_MONTHLY"
    assert sim_s4_v11["effective_adaptive_profile"] == "TACTICAL_DAILY"
    assert sim_s4_v11["cycle_stage_gate_triggered"] is True
    assert sim_s4_v11["governance"] == mt.GOVERNANCE_LABELS


def test_outputs_html_offline_chinese_node_check_and_forbidden_words(rules: dict[str, Any]) -> None:
    payload = _sample_render_payload(rules)
    html = mt.render_html(payload)
    md = mt.render_markdown(payload)
    assert "http://" not in html and "https://" not in html
    assert "<link" not in html.lower()
    assert re.search(r"\ssrc\s*=", html) is None
    assert "fetch(" not in html and "XMLHttpRequest" not in html
    assert "overflow-wrap:anywhere" in html
    assert "<script" in html and "</script>" in html
    for label in (
        "① 四档规则与参数欠账表",
        "② 12 经典案例抗洗盘/防深套对比",
        "③ 化工周期",
        "④ 用户 6 只真实标的当前多周期体检",
    ):
        assert label in html, label
    for tab in ("tab1", "tab2", "tab3", "tab4"):
        assert f'data-tab="{tab}"' in html
        assert f'id="{tab}"' in html
    for phrase in (
        "硬止损底线与 1% 单笔风险尺子永不被周/月线取消",
        "禁止套牢或无安全垫时从日线短线临时切换长周期合理化死扛",
        "参数欠账单",
        "洗盘预警",
        "本周未收盘（盘中暂态）",
        "本月未收盘（月中暂态）",
        "月线样本不足",
        "防自我欺骗护栏",
        "候选未校准",
        "V1.0 → V1.1 改进前后客观对照卡",
        "B0 多周期 V1.0",
        "B1 多周期 V1.1",
    ):
        assert phrase in html, phrase
    assert "洗盘预警" in md and "参数欠账单" in md and "防自我欺骗" in md
    assert "V1.0 → V1.1 改进前后客观对照卡" in md
    assert "A / B0 / B1" in md or "B0 多周期 V1.0" in md
    assert "## 一、" in md and "## 二、" in md and "## 三、" in md and "## 四、" in md
    for word in mt.FORBIDDEN_WORDS:
        assert word not in html, word
        assert word not in md, word
    script = html.split("<script>", 1)[1].rsplit("</script>", 1)[0]
    assert script.strip()
    if shutil.which("node"):
        with tempfile.TemporaryDirectory() as td:
            js_path = Path(td) / "check.js"
            js_path.write_text(script, encoding="utf-8")
            proc = subprocess.run(["node", "--check", str(js_path)], capture_output=True, text=True)
            assert proc.returncode == 0, proc.stderr


def test_module_source_is_offline_without_network_imports() -> None:
    text = SOURCE_PATH.read_text(encoding="utf-8")
    for bad in (
        "import requests",
        "import urllib",
        "from urllib",
        "import httpx",
        "import socket",
        "http.client",
        "urlopen",
        "import sqlite3",
        "from sqlalchemy",
    ):
        assert bad not in text, bad
    assert "v1_multi_timeframe_rules.json" in text
    assert "f30443f64ba5" not in text
