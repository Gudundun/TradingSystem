"""Offline, self-contained tests for mainline Module 2 Ch-4 / M4 screening.

All financial facts, price bars and sector snapshots are synthetic fixtures
created under ``tmp_path``.  No research-workspace path or network is used.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from trading_system.screening import ch4_screening as ch4
from trading_system.screening import tech_patterns


def _connect_fin(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE standard_facts (
            secucode TEXT NOT NULL,
            report_date TEXT NOT NULL,
            standard_account TEXT NOT NULL,
            value_text TEXT NOT NULL,
            status TEXT NOT NULL,
            notice_date TEXT,
            PRIMARY KEY (secucode, report_date, standard_account)
        )
        """
    )
    return conn


def _connect_px(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE daily_prices (
            secucode TEXT NOT NULL,
            trade_date TEXT NOT NULL,
            hfq_open REAL,
            hfq_high REAL,
            hfq_low REAL,
            hfq_close REAL,
            volume REAL,
            PRIMARY KEY (secucode, trade_date)
        )
        """
    )
    return conn


def _insert_bar(
    conn: sqlite3.Connection,
    code: str,
    dt: str,
    o: float,
    h: float,
    low: float,
    c: float,
    v: float = 1000.0,
) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO daily_prices VALUES (?,?,?,?,?,?,?)",
        (code, dt, o, h, low, c, v),
    )


def _insert_fact(
    conn: sqlite3.Connection,
    code: str,
    rdate: str,
    ndate: str,
    account: str,
    value: str,
) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO standard_facts "
        "(secucode, report_date, standard_account, value_text, status, notice_date) "
        "VALUES (?,?,?,?,?,?)",
        (code, rdate, account, value, "MAPPED", ndate),
    )


@pytest.fixture(scope="module")
def rules() -> dict[str, Any]:
    return ch4.load_ch4_screening_rules()


def _good_sector() -> dict[str, Any]:
    return {"status": "PASS", "reason": "OK"}


def _good_valuation_guards() -> dict[str, Any]:
    return {
        "pe_ttm": "15.00",
        "pb_via_bps": "2.00",
        "peg": "0.50",
        "peg_status": "PEG_ATTRACTIVE",
        "pe_vs_peer_median": "0.90",
        "latest_adj_np_yoy": "0.30",
        "earnings_trend_up": True,
        "low_pe_declining_trap": False,
        "small_cap_loss_red_flag": False,
        "st_redline_reject": False,
        "ch4_flags": [],
    }


def _good_tech() -> dict[str, Any]:
    return {
        "close": "12.0",
        "ma5": "11.5",
        "ma10": "11.0",
        "ma20": "10.5",
        "ma20_slope": "0.02",
        "close_above_ma20": True,
        "ma_bull_alignment": True,
        "ma_bear_alignment": False,
        "vol_ratio_5_20": "1.20",
        "ret_5d": "0.04",
    }


def _good_ch5() -> dict[str, Any]:
    return {
        "has_active_uptrend_break_10d": False,
        "has_negative_vol_top_15d": False,
        "latest_bull_signal": {
            "pattern_id": "UPTREND_PULLBACK",
            "signal_type": "BUY_SETUP",
        },
        "latest_bear_signal": None,
    }


def test_ch4_rules_config_governance(tmp_path: Path) -> None:
    cfg = ch4.load_ch4_screening_rules()
    assert cfg["schema"] == "idea001.tiange-ch4-rules@0.1"
    assert cfg["version"] == "v3_tiange_ch4_rules"
    assert cfg["status"] == "PROPOSED"
    assert cfg["authority"] is False
    assert cfg["investment_value"] == "UNKNOWN"
    assert cfg["param_status"] == "V1_CANDIDATE_UNCALIBRATED"
    assert cfg["calibration_status"] == "V1_CANDIDATE_UNCALIBRATED"
    for section in (
        "earnings_gap",
        "valuation_and_earnings_guards",
        "crash_day_resilience",
        "buy_checklist_and_resonance",
    ):
        assert section in cfg
    assert cfg["buy_checklist_and_resonance"]["resonance_dim4_proxy_tag"] == (
        "PROXY_VOL_ONLY_NO_L2_TICK"
    )

    bad = dict(cfg)
    bad["authority"] = True
    bad_path = tmp_path / "bad_ch4_rules.json"
    bad_path.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="authority=false"):
        ch4.load_ch4_screening_rules(bad_path)


def test_load_pit_facts_excludes_same_day_notice(tmp_path: Path) -> None:
    fconn = _connect_fin(tmp_path / "fin.sqlite")
    try:
        _insert_fact(fconn, "000001.SZ", "2025-03-31", "2025-04-10", "net_profit_adjusted", "160")
        fconn.commit()
        same_day = ch4.load_pit_facts(fconn, "000001.SZ", "2025-04-10")
        assert same_day == {}
        next_day = ch4.load_pit_facts(fconn, "000001.SZ", "2025-04-11")
        assert "2025-03-31" in next_day
        assert next_day["2025-03-31"]["net_profit_adjusted"] == Decimal("160")
        assert ch4.prior_year_date("2025-03-31") == "2024-03-31"
    finally:
        fconn.close()


def test_earnings_gap_strict_pit_true_vs_fake_and_codisclosure(
    tmp_path: Path,
    rules: dict[str, Any],
) -> None:
    fconn = _connect_fin(tmp_path / "fin.sqlite")
    pconn = _connect_px(tmp_path / "px.sqlite")
    try:
        dates = [f"2025-04-{d:02d}" for d in range(8, 26)]
        for i, dt in enumerate(dates):
            _insert_bar(pconn, "000300.SH", dt, 100, 101, 99, 100 + i * 0.1)

        # Stock A: notice 2025-04-10; gap must be mapped to 2025-04-11.
        for dt in dates:
            if dt <= "2025-04-10":
                _insert_bar(pconn, "000001.SZ", dt, 10.0, 10.2, 9.8, 10.0)
            elif dt == "2025-04-11":
                _insert_bar(pconn, "000001.SZ", dt, 10.8, 11.2, 10.6, 11.0)
            else:
                _insert_bar(pconn, "000001.SZ", dt, 11.0, 11.5, 10.5, 11.3)
        _insert_fact(fconn, "000001.SZ", "2024-03-31", "2024-04-10", "net_profit_adjusted", "100")
        _insert_fact(fconn, "000001.SZ", "2025-03-31", "2025-04-10", "net_profit_adjusted", "160")
        _insert_fact(fconn, "000001.SZ", "2024-03-31", "2024-04-10", "net_profit_parent", "100")
        _insert_fact(fconn, "000001.SZ", "2025-03-31", "2025-04-10", "net_profit_parent", "160")
        # Co-disclosed annual report on the same notice date.
        _insert_fact(fconn, "000001.SZ", "2024-12-31", "2025-04-10", "net_profit_adjusted", "140")

        # Stock B: fake non-recurring gap, then partial fill and full break.
        for dt in dates:
            if dt <= "2025-04-10":
                _insert_bar(pconn, "000002.SZ", dt, 20.0, 20.0, 19.5, 20.0)
            elif dt == "2025-04-11":
                _insert_bar(pconn, "000002.SZ", dt, 21.2, 21.5, 21.0, 21.3)
            elif dt in ("2025-04-12", "2025-04-13", "2025-04-14"):
                _insert_bar(pconn, "000002.SZ", dt, 20.5, 20.8, 19.8, 20.2)
            else:
                _insert_bar(pconn, "000002.SZ", dt, 19.9, 20.0, 19.2, 19.5)
        _insert_fact(fconn, "000002.SZ", "2024-03-31", "2024-04-10", "net_profit_adjusted", "100")
        _insert_fact(fconn, "000002.SZ", "2025-03-31", "2025-04-10", "net_profit_adjusted", "105")
        _insert_fact(fconn, "000002.SZ", "2024-03-31", "2024-04-10", "net_profit_parent", "100")
        _insert_fact(fconn, "000002.SZ", "2025-03-31", "2025-04-10", "net_profit_parent", "300")

        # Stock C: notice on 2025-04-11, gap on 2025-04-11 (same day).
        # Strict PIT must map to 2025-04-12 where there is NO gap.
        for dt in dates:
            if dt <= "2025-04-10":
                _insert_bar(pconn, "000003.SZ", dt, 30.0, 30.2, 29.8, 30.0)
            elif dt == "2025-04-11":
                _insert_bar(pconn, "000003.SZ", dt, 32.0, 32.5, 31.5, 32.0)
            else:
                _insert_bar(pconn, "000003.SZ", dt, 31.8, 32.0, 31.2, 31.5)
        _insert_fact(fconn, "000003.SZ", "2024-03-31", "2024-04-10", "net_profit_adjusted", "100")
        _insert_fact(fconn, "000003.SZ", "2025-03-31", "2025-04-11", "net_profit_adjusted", "180")
        _insert_fact(fconn, "000003.SZ", "2024-03-31", "2024-04-10", "net_profit_parent", "100")
        _insert_fact(fconn, "000003.SZ", "2025-03-31", "2025-04-11", "net_profit_parent", "180")

        fconn.commit()
        pconn.commit()

        universe: dict[str, dict[str, Any]] = {
            "000001.SZ": {"code": "000001.SZ", "name": "真断层股", "industry": "半导体"},
            "000002.SZ": {"code": "000002.SZ", "name": "假断层股", "industry": "汽车"},
            "000003.SZ": {"code": "000003.SZ", "name": "同日公告股", "industry": "通信"},
        }
        res = ch4.scan_earnings_gaps(
            fin_conn=fconn,
            price_conn=pconn,
            universe=universe,
            sector_index={},
            rules=rules,
            as_of_date="2025-04-25",
        )
        assert res["status"] == "PROPOSED"
        assert res["authority"] is False
        assert res["investment_value"] == "UNKNOWN"
        assert res["pit_mapping_rule"] == "STRICT_FIRST_TRADE_DATE_GT_NOTICE_DATE"
        assert res["scan_range"] == ["2023-06-01", "2025-04-25"]

        events = res["events"]
        assert all(str(e["event_day"]) > str(e["notice_date"]) for e in events)
        by_code = {str(e["code"]): e for e in events}

        ev1 = by_code["000001.SZ"]
        assert ev1["event_day"] == "2025-04-11"
        assert ev1["event_type"] == "TRUE_EARNINGS_GAP"
        assert ev1["co_disclosed_report_dates"] == ["2024-12-31"]
        assert ev1["gap_tracking"]["+3d"] == "UNFILLED_STRONG"
        assert ev1["gap_tracking"]["+5d"] == "UNFILLED_STRONG"
        assert ev1["gap_tracking"]["+10d"] == "UNFILLED_STRONG"
        assert ev1["sector_context"] == "SECTOR_CONTEXT_UNKNOWN"

        ev2 = by_code["000002.SZ"]
        assert ev2["event_day"] == "2025-04-11"
        assert ev2["event_type"] == "FAKE_NON_RECURRING_GAP"
        assert ev2["gap_tracking"]["+3d"] == "PARTIAL_FILL_WATCH"
        assert ev2["gap_tracking"]["+5d"] == "GAP_BROKEN_ABANDON"
        assert ev2["gap_tracking"]["+10d"] == "GAP_BROKEN_ABANDON"

        ev3 = by_code["000003.SZ"]
        assert ev3["notice_date"] == "2025-04-11"
        assert ev3["event_day"] == "2025-04-12"
        assert ev3["has_upward_gap"] is False
        assert ev3["event_type"] == "EARNINGS_SURPRISE_NO_GAP"
    finally:
        fconn.close()
        pconn.close()


def test_valuation_bank_exempt_peg_traps_and_st_redline(
    rules: dict[str, Any],
) -> None:
    peer_map = {"半导体": {"peer_n": 5, "median_pe": "40.00", "sample_status": "OK"}}

    bank_res = ch4.evaluate_valuation_and_guards(
        code="600036.SH",
        name="示例银行",
        industry="银行",
        is_bank=True,
        facts={
            "2025-09-30": {"net_profit_adjusted": Decimal("100")},
            "2026-09-30": {"net_profit_adjusted": Decimal("110")},
        },
        valuation={"pe_ttm": "7.00", "pb_via_bps": "0.90", "market_cap_yi": "10000.00"},
        peer_pe_map={"银行": {"peer_n": 8, "median_pe": "6.50", "sample_status": "OK"}},
        rules=rules,
    )
    assert bank_res["peg"] is None
    assert bank_res["peg_status"] == "BANK_EXEMPT"
    assert bank_res["authority"] is False
    assert bank_res["investment_value"] == "UNKNOWN"

    # Bank checklist item 3 must switch to PB, not PEG.
    bank_checklist, _ = ch4.evaluate_buy_checklist_and_resonance(
        is_bank=True,
        sector_eval=_good_sector(),
        v3_classification={"fundamental_status": "FUND_STRONG"},
        bank_risk={"status": "BANK_PASS"},
        val_guards=bank_res,
        tech_snap=_good_tech(),
        ch5_summary=_good_ch5(),
        rules=rules,
    )
    valuation_item = next(item for item in bank_checklist["items"] if item["id"] == "3_valuation")
    assert valuation_item["status"] == "PASS"
    assert "BANK_PB_OK" in valuation_item["detail"]

    trap_res = ch4.evaluate_valuation_and_guards(
        code="000999.SZ",
        name="伪便宜股",
        industry="半导体",
        is_bank=False,
        facts={
            "2025-06-30": {"net_profit_adjusted": Decimal("100")},
            "2025-09-30": {"net_profit_adjusted": Decimal("150")},
            "2026-06-30": {"net_profit_adjusted": Decimal("80")},
            "2026-09-30": {"net_profit_adjusted": Decimal("120")},
        },
        valuation={"pe_ttm": "10.00", "pb_via_bps": "1.20", "market_cap_yi": "120.00"},
        peer_pe_map=peer_map,
        rules=rules,
    )
    assert trap_res["peg"] is None
    assert trap_res["peg_status"] == "NOT_APPLICABLE_NEG_GROWTH"
    assert trap_res["low_pe_declining_trap"] is True
    assert "LOW_PE_DECLINING_EARNINGS_TRAP" in trap_res["ch4_flags"]

    st_res = ch4.evaluate_valuation_and_guards(
        code="000888.SZ",
        name="*ST亏损",
        industry="半导体",
        is_bank=False,
        facts={
            "2024-12-31": {"net_profit_adjusted": Decimal("-50")},
            "2025-12-31": {"net_profit_adjusted": Decimal("-80")},
        },
        valuation={"pe_ttm": None, "pb_via_bps": "2.00", "market_cap_yi": "28.50"},
        peer_pe_map=peer_map,
        rules=rules,
    )
    assert st_res["small_cap_loss_red_flag"] is True
    assert st_res["st_redline_reject"] is True
    assert "EARNINGS_SEASON_SMALL_LOSS_RED_FLAG" in st_res["ch4_flags"]
    assert "ST_REDLINE_REJECT" in st_res["ch4_flags"]

    growth_res = ch4.evaluate_valuation_and_guards(
        code="000777.SZ",
        name="成长股",
        industry="半导体",
        is_bank=False,
        facts={
            "2024-09-30": {"net_profit_adjusted": Decimal("80")},
            "2025-09-30": {"net_profit_adjusted": Decimal("100")},
            "2026-09-30": {"net_profit_adjusted": Decimal("150")},
        },
        valuation={"pe_ttm": "20.00", "pb_via_bps": "3.00", "market_cap_yi": "500.00"},
        peer_pe_map=peer_map,
        rules=rules,
    )
    assert growth_res["peg_status"] == "PEG_ATTRACTIVE"
    assert growth_res["peg"] == "0.40"
    assert growth_res["earnings_trend_up"] is True


def test_compute_peer_median_pe_small_sample_flag(rules: dict[str, Any]) -> None:
    cards: dict[str, dict[str, Any]] = {
        "A": {"industry": "半导体", "valuation": {"pe_ttm": "20.00"}},
        "B": {"industry": "半导体", "valuation": {"pe_ttm": "40.00"}},
        "C": {"industry": "半导体", "valuation": {"pe_ttm": None}},
        "D": {"industry": "银行", "valuation": {"pe_ttm": "6.00"}},
        "E": {"industry": "银行", "valuation": {"pe_ttm": "8.00"}},
        "F": {"industry": "银行", "valuation": {"pe_ttm": "10.00"}},
    }
    out = ch4.compute_peer_median_pe(cards, rules)
    assert out["半导体"]["peer_n"] == 2
    assert out["半导体"]["median_pe"] == "30.00"
    assert out["半导体"]["sample_status"] == "SMALL_PEER_SAMPLE"
    assert out["银行"]["peer_n"] == 3
    assert out["银行"]["median_pe"] == "8.00"
    assert out["银行"]["sample_status"] == "OK"


def test_crash_day_resilience_threshold_and_fallback(
    tmp_path: Path,
    rules: dict[str, Any],
) -> None:
    # Fallback: no day <= -1.5%, so use worst 5 benchmark days.
    pconn = _connect_px(tmp_path / "px_fallback.sqlite")
    try:
        b_px = 100.0
        s1_px = 50.0
        s2_px = 50.0
        for i in range(25):
            dt = f"2026-11-{i + 1:02d}"
            b_ret = -0.01 if i in (5, 8, 12, 16, 20) else 0.002
            s1_ret = 0.01 if i in (5, 8, 12, 16, 20) else 0.003
            s2_ret = -0.03 if i in (5, 8, 12, 16, 20) else 0.001
            if i > 0:
                b_px *= 1 + b_ret
                s1_px *= 1 + s1_ret
                s2_px *= 1 + s2_ret
            _insert_bar(pconn, "000300.SH", dt, b_px, b_px, b_px, b_px)
            _insert_bar(pconn, "000001.SZ", dt, s1_px, s1_px, s1_px, s1_px)
            _insert_bar(pconn, "000002.SZ", dt, s2_px, s2_px, s2_px, s2_px)
        pconn.commit()

        res = ch4.compute_crash_day_resilience(
            price_conn=pconn,
            universe={
                "000001.SZ": {"code": "000001.SZ", "name": "抗跌股", "industry": "化工"},
                "000002.SZ": {"code": "000002.SZ", "name": "跟跌股", "industry": "通信"},
            },
            rules=rules,
            as_of_date="2026-11-25",
        )
        assert res["status"] == "PROPOSED"
        assert res["authority"] is False
        assert res["investment_value"] == "UNKNOWN"
        assert res["selection_mode"] == "FALLBACK_WORST_5_DAYS"
        assert res["crash_day_count"] == 5
        assert res["ranking"][0]["code"] == "000001.SZ"
        assert Decimal(res["ranking"][0]["avg_excess_ret_on_crash"]) > 0
        assert res["ranking"][0]["resilience_win_rate"] == "1.0000"
        assert res["ranking"][0]["above_ma20_after"] is True
        assert res["ranking"][1]["code"] == "000002.SZ"
    finally:
        pconn.close()

    # Threshold mode: five benchmark crashes <= -1.5%.
    pconn2 = _connect_px(tmp_path / "px_threshold.sqlite")
    try:
        b_px = 100.0
        s1_px = 50.0
        s2_px = 50.0
        crash_indices = {3, 6, 9, 12, 14}
        for i in range(16):
            dt = f"2026-10-{i + 1:02d}"
            b_ret = -0.02 if i in crash_indices else 0.005
            s1_ret = 0.01 if i in crash_indices else -0.004
            s2_ret = -0.03 if i in crash_indices else 0.001
            if i > 0:
                b_px *= 1 + b_ret
                s1_px *= 1 + s1_ret
                s2_px *= 1 + s2_ret
            _insert_bar(pconn2, "000300.SH", dt, b_px, b_px, b_px, b_px)
            _insert_bar(pconn2, "000001.SZ", dt, s1_px, s1_px, s1_px, s1_px)
            _insert_bar(pconn2, "000002.SZ", dt, s2_px, s2_px, s2_px, s2_px)
        pconn2.commit()

        res2 = ch4.compute_crash_day_resilience(
            price_conn=pconn2,
            universe={
                "000001.SZ": {"code": "000001.SZ", "name": "抗跌股", "industry": "化工"},
                "000002.SZ": {"code": "000002.SZ", "name": "跟跌股", "industry": "通信"},
            },
            rules=rules,
            as_of_date="2026-11-25",
        )
        assert res2["selection_mode"] == "THRESHOLD_LE_NEG_1_5_PCT"
        assert res2["crash_day_count"] == 5
        assert res2["ranking"][0]["code"] == "000001.SZ"
        assert Decimal(res2["ranking"][0]["avg_excess_ret_on_crash"]) > 0
    finally:
        pconn2.close()


def test_checklist_three_tiers_unknown_isolation_and_resonance(
    rules: dict[str, Any],
) -> None:
    c6, r6 = ch4.evaluate_buy_checklist_and_resonance(
        is_bank=False,
        sector_eval=_good_sector(),
        v3_classification={"fundamental_status": "FUND_STRONG"},
        bank_risk=None,
        val_guards=_good_valuation_guards(),
        tech_snap=_good_tech(),
        ch5_summary=_good_ch5(),
        rules=rules,
    )
    assert c6["tier"] == "READY_6_OF_6"
    assert c6["pass_count"] == 6
    assert c6["has_unknown_item"] is False
    assert c6["authority"] is False
    assert c6["investment_value"] == "UNKNOWN"
    assert r6["verdict"] == "FOCUS_GE4_UP"
    assert r6["up_count"] == 5
    assert r6["authority"] is False
    assert r6["investment_value"] == "UNKNOWN"
    assert r6["dim4_proxy_tag"] == "PROXY_VOL_ONLY_NO_L2_TICK"
    dim4 = r6["dimensions"][3]
    assert dim4["proxy_tag"] == "PROXY_VOL_ONLY_NO_L2_TICK"
    assert "仅量能代理（无 L2 逐笔）" in str(dim4["honest_note"])

    c5, _ = ch4.evaluate_buy_checklist_and_resonance(
        is_bank=False,
        sector_eval={"status": "UNKNOWN", "reason": "SECTOR_NOT_IN_IDEA006"},
        v3_classification={"fundamental_status": "FUND_STRONG"},
        bank_risk=None,
        val_guards=_good_valuation_guards(),
        tech_snap=_good_tech(),
        ch5_summary=_good_ch5(),
        rules=rules,
    )
    assert c5["tier"] == "LIGHT_TRIAL_5_OF_6"
    assert c5["pass_count"] == 5
    assert c5["unknown_count"] == 1
    assert c5["has_unknown_item"] is True
    assert c5["unknown_flag"] == "HAS_UNKNOWN_ITEM"
    item1 = next(item for item in c5["items"] if item["id"] == "1_industry_prosperity")
    assert item1["status"] == "UNKNOWN"

    bad_tech = {
        "close": "8.0",
        "ma5": "8.5",
        "ma10": "9.0",
        "ma20": "10.0",
        "ma20_slope": "-0.03",
        "close_above_ma20": False,
        "ma_bull_alignment": False,
        "ma_bear_alignment": True,
        "vol_ratio_5_20": "1.60",
        "ret_5d": "-0.05",
    }
    bad_ch5 = {
        "has_active_uptrend_break_10d": True,
        "has_negative_vol_top_15d": True,
        "latest_bull_signal": None,
        "latest_bear_signal": {
            "pattern_id": "DOUBLE_TOP_NECK_BREAK",
            "signal_type": "EXIT",
        },
    }
    c0, r_exit = ch4.evaluate_buy_checklist_and_resonance(
        is_bank=False,
        sector_eval={"status": "FAIL", "reason": "TOP_STAGNATION"},
        v3_classification={"fundamental_status": "FUND_RISK"},
        bank_risk=None,
        val_guards={**_good_valuation_guards(), "earnings_trend_up": False},
        tech_snap=bad_tech,
        ch5_summary=bad_ch5,
        rules=rules,
    )
    assert c0["tier"] == "NO_TOUCH"
    assert r_exit["verdict"] == "EXIT_WARN_GE3_DOWN"
    assert r_exit["down_count"] >= 3


def test_sector_radar_context_is_causal_and_optional(tmp_path: Path) -> None:
    assert ch4.load_idea006_sector_context() == {}
    assert ch4.load_idea006_sector_context(tmp_path / "missing.json") == {}
    missing = ch4.evaluate_sector_prosperity({}, "半导体", "2026-11-20")
    assert missing["status"] == "UNKNOWN"
    assert missing["reason"] == "SECTOR_NOT_IN_IDEA006_OR_NO_HISTORY"

    radar: dict[str, Any] = {
        "pilot_sectors": [
            {
                "industry": "半导体",
                "etf": "512480.SH",
                "etf_name": "半导体ETF",
                "daily": [
                    {
                        "date": "2026-11-25",
                        "proxy": {
                            "sector_above_ma20": False,
                            "tail_ebb_warning": True,
                        },
                        "top_stagnation": {"triggered": True},
                        "dominant_stage_proxy": "退潮",
                        "engine_four_state": "减弱",
                        "proxy_four_state": "减弱",
                        "scenario_states": {"breakdown_ebb": "ACTIVE"},
                        "rs20": -0.05,
                        "rs60": -0.10,
                    },
                    {
                        "date": "2026-11-10",
                        "proxy": {
                            "sector_above_ma20": True,
                            "tail_ebb_warning": False,
                        },
                        "top_stagnation": {"triggered": False},
                        "dominant_stage_proxy": "主升",
                        "engine_four_state": "增强",
                        "proxy_four_state": "增强",
                        "scenario_states": {"breakdown_ebb": "INACTIVE"},
                        "rs20": 0.05,
                        "rs60": 0.08,
                    },
                ],
            }
        ]
    }
    radar_path = tmp_path / "radar.json"
    radar_path.write_text(json.dumps(radar, ensure_ascii=False), encoding="utf-8")
    sector_index = ch4.load_idea006_sector_context(radar_path)
    assert ch4.lookup_sector_record(sector_index, "半导体", "2026-11-20") is not None
    rec = ch4.lookup_sector_record(sector_index, "半导体", "2026-11-20")
    assert rec is not None and rec["date"] == "2026-11-10"
    assert ch4.lookup_sector_record(sector_index, "半导体", "2026-11-09") is None

    as_of_20 = ch4.evaluate_sector_prosperity(sector_index, "半导体", "2026-11-20")
    assert as_of_20["status"] == "PASS"
    assert as_of_20["sector_date"] == "2026-11-10"
    as_of_25 = ch4.evaluate_sector_prosperity(sector_index, "半导体", "2026-11-25")
    assert as_of_25["status"] == "FAIL"
    assert as_of_25["reason"] == "TOP_STAGNATION"


def test_load_hfq_bars_truncates_as_of_and_flags_distortion(
    tmp_path: Path,
    rules: dict[str, Any],
) -> None:
    pconn = _connect_px(tmp_path / "px_bars.sqlite")
    try:
        for i in range(25):
            dt = f"2026-01-{i + 1:02d}"
            price = 10.0 + i * 0.1
            _insert_bar(pconn, "000001.SZ", dt, price, price + 0.1, price - 0.1, price)
        pconn.execute(
            "INSERT INTO daily_prices VALUES (?,?,?,?,?,?,?)",
            ("000002.SZ", "2026-01-02", 10.0, 10.0, 10.0, 10.0, 100.0),
        )
        pconn.execute(
            "INSERT INTO daily_prices VALUES (?,?,?,?,?,?,?)",
            ("000002.SZ", "2026-01-03", 10.0, 10.0, 10.0, 9.0, 200.0),
        )
        pconn.commit()

        bars = ch4.load_hfq_bars(pconn, "000001.SZ", "2026-01-20")
        assert len(bars) == 20
        assert bars[-1]["trade_date"] == "2026-01-20"
        assert all(str(b["trade_date"]) <= "2026-01-20" for b in bars)
        assert all(b["one_word_lock_flag"] == 0 for b in bars)

        limit_bars = ch4.load_hfq_bars(pconn, "000002.SZ")
        assert len(limit_bars) == 2
        assert limit_bars[0]["one_word_lock_flag"] == 1
        assert limit_bars[0]["tech_distortion_flag"] == "DISTORTED_BY_LIMIT_LOCK"
        assert limit_bars[1]["limit_down_flag"] == 1

        bars_full = ch4.load_hfq_bars(pconn, "000001.SZ")
        assert len(bars_full) == 25
        snap = ch4.compute_technical_snapshot(bars_full, rules)
        assert snap["close_above_ma20"] is True
        assert snap["ma_bull_alignment"] is True
        assert snap["ma20_slope"] is not None
        assert Decimal(str(snap["ma20_slope"])) > 0
        assert snap["vol_ratio_5_20"] == "1.0000"
        assert Decimal(str(snap["ret_5d"])) > 0

        empty_snap = ch4.compute_technical_snapshot([], rules)
        assert empty_snap["close"] is None
        assert empty_snap["ma20"] is None
    finally:
        pconn.close()


def _bar(
    d: str,
    o: float,
    h: float,
    low: float,
    c: float,
    v: float = 1000.0,
) -> dict[str, Any]:
    return {
        "trade_date": d,
        "hfq_open": o,
        "hfq_high": h,
        "hfq_low": low,
        "hfq_close": c,
        "volume": v,
        "one_word_lock_flag": 0,
        "limit_down_flag": 0,
        "tech_distortion_flag": "CLEAN",
    }


def _trading_dates(n: int, start: str = "2025-01-06") -> list[str]:
    cur = date.fromisoformat(start)
    out: list[str] = []
    while len(out) < n:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


def test_run_ch5_patterns_for_stock_uses_mainline_engine(
    rules: dict[str, Any],
) -> None:
    mod, cfg = ch4.load_ch5_pattern_engine()
    assert mod is tech_patterns
    assert cfg["authority"] is False
    alias_mod, alias_cfg = ch4.load_idea012_engine()
    assert alias_mod is tech_patterns
    assert alias_cfg["authority"] is False

    ds = _trading_dates(75)
    bars: list[dict[str, Any]] = []
    for i in range(50):
        c = 10.0 + (0.2 if i % 2 == 0 else -0.2)
        bars.append(_bar(ds[i], c, 10.40, 9.60, c, 1000.0))
    bars.append(_bar(ds[50], 10.35, 10.85, 10.30, 10.80, 2500.0))
    bars.append(_bar(ds[51], 10.75, 10.78, 10.50, 10.60, 750.0))
    bars.append(_bar(ds[52], 10.55, 10.58, 10.05, 10.10, 1600.0))

    summary = ch4.run_ch5_patterns_for_stock(
        bars,
        code="000001.SZ",
        rules=rules,
    )
    assert summary["status"] == "PROPOSED"
    assert summary["authority"] is False
    assert summary["investment_value"] == "UNKNOWN"
    assert summary["total_signals_260d"] > 0
    assert summary["latest_bull_signal"] is not None
    assert summary["latest_bull_signal"]["pattern_id"] in {
        "PLATFORM_BREAKOUT",
        "PLATFORM_PULLBACK_OK",
    }
    assert str(summary["stop_price_source"]).startswith("CH5:")
    assert summary["recommended_stop_price_hfq"] is not None

    # Uptrend break within the recent window must be flagged as active.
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
    up_bars = [_bar(ds[i], p, p + 0.15, p - 0.10, p, 1000.0) for i, p in enumerate(prices)]
    up_bars.append(_bar(ds[39], 11.60, 11.80, 11.55, 11.75, 700.0))
    up_bars.append(_bar(ds[40], 11.70, 11.75, 11.25, 11.30, 1900.0))
    up_summary = ch4.run_ch5_patterns_for_stock(
        up_bars,
        code="000002.SZ",
        rules=rules,
    )
    assert up_summary["has_active_uptrend_break_10d"] is True

    empty = ch4.run_ch5_patterns_for_stock([], code="000001.SZ", rules=rules)
    assert empty["total_signals_260d"] == 0
    assert empty["recommended_stop_price_hfq"] is None
    assert empty["stop_price_source"] == "UNAVAILABLE"
    assert empty["authority"] is False
