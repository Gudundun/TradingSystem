"""Offline, self-contained tests for mainline Module 2 technical patterns and case reader.

Every fixture is synthetic and created under ``tmp_path``.  No test reads the
research workspace, a real market database or the network.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from trading_system.screening import case_library
from trading_system.screening.case_library import (
    PIT_ISOLATION_BLIND,
    PIT_ISOLATION_FULL,
    PitCaseReader,
)
from trading_system.screening.tech_patterns import (
    CORE_GROUP,
    EXTENDED_GROUP,
    PATTERN_META,
    detect_patterns,
    evaluate_patterns_diagnostic,
    load_tech_patterns_config,
)


def _trading_dates(n: int, start: str = "2025-01-06") -> list[str]:
    cur = date.fromisoformat(start)
    out: list[str] = []
    while len(out) < n:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


def _bar(
    d: str,
    o: float,
    h: float,
    low: float,
    c: float,
    v: float = 1000.0,
    *,
    ow: int = 0,
    ld: int = 0,
) -> dict[str, Any]:
    return {
        "trade_date": d,
        "hfq_open": o,
        "hfq_high": h,
        "hfq_low": low,
        "hfq_close": c,
        "volume": v,
        "one_word_lock_flag": ow,
        "limit_down_flag": ld,
        "tech_distortion_flag": "DISTORTED_BY_LIMIT_LOCK" if ow else "CLEAN",
    }


def _flat_warmup(
    dates: list[str],
    count: int,
    price: float = 10.0,
    vol: float = 1000.0,
) -> list[dict[str, Any]]:
    return [_bar(dates[i], price, price * 1.01, price * 0.99, price, vol) for i in range(count)]


def _ids(signals: Sequence[Mapping[str, Any]]) -> set[str]:
    return {str(signal["pattern_id"]) for signal in signals}


def _pattern_map(signals: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(signal["pattern_id"]): dict(signal) for signal in signals}


def _assert_prefix_invariant(
    bars: list[dict[str, Any]],
    cfg: dict[str, Any],
) -> None:
    full = detect_patterns(bars, case_id="SYNTHETIC", config=cfg)
    full_by_date: dict[str, list[dict[str, Any]]] = {}
    for signal in full:
        full_by_date.setdefault(str(signal["trade_date"]), []).append(signal)

    for idx in range(len(bars)):
        d = str(bars[idx]["trade_date"])
        truncated = detect_patterns(bars[: idx + 1], case_id="SYNTHETIC", config=cfg)
        at_date = [s for s in truncated if s["trade_date"] == d]
        assert at_date == full_by_date.get(d, []), f"future leakage at {d}"

    # Final prefix must reproduce the full output byte-for-byte.
    assert detect_patterns(list(bars), case_id="SYNTHETIC", config=cfg) == full


def test_tech_patterns_config_governance() -> None:
    cfg = load_tech_patterns_config()
    assert cfg["schema"] == "idea012.v1-tech-patterns@0.1"
    assert cfg["version"] == "v1_0"
    assert cfg["status"] == "PROPOSED"
    assert cfg["authority"] is False
    assert cfg["investment_value"] == "UNKNOWN"
    assert cfg["param_status"] == "V1_CANDIDATE_UNCALIBRATED"
    assert cfg["calibration_status"] == "V1_CANDIDATE_UNCALIBRATED"
    for family in (
        "big_yang",
        "platform",
        "gap",
        "trendline",
        "double_top_stagnation",
        "ma_squeeze",
        "hammer_star",
        "cup_handle",
    ):
        assert family in cfg

    assert len(PATTERN_META) == 30
    assert {meta[1] for meta in PATTERN_META.values()} == {CORE_GROUP, EXTENDED_GROUP}


def test_tech_patterns_config_rejects_tampered_governance(tmp_path: Path) -> None:
    cfg = load_tech_patterns_config()
    bad = dict(cfg)
    bad["authority"] = True
    bad_path = tmp_path / "bad_tech_patterns.json"
    bad_path.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="authority=false"):
        load_tech_patterns_config(bad_path)


def test_pattern_1_big_yang_hold_warn_fail_and_engulf() -> None:
    ds = _trading_dates(45)
    bars = _flat_warmup(ds, 22, 10.0, 1000.0)
    bars.append(_bar(ds[22], 10.0, 10.85, 9.98, 10.80, 2200.0))
    bars.append(_bar(ds[23], 10.75, 10.78, 10.60, 10.65, 700.0))
    bars.append(_bar(ds[24], 10.62, 10.65, 10.45, 10.48, 800.0))
    bars.append(_bar(ds[25], 10.40, 10.42, 9.80, 9.85, 1600.0))

    sigs = detect_patterns(bars)
    by_id = _pattern_map(sigs)
    assert "BIG_YANG_HOLD" in by_id
    assert by_id["BIG_YANG_HOLD"]["stop_price"] == pytest.approx(10.4, abs=1e-3)
    detail = json.loads(str(by_id["BIG_YANG_HOLD"]["detail_json"]))
    assert detail["hard_stop"] == pytest.approx(10.0, abs=1e-3)
    assert "BIG_YANG_WARN_1_3" in by_id
    assert "BIG_YANG_FAIL" in by_id

    bars_e = _flat_warmup(ds, 22, 10.0, 1000.0)
    bars_e.append(_bar(ds[22], 10.0, 10.85, 9.98, 10.80, 2200.0))
    bars_e.append(_bar(ds[23], 10.82, 10.85, 9.85, 9.90, 2400.0))
    assert "HIGH_ENGULF_EXIT" in _ids(detect_patterns(bars_e))


def test_pattern_2_platform_breakout_pullback_and_fake_break() -> None:
    ds = _trading_dates(75)
    bars: list[dict[str, Any]] = []
    for i in range(50):
        c = 10.0 + (0.2 if i % 2 == 0 else -0.2)
        bars.append(_bar(ds[i], c, 10.40, 9.60, c, 1000.0))
    bars.append(_bar(ds[50], 10.35, 10.85, 10.30, 10.80, 2500.0))
    bars.append(_bar(ds[51], 10.75, 10.78, 10.50, 10.60, 750.0))
    bars.append(_bar(ds[52], 10.55, 10.58, 10.05, 10.10, 1600.0))

    assert {
        "PLATFORM_BREAKOUT",
        "PLATFORM_PULLBACK_OK",
        "PLATFORM_FAKE_BREAK",
    } <= _ids(detect_patterns(bars))


def test_pattern_3_breakaway_gap_hold_fail_and_exhaustion_gap() -> None:
    ds = _trading_dates(60)
    bars = _flat_warmup(ds, 25, 10.0, 1000.0)
    bars.append(_bar(ds[25], 10.30, 10.70, 10.25, 10.65, 1800.0))
    bars.append(_bar(ds[26], 10.65, 10.80, 10.50, 10.75, 1200.0))
    bars.append(_bar(ds[27], 10.75, 10.90, 10.60, 10.85, 1100.0))
    bars.append(_bar(ds[28], 10.85, 11.00, 10.70, 10.95, 1100.0))
    assert {"BREAKAWAY_GAP", "GAP_HOLD"} <= _ids(detect_patterns(bars))

    bars_f = _flat_warmup(ds, 25, 10.0, 1000.0)
    bars_f.append(_bar(ds[25], 10.30, 10.70, 10.25, 10.65, 1800.0))
    bars_f.append(_bar(ds[26], 10.60, 10.62, 9.95, 10.00, 1500.0))
    assert "GAP_FILLED_FAIL" in _ids(detect_patterns(bars_f))

    bars_e: list[dict[str, Any]] = []
    for i in range(35):
        p = 10.0 + i * 0.25
        bars_e.append(_bar(ds[i], p - 0.1, p + 0.15, p - 0.15, p, 1000.0))
    prev_h = float(bars_e[-1]["hfq_high"])
    bars_e.append(_bar(ds[35], prev_h + 0.40, prev_h + 0.80, prev_h + 0.30, prev_h + 0.60, 2600.0))
    bars_e.append(_bar(ds[36], prev_h + 0.50, prev_h + 0.55, prev_h - 0.30, prev_h - 0.20, 2400.0))
    assert "EXHAUSTION_GAP_WARN" in _ids(detect_patterns(bars_e))


def test_pattern_4_uptrend_three_step_and_downtrend_breakout() -> None:
    ds = _trading_dates(70)
    prices = [11.0] * 21 + [
        10.8,
        10.5,
        10.2,
        10.0,
        10.4,
        10.9,
        11.4,
        11.8,
        12.1,
        11.9,
        11.6,
        11.3,
        11.1,
        11.0,
        11.5,
        11.9,
        12.2,
        12.5,
    ]
    bars = [_bar(ds[i], p, p + 0.15, p - 0.10, p, 1000.0) for i, p in enumerate(prices)]
    bars.append(_bar(ds[39], 11.60, 11.80, 11.55, 11.75, 700.0))
    bars.append(_bar(ds[40], 11.70, 11.75, 11.25, 11.30, 1900.0))
    bars.append(_bar(ds[41], 11.35, 11.90, 11.35, 11.85, 1800.0))
    bars.append(_bar(ds[42], 11.85, 12.10, 11.80, 12.05, 1500.0))
    bars.append(_bar(ds[43], 12.00, 12.02, 11.20, 11.25, 2000.0))
    bars.append(_bar(ds[44], 11.20, 11.30, 10.80, 10.85, 1900.0))
    bars.append(_bar(ds[45], 10.80, 10.85, 10.40, 10.45, 1800.0))

    sigs_up = detect_patterns(bars)
    assert {
        "UPTREND_PULLBACK",
        "UPTREND_BREAK_HALF",
        "UPTREND_RECLAIM_2D",
        "UPTREND_BREAK_CLEAR",
    } <= _ids(sigs_up)
    assert any(
        s["pattern_id"] == "UPTREND_BREAK_HALF"
        and json.loads(str(s["detail_json"])).get("double_break_ma20") is True
        for s in sigs_up
    )

    bars_ld = [_bar(ds[i], p, p + 0.15, p - 0.10, p, 1000.0) for i, p in enumerate(prices)]
    bars_ld.append(_bar(ds[39], 12.2, 12.2, 11.25, 11.25, 2200.0, ld=1))
    assert "UPTREND_LIMIT_DOWN_EXIT" in _ids(detect_patterns(bars_ld))

    dn_prices = [13.0] * 21 + [
        13.5,
        14.0,
        14.5,
        15.0,
        14.4,
        13.8,
        13.2,
        12.6,
        12.2,
        12.0,
        12.3,
        12.6,
        12.8,
        13.0,
        12.5,
        12.0,
        11.8,
        11.6,
    ]
    dn_bars = [_bar(ds[i], p, p + 0.1, p - 0.1, p, 1000.0) for i, p in enumerate(dn_prices)]
    dn_bars.append(_bar(ds[39], 11.65, 12.35, 11.60, 12.30, 2000.0))
    dn_bars.append(_bar(ds[40], 12.25, 12.40, 12.10, 12.35, 1300.0))
    dn_bars.append(_bar(ds[41], 12.20, 12.25, 11.75, 12.00, 700.0))
    assert {
        "DOWNTREND_BREAKOUT",
        "DOWNTREND_CONFIRM",
        "DOWNTREND_PULLBACK_BUY",
    } <= _ids(detect_patterns(dn_bars))


def test_stale_uptrend_line_retires_without_phantom_break() -> None:
    ds = _trading_dates(55)
    prices = [11.0] * 21 + [
        10.8,
        10.5,
        10.2,
        10.0,
        10.4,
        10.9,
        11.4,
        11.8,
        12.1,
        11.9,
        11.6,
        11.3,
        11.1,
        11.0,
        11.5,
        11.9,
        12.2,
        12.5,
    ]
    bars = [_bar(ds[i], p, p + 0.15, p - 0.10, p, 1000.0) for i, p in enumerate(prices)]
    # Low-volume drift below the rising line for three consecutive closes.
    bars.append(_bar(ds[39], 11.40, 11.45, 11.28, 11.35, 700.0))
    bars.append(_bar(ds[40], 11.35, 11.38, 11.18, 11.25, 700.0))
    bars.append(_bar(ds[41], 11.25, 11.28, 11.08, 11.15, 700.0))
    # After silent retirement, a high-volume bearish bar must not resurrect it.
    bars.append(_bar(ds[42], 11.10, 11.15, 10.95, 11.00, 2600.0))
    bars.append(_bar(ds[43], 11.00, 11.05, 10.85, 10.90, 900.0))
    bars.append(_bar(ds[44], 10.90, 10.95, 10.75, 10.80, 800.0))

    sigs = detect_patterns(bars)
    stale_dates = set(ds[39:45])
    stale_ids = {str(s["pattern_id"]) for s in sigs if str(s["trade_date"]) in stale_dates}
    assert not {"UPTREND_BREAK_HALF", "UPTREND_LIMIT_DOWN_EXIT"} & stale_ids
    assert "UPTREND_BREAK_CLEAR" not in stale_ids


def test_pattern_5_double_top_and_vol_stagnation() -> None:
    ds = _trading_dates(70)
    bars: list[dict[str, Any]] = []
    for i in range(25):
        p = 10.0 + i * 0.40
        bars.append(_bar(ds[i], p - 0.1, p + 0.2, p - 0.2, p, 1200.0))
    bars.append(_bar(ds[25], 19.6, 20.3, 19.5, 20.0, 3200.0))
    for offset, p in enumerate([19.4, 18.8, 18.2, 17.8, 17.5, 17.9, 18.4, 18.9], start=26):
        bars.append(_bar(ds[offset], p + 0.1, p + 0.2, p - 0.2, p, 1000.0))
    for offset, p in enumerate([19.1, 19.3, 19.5, 19.7, 19.85, 19.70], start=34):
        bars.append(_bar(ds[offset], p - 0.05, p + 0.15, p - 0.15, p, 1400.0))
    bars.append(_bar(ds[40], 19.70, 19.80, 19.10, 19.15, 1500.0))
    bars.append(_bar(ds[41], 19.15, 19.90, 19.05, 19.20, 3600.0))
    bars.append(_bar(ds[42], 18.80, 18.90, 17.10, 17.20, 2600.0))

    assert {
        "DOUBLE_TOP_WARN",
        "VOL_STAGNATION_TOP",
        "DOUBLE_TOP_NECK_BREAK",
    } <= _ids(detect_patterns(bars))


def test_pattern_6_ma_squeeze_up_and_down() -> None:
    ds = _trading_dates(85)
    bars_up = _flat_warmup(ds, 70, 10.0, 1000.0)
    bars_up.append(_bar(ds[70], 10.0, 10.18, 9.98, 10.15, 1200.0))
    bars_up.append(_bar(ds[71], 10.15, 10.35, 10.10, 10.30, 1300.0))
    bars_up.append(_bar(ds[72], 10.30, 10.85, 10.28, 10.80, 2200.0))
    assert "MA_SQUEEZE_UP" in _ids(detect_patterns(bars_up))

    bars_dn = _flat_warmup(ds, 70, 10.0, 1000.0)
    bars_dn.append(_bar(ds[70], 10.0, 10.02, 9.82, 9.85, 1200.0))
    bars_dn.append(_bar(ds[71], 9.85, 9.88, 9.68, 9.70, 1300.0))
    bars_dn.append(_bar(ds[72], 9.70, 9.72, 9.20, 9.25, 2200.0))
    assert "MA_SQUEEZE_DOWN" in _ids(detect_patterns(bars_dn))


def test_pattern_7_daily_and_weekly_hammer_and_shooting_star() -> None:
    ds = _trading_dates(45, start="2025-01-06")
    bars: list[dict[str, Any]] = []
    for i in range(25):
        p = 20.0 - i * 0.20
        bars.append(_bar(ds[i], p + 0.1, p + 0.2, p - 0.1, p, 1000.0))
    bars.append(_bar(ds[25], 15.00, 15.30, 14.98, 15.20, 900.0))
    bars.append(_bar(ds[26], 15.20, 16.20, 15.15, 15.60, 1100.0))
    bars.append(_bar(ds[27], 15.60, 15.70, 15.05, 15.15, 950.0))
    bars.append(_bar(ds[28], 15.15, 15.25, 15.00, 15.08, 850.0))
    bars.append(_bar(ds[29], 15.05, 15.65, 15.03, 15.10, 950.0))
    bars.append(_bar(ds[30], 15.12, 15.70, 15.10, 15.60, 1800.0))
    assert {
        "INVERTED_HAMMER_WATCH",
        "INVERTED_HAMMER_CONFIRM",
        "WEEKLY_INVERTED_HAMMER",
    } <= _ids(detect_patterns(bars))

    bars_hi: list[dict[str, Any]] = []
    for i in range(25):
        p = 10.0 + i * 0.22
        bars_hi.append(_bar(ds[i], p - 0.1, p + 0.15, p - 0.15, p, 1000.0))
    bars_hi.append(_bar(ds[25], 15.50, 15.90, 15.48, 15.80, 1100.0))
    bars_hi.append(_bar(ds[26], 15.80, 16.90, 15.75, 16.20, 1500.0))
    bars_hi.append(_bar(ds[27], 16.20, 16.30, 15.60, 15.70, 1300.0))
    bars_hi.append(_bar(ds[28], 15.70, 15.85, 15.50, 15.58, 1200.0))
    bars_hi.append(_bar(ds[29], 15.55, 16.25, 15.52, 15.60, 1400.0))
    assert {"SHOOTING_STAR_TOP", "WEEKLY_SHOOTING_STAR"} <= _ids(detect_patterns(bars_hi))


def test_pattern_8_cup_and_handle_breakout() -> None:
    ds = _trading_dates(95)
    bars: list[dict[str, Any]] = []
    for i in range(24):
        p = 16.0 + i * (3.8 / 24.0)
        bars.append(_bar(ds[i], p - 0.1, p + 0.15, p - 0.15, p, 1200.0))
    bars.append(_bar(ds[24], 19.7, 20.2, 19.6, 20.0, 1500.0))
    for k in range(1, 37):
        idx = 24 + k
        u = (k - 18.0) / 18.0
        p = 15.5 + 4.3 * (u * u)
        bars.append(_bar(ds[idx], p - 0.1, p + 0.2, p - 0.2, p, 1200.0))
    for k in range(8):
        idx = 61 + k
        p = 19.5 - 0.10 * min(k, 4) + 0.08 * max(0, k - 4)
        bars.append(_bar(ds[idx], p, min(19.85, p + 0.15), max(18.80, p - 0.15), p, 650.0))
    bars.append(_bar(ds[69], 19.60, 20.50, 19.55, 20.40, 2400.0))

    cup_sigs = [s for s in detect_patterns(bars) if s["pattern_id"] == "CUP_AND_HANDLE_BREAKOUT"]
    assert len(cup_sigs) == 1
    assert cup_sigs[0]["trade_date"] == ds[69]
    assert cup_sigs[0]["stop_price"] == pytest.approx(18.80, abs=0.25)


def test_pattern_detection_is_prefix_invariant() -> None:
    cfg = load_tech_patterns_config()
    ds = _trading_dates(100)

    # Series A: platform -> breakout -> pullback -> fake break
    a: list[dict[str, Any]] = []
    for i in range(50):
        c = 10.0 + (0.2 if i % 2 == 0 else -0.2)
        a.append(_bar(ds[i], c, 10.40, 9.60, c, 1000.0))
    a.append(_bar(ds[50], 10.35, 10.85, 10.30, 10.80, 2500.0))
    a.append(_bar(ds[51], 10.75, 10.78, 10.50, 10.60, 750.0))
    a.append(_bar(ds[52], 10.55, 10.58, 10.05, 10.10, 1600.0))
    a.extend(_flat_warmup(ds[53:], 40, 10.1, 1000.0))
    _assert_prefix_invariant(a, cfg)

    # Series B: daily/weekly hammer + next-day confirmation around a Friday.
    ds_w = _trading_dates(45, start="2025-01-06")
    b: list[dict[str, Any]] = []
    for i in range(25):
        p = 20.0 - i * 0.20
        b.append(_bar(ds_w[i], p + 0.1, p + 0.2, p - 0.1, p, 1000.0))
    b.append(_bar(ds_w[25], 15.00, 15.30, 14.98, 15.20, 900.0))
    b.append(_bar(ds_w[26], 15.20, 16.20, 15.15, 15.60, 1100.0))
    b.append(_bar(ds_w[27], 15.60, 15.70, 15.05, 15.15, 950.0))
    b.append(_bar(ds_w[28], 15.15, 15.25, 15.00, 15.08, 850.0))
    b.append(_bar(ds_w[29], 15.05, 15.65, 15.03, 15.10, 950.0))
    b.append(_bar(ds_w[30], 15.12, 15.70, 15.10, 15.60, 1800.0))
    _assert_prefix_invariant(b, cfg)


def test_pattern_detection_prefers_hfq_over_raw_columns() -> None:
    ds = _trading_dates(30)
    bars = _flat_warmup(ds, 22, 10.0, 1000.0)
    anchor = _bar(ds[22], 10.0, 10.85, 9.98, 10.80, 2200.0)
    anchor.update({"open": 10.0, "high": 10.02, "low": 9.99, "close": 10.01})
    pullback = _bar(ds[23], 10.75, 10.78, 10.60, 10.65, 700.0)
    pullback.update({"open": 10.0, "high": 10.02, "low": 9.99, "close": 10.01})
    bars.extend([anchor, pullback])

    by_id = _pattern_map(detect_patterns(bars))
    assert "BIG_YANG_HOLD" in by_id
    hold = by_id["BIG_YANG_HOLD"]
    assert hold["ref_price"] == pytest.approx(10.65, abs=1e-3)
    detail = json.loads(str(hold["detail_json"]))
    assert detail["anchor_open"] == pytest.approx(10.0, abs=1e-3)
    assert detail["half_lvl"] == pytest.approx(10.40, abs=1e-3)


def test_one_word_limit_lock_guardrail() -> None:
    ds = _trading_dates(30)
    bars = _flat_warmup(ds, 24, 10.0, 1000.0)
    bars.append(_bar(ds[24], 11.0, 11.0, 11.0, 11.0, 100.0, ow=1))
    gap_sigs = [s for s in detect_patterns(bars) if s["pattern_id"] == "BREAKAWAY_GAP"]
    assert len(gap_sigs) == 1
    assert gap_sigs[0]["distortion_flag"] == "DISTORTED_BY_LIMIT_LOCK"

    # A one-word locked day must never seed a big-yang shrink-pullback signal.
    bars2 = _flat_warmup(ds, 22, 10.0, 1000.0)
    bars2.append(_bar(ds[22], 10.0, 10.85, 9.98, 10.80, 100.0, ow=1))
    bars2.append(_bar(ds[23], 10.75, 10.78, 10.60, 10.65, 700.0))
    assert "BIG_YANG_HOLD" not in _ids(detect_patterns(bars2))


def test_evaluate_patterns_diagnostic_governance() -> None:
    cases: dict[str, dict[str, Any]] = {
        "C1": {
            "pair_id": "PAIR-01",
            "code": "000001.SZ",
            "name": "测试样本",
            "role": "POSITIVE",
        }
    }
    rows: list[dict[str, Any]] = [
        {
            "trade_date": f"2025-01-{i + 1:02d}",
            "hfq_close": 10.0 + i * 0.1,
            "hfq_low": 9.8 + i * 0.1,
        }
        for i in range(25)
    ]
    slices: dict[str, dict[str, dict[str, Any]]] = {
        "C1": {"HIGH_STAGNATION": {"slice_date": "2025-01-20"}}
    }
    signals: list[dict[str, Any]] = [
        {
            "case_id": "C1",
            "trade_date": "2025-01-20",
            "pattern_id": "VOL_STAGNATION_TOP",
            "pattern_cn": "高位放量滞涨预警",
            "pattern_group": CORE_GROUP,
            "signal_type": "WARN",
            "direction": "BEAR",
            "distortion_flag": "CLEAN",
            "stop_price": 10.0,
        }
    ]
    summary = evaluate_patterns_diagnostic(
        cases=cases,
        daily_by_case={"C1": rows},
        slices_by_case=slices,
        signals=signals,
    )
    assert summary["status"] == "PROPOSED"
    assert summary["authority"] is False
    assert summary["investment_value"] == "UNKNOWN"
    assert summary["total_signals"] == 1
    assert summary["top_risk_cases_covered"] == 1


def _build_case_db(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE cases (
                case_id TEXT PRIMARY KEY,
                pair_id TEXT NOT NULL,
                code TEXT NOT NULL,
                name TEXT NOT NULL,
                role TEXT NOT NULL,
                window_start TEXT NOT NULL,
                window_end TEXT NOT NULL,
                status TEXT NOT NULL,
                authority INTEGER NOT NULL,
                investment_value TEXT NOT NULL,
                param_status TEXT NOT NULL
            );
            CREATE TABLE case_daily_features (
                case_id TEXT NOT NULL,
                trade_date TEXT NOT NULL,
                hfq_close REAL,
                tech_distortion_flag TEXT NOT NULL,
                PRIMARY KEY (case_id, trade_date)
            );
            CREATE TABLE case_phase_slices (
                case_id TEXT NOT NULL,
                phase_id TEXT NOT NULL,
                phase_order INTEGER NOT NULL,
                slice_date TEXT NOT NULL,
                PRIMARY KEY (case_id, phase_id)
            );
            CREATE TABLE case_tech_signals (
                case_id TEXT NOT NULL,
                trade_date TEXT NOT NULL,
                pattern_id TEXT NOT NULL,
                pattern_cn TEXT NOT NULL,
                pattern_group TEXT NOT NULL,
                signal_type TEXT NOT NULL,
                direction TEXT NOT NULL,
                ref_price REAL,
                stop_price REAL,
                vol_ratio REAL,
                distortion_flag TEXT NOT NULL,
                reason_cn TEXT NOT NULL,
                detail_json TEXT NOT NULL,
                PRIMARY KEY (case_id, trade_date, pattern_id)
            );
            CREATE TABLE case_post_mortem (
                case_id TEXT PRIMARY KEY,
                peak_date TEXT,
                gain_window_total_pct REAL,
                post_mortem_summary TEXT NOT NULL,
                isolation_policy TEXT NOT NULL
            );
            """
        )
        conn.execute(
            "INSERT INTO cases VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                "CASE-001",
                "PAIR-01",
                "000001.SZ",
                "合成案例",
                "POSITIVE",
                "2026-11-01",
                "2026-12-15",
                "PROPOSED",
                0,
                "UNKNOWN",
                "V1_CANDIDATE_UNCALIBRATED",
            ),
        )
        for trade_date, close in (
            ("2026-11-10", 10.0),
            ("2026-11-12", 10.8),
            ("2026-11-20", 12.0),
            ("2026-12-11", 8.0),
        ):
            conn.execute(
                "INSERT INTO case_daily_features VALUES (?,?,?,?)",
                ("CASE-001", trade_date, close, "CLEAN"),
            )
        for phase_id, order, slice_date in (
            ("ACTIVE", 1, "2026-11-10"),
            ("HIGH_STAGNATION", 2, "2026-12-08"),
            ("EBB_BREAKDOWN", 3, "2026-12-11"),
        ):
            conn.execute(
                "INSERT INTO case_phase_slices VALUES (?,?,?,?)",
                ("CASE-001", phase_id, order, slice_date),
            )
        for trade_date, pattern_id in (
            ("2026-11-10", "BIG_YANG_HOLD"),
            ("2026-11-12", "PLATFORM_BREAKOUT"),
            ("2026-11-20", "BREAKAWAY_GAP"),
        ):
            conn.execute(
                "INSERT INTO case_tech_signals VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "CASE-001",
                    trade_date,
                    pattern_id,
                    "合成形态",
                    "CORE",
                    "BUY_SETUP",
                    "BULL",
                    10.0,
                    9.5,
                    1.5,
                    "CLEAN",
                    "合成测试",
                    "{}",
                ),
            )
        conn.execute(
            "INSERT INTO case_post_mortem VALUES (?,?,?,?,?)",
            (
                "CASE-001",
                "2026-12-01",
                300.0,
                "FUTURE_SECRET_POST_MORTEM_GAIN_+300%",
                "POST_MORTEM_ONLY_BLIND_TEST_FORBIDDEN",
            ),
        )
        conn.commit()
    finally:
        conn.close()


def test_pit_case_reader_blind_isolation(tmp_path: Path) -> None:
    db_path = tmp_path / "case_library.sqlite"
    _build_case_db(db_path)
    reader = PitCaseReader(db_path)
    cutoff = "2026-11-13"

    signals = reader.get_tech_signals("CASE-001", cutoff)
    assert [s["trade_date"] for s in signals] == ["2026-11-10", "2026-11-12"]
    assert all(str(s["trade_date"]) <= cutoff for s in signals)

    view = reader.get_case_pit_view("CASE-001", cutoff)
    assert view["as_of_date"] == cutoff
    assert view["pit_isolation"] == PIT_ISOLATION_BLIND
    assert view["blind_mode"] is True
    assert "post_mortem" not in view
    assert "case_post_mortem" not in view
    assert view["tech_signals"] == signals
    assert [r["trade_date"] for r in view["daily_features"]] == [
        "2026-11-10",
        "2026-11-12",
    ]
    assert [r["phase_id"] for r in view["phase_slices"]] == ["ACTIVE"]
    assert view["case"]["status"] == "PROPOSED"
    assert view["case"]["authority"] == 0
    assert view["case"]["investment_value"] == "UNKNOWN"

    dumped = json.dumps(view, ensure_ascii=False)
    for forbidden in (
        "FUTURE_SECRET_POST_MORTEM",
        "2026-11-20",
        "2026-12-08",
        "2026-12-11",
        "HIGH_STAGNATION",
        "EBB_BREAKDOWN",
    ):
        assert forbidden not in dumped

    with pytest.raises(PermissionError):
        reader.get_post_mortem("CASE-001")

    non_blind = PitCaseReader(db_path, blind_mode=False)
    full_view = non_blind.get_case_pit_view("CASE-001", cutoff)
    assert full_view["pit_isolation"] == PIT_ISOLATION_FULL
    assert full_view["blind_mode"] is False
    assert "post_mortem" in full_view
    post_mortem = full_view["post_mortem"]
    assert isinstance(post_mortem, dict)
    assert str(post_mortem["post_mortem_summary"]).startswith("FUTURE_SECRET")
    assert all(str(r["trade_date"]) <= cutoff for r in full_view["daily_features"])
    assert non_blind.get_post_mortem("CASE-001") is not None

    override_view = reader.get_case_pit_view("CASE-001", cutoff, blind_mode=False)
    assert "post_mortem" in override_view

    with pytest.raises(KeyError):
        reader.get_case_pit_view("CASE-999", cutoff)
    with pytest.raises(ValueError):
        reader.get_case_pit_view("CASE-001", "not-a-date")


@contextmanager
def _connect_denying_post_mortem(db_path: Path) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    def authorizer(
        action: int,
        arg1: str | None,
        arg2: str | None,
        dbname: str | None,
        source: str | None,
    ) -> int:
        if action == sqlite3.SQLITE_READ and arg1 == "case_post_mortem":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    conn.set_authorizer(authorizer)
    try:
        yield conn
    finally:
        conn.close()


def test_pit_case_reader_blind_path_never_reads_post_mortem(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "case_library.sqlite"
    _build_case_db(db_path)
    monkeypatch.setattr(
        case_library,
        "_connect_readonly",
        _connect_denying_post_mortem,
    )

    reader = PitCaseReader(db_path)
    view = reader.get_case_pit_view("CASE-001", "2026-11-13")
    assert view["blind_mode"] is True
    assert "post_mortem" not in view

    non_blind = PitCaseReader(db_path, blind_mode=False)
    with pytest.raises(sqlite3.DatabaseError):
        non_blind.get_case_pit_view("CASE-001", "2026-11-13")
    with pytest.raises(sqlite3.DatabaseError):
        non_blind.get_post_mortem("CASE-001")
