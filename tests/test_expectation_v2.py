"""Offline acceptance tests for the IDEA-005 V2 mainline port (Batch 5 · PR-B5-1).

Zero network / database writes; every fixture is synthesized locally and the
only repository files read are the bundled V2 config and package sources.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from trading_system.research_audit.expectation_engine import InputContractError
from trading_system.research_audit.expectation_journal import (
    append_journal_entry,
    build_frozen_entry,
    evaluate_frozen_expectations,
    verify_entry_integrity,
)
from trading_system.research_audit.expectation_ports import (
    ContextAnchorBundle,
    ExpectationSignalEvent,
    ForecastVintageRecord,
    LocalSnapshotContextAdapter,
    NoticeAndManualExpectationAdapter,
    NullFreeConsensusAdapter,
    deduplicate_and_pit_filter_signals,
    extract_pct_range_from_text,
    validate_consensus_vintages,
)
from trading_system.research_audit.expectation_v2 import (
    DEFAULT_FORBIDDEN_TERMS,
    DEFAULT_V2_CONFIG_PATH,
    audit_event_reaction_quadrant,
    build_v2_security_report,
    build_v2_workbench,
    compute_macro_anchored_k,
    evaluate_dividend_ddm_view,
    load_v2_config,
    scan_forbidden_terms,
)
from trading_system.research_audit.expectation_workbench import assert_price_basis
from trading_system.stock_diagnosis import DiagnosisInputBundle, run_stock_diagnosis
from trading_system.stock_diagnosis.v2_evaluators import (
    evaluate_expectation_v2_for_l4,
    evaluate_ondemand_fundamentals,
)

WORKSPACE = Path(__file__).resolve().parents[1]
AUDIT_DIR = WORKSPACE / "src" / "trading_system" / "research_audit"
EXPECTED_CONFIG_LF_SHA256 = "16ac0df27fa444bc19ebc992d248357be734ba31ca2a91b856eb2501343bcf92"
EXPECTED_PARAMETER_DEBT_PARAMS = {
    "macro_anchor.equity_risk_premium_candidate",
    "ddm_dividend.min_dividend_yield",
    "reaction_quadrant.sue_positive_min",
    "reaction_quadrant.car_positive_min",
    "reaction_quadrant.high_volume_ratio",
    "guidance.recent_highlight_days",
}
EXPECTED_BASELINE_DIAGNOSIS_SHA256 = (
    "b977fef320bf4c91e0549b9c9f09a3b5bf2cbf1154417494f27f02f307260c81"
)


# ---------------------------------------------------------------------------
# Local fixture builders (pure offline)
# ---------------------------------------------------------------------------


def _config() -> Any:
    return load_v2_config(DEFAULT_V2_CONFIG_PATH)


def _weekday_series(start: str, count: int) -> list[str]:
    current = date.fromisoformat(start)
    days: list[str] = []
    while len(days) < count:
        if current.weekday() < 5:
            days.append(current.isoformat())
        current += timedelta(days=1)
    return days


def _clean_bars(start: str, count: int, *, base: float = 40.0) -> list[dict[str, Any]]:
    bars: list[dict[str, Any]] = []
    for index, day in enumerate(_weekday_series(start, count)):
        close = base + 0.02 * ((index % 4) - 1.5)
        bars.append(
            {
                "date": day,
                "open": close - 0.01,
                "high": close + 0.05,
                "low": close - 0.05,
                "close": close,
                "volume": 1000.0 + float(index % 5) * 10.0,
            }
        )
    return bars


def _index_bars(bars: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"date": bar["date"], "close": 4000.0 + 0.5 * float(index % 5)}
        for index, bar in enumerate(bars)
    ]


def _stock_financials() -> list[dict[str, Any]]:
    rows: list[tuple[str, str, str, float, float, float, float]] = [
        ("2024-03-31", "一季报", "2024-04-20", 10.0, 18.0, 12.0, 8.0),
        ("2024-06-30", "中报", "2024-08-20", 21.0, 18.4, 12.5, 9.0),
        ("2024-09-30", "三季报", "2024-10-20", 33.0, 18.8, 12.8, 10.0),
        ("2024-12-31", "年报", "2025-03-20", 47.0, 19.1, 13.0, 11.0),
        ("2025-03-31", "一季报", "2025-04-20", 11.0, 19.4, 13.2, 12.0),
        ("2025-06-30", "中报", "2025-08-20", 23.0, 19.6, 13.4, 13.0),
        ("2025-09-30", "三季报", "2025-10-20", 36.0, 19.8, 13.8, 14.0),
        ("2025-12-31", "年报", "2026-03-20", 51.0, 20.0, 14.2, 15.0),
        ("2026-03-31", "一季报", "2026-04-20", 14.0, 20.2, 14.4, 16.0),
        ("2026-06-30", "中报", "2026-08-20", 30.0, 20.4, 14.6, 17.0),
        ("2026-09-30", "三季报", "2026-10-20", 47.0, 20.6, 14.8, 18.0),
    ]
    return [
        {
            "report_date": report_date,
            "report_type": report_type,
            "notice_date": notice_date,
            "parent_net_profit": parent_np,
            "bps": bps,
            "roe_weighted": roe,
            "net_profit_yoy": yoy,
        }
        for report_date, report_type, notice_date, parent_np, bps, roe, yoy in rows
    ]


def _guidance_rows() -> list[dict[str, Any]]:
    return [
        {
            "notice_date": "2026-07-15",
            "report_date": "2026-06-30",
            "predict_type": "略增",
            "predict_content": "预计归母净利润同比增长 27% 至 37%",
            "add_amp_lower": 27.0,
            "add_amp_upper": 37.0,
        }
    ]


def _dividend_rows() -> list[dict[str, Any]]:
    return [
        {
            "report_date": "2025-12-31",
            "ex_dividend_date": "2026-07-10",
            "pretax_bonus_per_10_rmb": 20.0,
            "assign_progress": "实施完毕",
        }
    ]


def _stock_entry() -> dict[str, Any]:
    bars = _clean_bars("2026-01-05", 255, base=40.0)
    return {
        "symbol": "603659.SH",
        "name": "璞泰来",
        "kind": "STOCK",
        "group": "TEST_STOCK",
        "role": "RESEARCH",
        "sector": "锂电材料",
        "supply_ledger_sector": "化工",
        "snapshot": {
            "price_unadjusted": 40.0,
            "total_shares": 100.0,
            "pe_ttm": 64.5,
            "pb": 1.94,
            "turnover_rate_pct": 1.8,
        },
        "bars": bars,
        "financials": _stock_financials(),
        "guidance": _guidance_rows(),
        "dividends": _dividend_rows(),
    }


def _bank_entry() -> dict[str, Any]:
    bars = _clean_bars("2026-01-05", 255, base=35.0)
    return {
        "symbol": "600036.SH",
        "name": "招商银行",
        "kind": "FINANCIAL",
        "group": "TEST_BANK",
        "role": "RESEARCH",
        "sector": "银行",
        "supply_ledger_sector": "银行",
        "snapshot": {
            "price_unadjusted": 35.0,
            "total_shares": 100.0,
            "pe_ttm": 6.5,
            "pb": 0.8,
            "turnover_rate_pct": 0.4,
        },
        "bars": bars,
        "financials": _stock_financials(),
        "guidance": [],
        "dividends": _dividend_rows(),
    }


def _etf_entry() -> dict[str, Any]:
    bars = _clean_bars("2026-01-05", 255, base=1.2)
    return {
        "symbol": "159792.SZ",
        "name": "港股通互联网ETF",
        "kind": "ETF",
        "group": "TEST_ETF",
        "role": "RESEARCH",
        "sector": "港股互联网主题ETF",
        "supply_ledger_sector": None,
        "snapshot": {"price_unadjusted": 1.2, "turnover_rate_pct": 2.5},
        "bars": bars,
        "financials": [],
        "guidance": [],
        "dividends": [],
    }


def _v2_cache() -> dict[str, Any]:
    return {
        "securities": {
            "603659.SH": _stock_entry(),
            "600036.SH": _bank_entry(),
            "159792.SZ": _etf_entry(),
        },
        "index": {"bars": _index_bars(_clean_bars("2026-01-05", 255, base=4000.0))},
    }


def _f10_bundle(*, is_bank: bool = False) -> dict[str, Any]:
    main_rows: list[dict[str, Any]] = []
    for financial in _stock_financials():
        main_rows.append(
            {
                "report_date": financial["report_date"],
                "report_type": financial["report_type"],
                "notice_date": financial["notice_date"],
                "parent_net_profit": financial["parent_net_profit"],
                "parent_net_profit_yoy": financial["net_profit_yoy"] / 100.0,
                "bps": financial["bps"],
                "roe_weighted": financial["roe_weighted"],
                "total_shares": 100.0,
                "eps_basic": financial["parent_net_profit"] / 100.0,
            }
        )
    return {
        "schema": "stock.diagnosis.f10_bundle@1",
        "code": "600036" if is_bank else "603659",
        "secucode": "600036.SH" if is_bank else "603659.SH",
        "observed_at": "2026-12-24",
        "is_bank": is_bank,
        "company_profile": {
            "org_name": "招商银行" if is_bank else "璞泰来",
            "industry_csrc1": "货币金融服务" if is_bank else "专用设备制造业",
            "pilot_supply_industry": "银行" if is_bank else "化工",
        },
        "main_indicators": main_rows,
        "balance_sheet": [],
        "income_statement": [],
        "cashflow_statement": [],
        "bank_indicators": [],
        "supply_events": {
            "forecasts": {
                "pit_mode": "PIT_STRICT_NOTICE_DATE",
                "endpoint_status": "OK",
                "rows": _guidance_rows() if not is_bank else [],
            }
        },
    }


def _diagnosis_bundle() -> DiagnosisInputBundle:
    bars = [
        {
            "trade_date": day,
            "open": 40.0,
            "high": 40.6,
            "low": 39.4,
            "close": 40.0 + 0.05 * float(index % 3),
            "volume": 1000000.0,
            "amount": 40_000_000.0,
        }
        for index, day in enumerate(_weekday_series("2026-10-01", 60))
    ]
    return DiagnosisInputBundle(
        code="603659",
        canonical="603659.SH",
        name="测试股票",
        as_of_date="2026-12-25",
        price_basis="TDX_UNADJUSTED",
        daily_bars=bars,
        quote_snapshot={"industry": "专用设备制造业", "close": 40.0, "pe_ttm": 64.5, "pb": 1.94},
        input_provenance={"test_fixture": "offline_synthetic"},
        ondemand_f10=_f10_bundle(),
        announcements=[
            {"id": "A1", "date": "2026-12-01", "title": "关于以集中竞价方式回购股份的公告"}
        ],
        news_catalysts=[],
    )


# ---------------------------------------------------------------------------
# 1. Config, governance and source-text hygiene
# ---------------------------------------------------------------------------


def test_v2_config_lf_sha256_governance_and_parameter_debt_ledger() -> None:
    assert DEFAULT_V2_CONFIG_PATH == AUDIT_DIR / "configs" / "v2_expectation_workbench.json"
    raw_bytes = DEFAULT_V2_CONFIG_PATH.read_bytes()
    lf_bytes = raw_bytes.replace(b"\r\n", b"\n")
    assert hashlib.sha256(lf_bytes).hexdigest() == EXPECTED_CONFIG_LF_SHA256
    payload: dict[str, Any] = json.loads(lf_bytes.decode("utf-8"))
    assert payload["status"] == "PROPOSED"
    assert payload["authority"] is False
    assert payload["investment_value"] == "UNKNOWN"
    assert payload["calibration_status"] == "V1_CANDIDATE_UNCALIBRATED"
    assert payload["param_status"] == "V1_CANDIDATE_UNCALIBRATED"
    assert payload["live_execution_blocked"] is True
    assert payload["broker_connected"] is False
    ledger: list[dict[str, Any]] = payload["parameter_debt_ledger"]
    assert len(ledger) == 6
    assert {str(entry["param"]) for entry in ledger} == EXPECTED_PARAMETER_DEBT_PARAMS
    assert all(entry["status"] == "V1_CANDIDATE_UNCALIBRATED" for entry in ledger)
    assert tuple(payload["guards"]["forbidden_terms"]) == DEFAULT_FORBIDDEN_TERMS
    assert len(DEFAULT_FORBIDDEN_TERMS) == 8


def test_source_files_and_this_test_have_zero_literal_forbidden_terms() -> None:
    paths = [
        AUDIT_DIR / "expectation_ports.py",
        AUDIT_DIR / "expectation_journal.py",
        AUDIT_DIR / "expectation_v2.py",
        Path(__file__),
    ]
    for path in paths:
        text = path.read_text(encoding="utf-8")
        for term in DEFAULT_FORBIDDEN_TERMS:
            assert term not in text, f"{term!r} leaked into {path.name}"


# ---------------------------------------------------------------------------
# 2. Port 1: ExternalConsensusPort
# ---------------------------------------------------------------------------


def test_null_consensus_adapter_always_not_testable() -> None:
    adapter = NullFreeConsensusAdapter()
    res = adapter.fetch_vintages("603659.SH", as_of_date="2026-12-25")
    assert res.status == "NOT_TESTABLE"
    assert res.reason == "NO_FREE_HISTORICAL_CONSENSUS"
    assert res.records == ()


def test_validate_consensus_vintages_enforces_caliber_and_pit() -> None:
    records = [
        ForecastVintageRecord(
            "603659.SH", "A1", "BrokerA", "2026-12-10", "DATE", 2026, "CNY", "BASIC", 1.50
        ),
        ForecastVintageRecord(
            "603659.SH", "A2", "BrokerB", "2026-12-25", "DATE", 2026, "CNY", "BASIC", 1.60
        ),
        ForecastVintageRecord(
            "603659.SH", "A3", "BrokerC", "2026-12-26", "DATE", 2026, "CNY", "BASIC", 1.70
        ),
        ForecastVintageRecord(
            "603659.SH", "A4", "BrokerD", "2026-12-01", "DATE", 2027, "CNY", "BASIC", 1.80
        ),
        ForecastVintageRecord(
            "603659.SH", "A5", "BrokerE", "2026-12-01", "DATE", 2026, "USD", "BASIC", 1.80
        ),
        ForecastVintageRecord(
            "603659.SH", "A6", "BrokerF", "2026-12-01", "DATE", 2026, "CNY", "DILUTED", 1.80
        ),
        ForecastVintageRecord(
            "002384.SZ", "A7", "BrokerG", "2026-12-01", "DATE", 2026, "CNY", "BASIC", 1.80
        ),
    ]
    out = validate_consensus_vintages(
        records,
        expected_symbol="603659.SH",
        expected_fiscal_year=2026,
        expected_currency="CNY",
        expected_eps_basis="BASIC",
        as_of_date="2026-12-25",
    )
    assert out["kept_count"] == 1
    assert out["kept"][0].analyst_id == "A1"
    assert out["rejected_count"] == 6
    reasons = {row["reason"] for row in out["rejected"]}
    assert {
        "PIT_EXCLUDED_ON_OR_AFTER_CUTOFF",
        "FISCAL_YEAR_MISMATCH",
        "CURRENCY_MISMATCH",
        "EPS_BASIS_MISMATCH",
        "SYMBOL_MISMATCH",
    }.issubset(reasons)


# ---------------------------------------------------------------------------
# 3. Port 2: NewsExpectationPort (guidance + deduplication + strict PIT)
# ---------------------------------------------------------------------------


def test_news_port_dedup_prefers_official_and_blocks_future() -> None:
    events = [
        ExpectationSignalEvent(
            event_id="news_1",
            symbol="002384.SZ",
            published_at="2026-07-11",
            report_period="2026-06-30",
            source_tier="UNVERIFIED_PUBLIC_FEED",
            source_name="media_reprint_1",
            verified=False,
            dedup_group_id="GUIDANCE|002384.SZ|2026-06-30|预增",
            catalyst_type="COMPANY_GUIDANCE",
            title="媒体转载预告",
            direction="POSITIVE",
        ),
        ExpectationSignalEvent(
            event_id="official_1",
            symbol="002384.SZ",
            published_at="2026-07-12",
            report_period="2026-06-30",
            source_tier="OFFICIAL_DISCLOSURE",
            source_name="eastmoney.RPT_PUBLIC_OP_NEWPREDICT",
            verified=False,
            dedup_group_id="GUIDANCE|002384.SZ|2026-06-30|预增",
            catalyst_type="COMPANY_GUIDANCE",
            title="正式公告预告",
            direction="POSITIVE",
        ),
        ExpectationSignalEvent(
            event_id="same_day_pit",
            symbol="002384.SZ",
            published_at="2026-12-25",
            report_period="2026-12-31",
            source_tier="OFFICIAL_DISCLOSURE",
            source_name="eastmoney",
            verified=False,
            dedup_group_id="GUIDANCE|002384.SZ|2026-12-31|预增",
            catalyst_type="COMPANY_GUIDANCE",
            title="当日截点应剔除",
            direction="POSITIVE",
        ),
    ]
    kept, dedup_dropped, pit_excluded = deduplicate_and_pit_filter_signals(
        events, as_of_date="2026-12-25"
    )
    assert len(kept) == 1
    assert kept[0].event_id == "official_1"
    assert kept[0].source_tier == "OFFICIAL_DISCLOSURE"
    assert dedup_dropped == 1
    assert pit_excluded == 1


def test_extract_pct_range_from_text_handles_increase_and_decrease() -> None:
    lo1, hi1 = extract_pct_range_from_text("预计归母净利润同比增长 40.5% 至 65.0%")
    assert lo1 == pytest.approx(0.405)
    assert hi1 == pytest.approx(0.65)
    lo2, hi2 = extract_pct_range_from_text("预计净利润同比下降 15% 至 30%")
    assert lo2 == pytest.approx(-0.30)
    assert hi2 == pytest.approx(-0.15)


def test_notice_adapter_marks_company_guidance_and_parses_amplitudes() -> None:
    adapter = NoticeAndManualExpectationAdapter(
        guidance_by_symbol={
            "603659.SH": [
                {
                    "notice_date": "2026-07-15",
                    "report_date": "2026-06-30",
                    "predict_type": "略增",
                    "predict_content": "预计归母净利润同比增长 27% 至 37%",
                    "add_amp_lower": 27.0,
                    "add_amp_upper": 37.0,
                }
            ]
        }
    )
    res = adapter.fetch_signals("603659.SH", as_of_date="2026-12-25")
    assert res.status == "AVAILABLE"
    assert len(res.events) == 1
    ev = res.events[0]
    assert ev.catalyst_type == "COMPANY_GUIDANCE"
    assert ev.yoy_low == pytest.approx(0.27)
    assert ev.yoy_high == pytest.approx(0.37)
    assert ev.direction == "POSITIVE"


# ---------------------------------------------------------------------------
# 4. Port 3: ContextAnchorPort & macro-anchored k (10Y unit conversion)
# ---------------------------------------------------------------------------


def test_context_adapter_gracefully_degrades_when_files_missing(tmp_path: Path) -> None:
    adapter = LocalSnapshotContextAdapter(
        macro_path=tmp_path / "missing_macro.json",
        supply_ledger_path=tmp_path / "missing_supply.json",
        wyckoff_path=tmp_path / "missing_wyckoff.json",
        screening_v4_path=tmp_path / "missing_screen.json",
    )
    ctx = adapter.load_context("603659.SH", as_of_date="2026-12-25", supply_sector="化工")
    assert ctx.macro_status == "UNKNOWN"
    assert ctx.rf_10y is None
    assert ctx.supply_status == "UNKNOWN"
    assert ctx.wyckoff_status == "UNKNOWN"

    cfg = _config()
    mk = compute_macro_anchored_k(ctx, cfg)
    assert mk["status"] == "STATIC_FALLBACK"
    assert mk["k_anchor"] == pytest.approx(0.09)


def test_local_snapshot_normalizes_10y_pct_and_labels_unsigned_supply(tmp_path: Path) -> None:
    macro = {
        "latest": {
            "date": "2026-12-24",
            "cn_10y": 1.4908,
            "erp_earnings": 6.2381,
            "erp_earnings_pctl_5y": 0.72,
        }
    }
    supply = {
        "industries": {
            "化工": {
                "supply_stage": "NEARING_BALANCE",
                "supply_stage_label_cn": "接近平衡",
                "balance_quarter_label": "2027Q2",
                "human_signoff": False,
            }
        }
    }
    macro_path = tmp_path / "macro.json"
    supply_path = tmp_path / "supply.json"
    macro_path.write_text(json.dumps(macro, ensure_ascii=False), encoding="utf-8")
    supply_path.write_text(json.dumps(supply, ensure_ascii=False), encoding="utf-8")
    adapter = LocalSnapshotContextAdapter(
        macro_path=macro_path,
        supply_ledger_path=supply_path,
        wyckoff_path=tmp_path / "missing_wyckoff.json",
        screening_v4_path=tmp_path / "missing_screen.json",
    )
    ctx = adapter.load_context("603659.SH", as_of_date="2026-12-25", supply_sector="化工")
    assert ctx.macro_status == "AVAILABLE"
    assert ctx.rf_10y == pytest.approx(0.014908)
    assert ctx.erp_earnings == pytest.approx(0.062381)
    assert ctx.supply_status == "UNVERIFIED_TEMPLATE"
    assert ctx.supply_signed_off is False
    cfg = _config()
    mk = compute_macro_anchored_k(ctx, cfg)
    assert mk["status"] == "MACRO_ANCHORED"
    assert mk["k_anchor"] == pytest.approx(0.014908 + 0.065, abs=1e-6)

    # PIT: a macro snapshot dated after the cutoff must not be used.
    ctx_pit = adapter.load_context("603659.SH", as_of_date="2026-12-20", supply_sector="化工")
    assert ctx_pit.macro_status == "UNKNOWN"
    assert ctx_pit.rf_10y is None


def test_macro_anchored_k_uses_10y_bond_yield_plus_erp() -> None:
    cfg = _config()
    ctx = ContextAnchorBundle(
        symbol="603659.SH",
        as_of_date="2026-12-25",
        macro_status="AVAILABLE",
        rf_10y=0.015,
        erp_earnings=0.062,
        erp_pctl_5y=0.72,
        macro_date="2026-12-24",
        supply_status="UNVERIFIED_TEMPLATE",
        supply_sector="化工",
        supply_stage="NEARING_BALANCE",
        supply_stage_cn="接近平衡",
        balance_quarter_label="2027Q2",
        supply_signed_off=False,
        wyckoff_status="UNKNOWN",
        wyckoff_as_of=None,
        wyckoff_state_cn=None,
        wyckoff_position=None,
        wyckoff_position_label=None,
        wyckoff_latest_bar_code=None,
        wyckoff_latest_bar_label=None,
        wyckoff_hard_supply_direction=None,
        wyckoff_hard_supply_summary=None,
        earnings_gap_status="UNKNOWN",
    )
    mk = compute_macro_anchored_k(ctx, cfg)
    assert mk["status"] == "MACRO_ANCHORED"
    assert mk["k_anchor"] == pytest.approx(0.08, abs=1e-6)


# ---------------------------------------------------------------------------
# 5. Branch B2-b: pre-frozen personal expectation journal
# ---------------------------------------------------------------------------


def test_journal_integrity_tamper_detection_and_pit_isolation(tmp_path: Path) -> None:
    jpath = tmp_path / "journal.json"
    entry = build_frozen_entry(
        entry_id="U-603659-R1",
        symbol="603659.SH",
        name="璞泰来",
        frozen_at="2026-12-10",
        target_period="2026-2030_5Y",
        metric_type="EPS_GROWTH_5Y",
        expected_low=0.12,
        expected_high=0.25,
        thesis_drivers=["稼动率回升"],
        falsifiers=["毛利率创新低"],
        origin="USER_SIGNED",
    )
    entry_future = build_frozen_entry(
        entry_id="U-603659-FUTURE",
        symbol="603659.SH",
        name="璞泰来",
        frozen_at="2026-12-30",
        target_period="2026-2030_5Y",
        metric_type="EPS_GROWTH_5Y",
        expected_low=0.30,
        expected_high=0.40,
        thesis_drivers=["未来回填测试"],
        falsifiers=["否证"],
        origin="USER_SIGNED",
    )
    append_journal_entry(jpath, entry)
    with pytest.raises(InputContractError):
        append_journal_entry(jpath, entry)

    tampered = dict(entry.to_dict())
    tampered["expected_high"] = 0.99
    assert not verify_entry_integrity(tampered)

    res = evaluate_frozen_expectations(
        [entry.to_dict(), entry_future.to_dict(), tampered],
        symbol="603659.SH",
        as_of_date="2026-12-25",
        implied_interval=(-0.10, 0.28),
        actual_value=0.18,
    )
    assert res["status"] == "USER_SIGNED_ACTIVE"
    assert res["pit_excluded_count"] == 1
    assert res["tampered_rejected_count"] == 1
    assert res["comparison_vs_implied"]["relation"] == "OVERLAPPING_INCONCLUSIVE"
    assert res["comparison_vs_actual"]["within_frozen_interval"] is True


def test_journal_never_promotes_demo_template_to_user_signed() -> None:
    demo = build_frozen_entry(
        entry_id="DEMO-1",
        symbol="603659.SH",
        name="璞泰来",
        frozen_at="2026-12-01",
        target_period="2026-2030_5Y",
        metric_type="EPS_GROWTH_5Y",
        expected_low=0.10,
        expected_high=0.20,
        thesis_drivers=["模板驱动"],
        falsifiers=["模板否证"],
        origin="SYNTHETIC_DEMO_TEMPLATE",
    ).to_dict()
    strict_res = evaluate_frozen_expectations(
        [demo], symbol="603659.SH", as_of_date="2026-12-25", allow_demo_templates=False
    )
    assert strict_res["status"] == "NO_USER_FROZEN_FORECAST"
    assert strict_res["active_entry"] is None

    demo_res = evaluate_frozen_expectations(
        [demo], symbol="603659.SH", as_of_date="2026-12-25", allow_demo_templates=True
    )
    assert demo_res["status"] == "DEMO_TEMPLATE_ONLY"
    assert demo_res["active_entry"]["origin"] == "SYNTHETIC_DEMO_TEMPLATE"


# ---------------------------------------------------------------------------
# 6. Reverse DDM, 4-quadrant reaction audit, basis guards, forbidden terms
# ---------------------------------------------------------------------------


def test_dividend_ddm_auxiliary_view_exact_gordon() -> None:
    cfg = _config()
    divs = [
        {
            "report_date": "2025-12-31",
            "ex_dividend_date": "2026-07-10",
            "pretax_bonus_per_10_rmb": 20.0,
            "assign_progress": "实施完毕",
        },
        {
            "report_date": "2026-12-31",
            "ex_dividend_date": "2026-12-26",
            "pretax_bonus_per_10_rmb": 10.0,
            "assign_progress": "预案",
        },
    ]
    res = evaluate_dividend_ddm_view(
        divs, 40.0, as_of_date="2026-12-25", k_reference=0.08, config=cfg
    )
    assert res["status"] == "COMPUTED_AUXILIARY"
    assert res["trailing_12m_dps"] == pytest.approx(2.0)
    assert res["dividend_yield"] == pytest.approx(0.05)
    assert res["implied_dividend_growth"] == pytest.approx((0.08 - 0.05) / 1.05, abs=1e-5)


def test_reaction_quadrant_detects_good_news_priced_in_and_positive_confirmed() -> None:
    cfg = _config()
    bars: list[dict[str, Any]] = []
    for index in range(25):
        day = f"2026-10-{index + 1:02d}"
        bars.append(
            {
                "date": day,
                "open": 10.0,
                "high": 10.2,
                "low": 9.9,
                "close": 10.0,
                "volume": 1000.0,
            }
        )
    bars.append(
        {
            "date": "2026-10-26",
            "open": 10.8,
            "high": 10.9,
            "low": 10.1,
            "close": 10.2,
            "volume": 2500.0,
        }
    )
    q1 = audit_event_reaction_quadrant(
        bars, notice_date="2026-10-25", fundamental_signal="POSITIVE", car_value=-0.025, config=cfg
    )
    assert q1["quadrant"] == "GOOD_NEWS_PRICED_IN_WARN"
    assert "HIGH_VOL_FADE_OR_LONG_UPPER_SHADOW" in q1["volume_price_flags"]

    bars[-1] = {
        "date": "2026-10-26",
        "open": 10.5,
        "high": 10.9,
        "low": 10.45,
        "close": 10.85,
        "volume": 1800.0,
    }
    q2 = audit_event_reaction_quadrant(
        bars, notice_date="2026-10-25", fundamental_signal="POSITIVE", car_value=0.045, config=cfg
    )
    assert q2["quadrant"] == "POSITIVE_SURPRISE_CONFIRMED"
    assert q2["true_upward_gap"] is True


def test_price_basis_guard_blocks_hfq_unadjusted_mixing() -> None:
    assert_price_basis("UNADJUSTED", "VALUATION")
    assert_price_basis("HFQ", "RETURN")
    with pytest.raises(InputContractError):
        assert_price_basis("HFQ", "VALUATION")
    with pytest.raises(InputContractError):
        assert_price_basis("UNADJUSTED", "RETURN")


def test_forbidden_term_scanner_catches_actor_words() -> None:
    actor_terms = "\u4e3b\u529b\u51fa\u8d27\u75d5\u8ff9"
    hits = scan_forbidden_terms({"note": f"此处疑似有{actor_terms}"}, DEFAULT_FORBIDDEN_TERMS)
    assert len(hits) >= 2
    clean = scan_forbidden_terms({"note": "放量冲高回落，承接偏弱"}, DEFAULT_FORBIDDEN_TERMS)
    assert clean == []


# ---------------------------------------------------------------------------
# 7. End-to-end synthetic workbench: stock / bank / ETF guards
# ---------------------------------------------------------------------------


def test_v2_workbench_stock_bank_etf_guards_guidance_and_zero_forbidden_terms() -> None:
    cfg = _config()
    journal_entry = build_frozen_entry(
        entry_id="U-603659-R1",
        symbol="603659.SH",
        name="璞泰来",
        frozen_at="2026-12-10",
        target_period="2026-2030_5Y",
        metric_type="EPS_GROWTH_5Y",
        expected_low=0.12,
        expected_high=0.25,
        thesis_drivers=["稼动率回升"],
        falsifiers=["毛利率创新低"],
        origin="USER_SIGNED",
    ).to_dict()
    payload = build_v2_workbench(_v2_cache(), cfg, journal_entries=[journal_entry])
    assert payload["status"] == "PROPOSED"
    assert payload["authority"] is False
    assert payload["investment_value"] == "UNKNOWN"
    assert payload["param_status"] == "V1_CANDIDATE_UNCALIBRATED"
    assert payload["live_execution_blocked"] is True
    assert payload["broker_connected"] is False
    assert payload["n_securities"] == 3
    assert payload["summary"]["branch_a_all_not_testable"] is True
    assert payload["summary"]["all_hfq_zero_gaps"] is True
    assert payload["forbidden_term_audit"]["passed"] is True
    assert scan_forbidden_terms(payload, DEFAULT_FORBIDDEN_TERMS) == []

    secs: dict[str, Any] = payload["securities"]
    stock = secs["603659.SH"]
    assert stock["kind"] == "STOCK"
    assert stock["branch_a"]["status"] == "NOT_TESTABLE"
    assert stock["branch_c"]["guard"] is None
    assert stock["branch_c"]["model"] == "TWO_STAGE_EPS_FCFE"
    assert stock["branch_c"]["macro_anchor"]["status"] == "STATIC_FALLBACK"
    assert stock["branch_b2a_guidance"]["identity"] == "COMPANY_GUIDANCE"
    assert stock["branch_b2a_guidance"]["not_market_consensus"] is True
    assert stock["branch_b2a_guidance"]["guidance_count"] == 1
    latest_guidance = stock["branch_b2a_guidance"]["latest_guidance"]
    assert latest_guidance["yoy_low"] == pytest.approx(0.27)
    assert latest_guidance["direction"] == "POSITIVE"
    assert stock["branch_b2b_journal"]["status"] == "USER_SIGNED_ACTIVE"
    assert stock["branch_b2b_journal"]["user_signed_count"] == 1

    bank = secs["600036.SH"]
    assert bank["kind"] == "FINANCIAL"
    assert bank["branch_c"]["guard"] == "DCF_NOT_APPLICABLE_FINANCIAL"
    assert bank["branch_c"]["model"] == "PB_ROE_REVERSE"
    assert bank["branch_c"]["status"] == "COMPUTED"
    assert bank["branch_c"]["ddm_dividend_view"]["status"] == "COMPUTED_AUXILIARY"

    etf = secs["159792.SZ"]
    assert etf["kind"] == "ETF"
    assert etf["branch_c"]["guard"] == "DCF_NOT_APPLICABLE_ETF"
    assert etf["branch_b1"]["status"] == "NOT_APPLICABLE_ETF"
    assert etf["branch_b2a_guidance"]["status"] == "NOT_APPLICABLE_ETF"
    assert etf["multiples"]["pe_ttm_snapshot"] is None


def test_v2_report_counts_hfq_fake_gap_and_pit_truncates_future_guidance() -> None:
    cfg = _config()
    entry = _stock_entry()
    bars: list[dict[str, Any]] = entry["bars"]
    bars[-1] = {**bars[-1], "close": bars[-2]["close"] * 0.70}
    entry["guidance"] = [
        *_guidance_rows(),
        {
            "notice_date": "2026-12-26",
            "report_date": "2026-12-31",
            "predict_type": "预增",
            "predict_content": "未来公告不得进入截点",
            "add_amp_lower": 50.0,
            "add_amp_upper": 60.0,
        },
    ]
    report = build_v2_security_report(
        entry,
        index_bars=_index_bars(entry["bars"]),
        config=cfg,
        consensus_port=NullFreeConsensusAdapter(),
        news_port=NoticeAndManualExpectationAdapter(
            guidance_by_symbol={"603659.SH": entry["guidance"]}
        ),
    )
    assert report["hfq_gap_count"] == 1
    assert report["branch_b2a_guidance"]["guidance_count"] == 1
    assert report["branch_a"]["status"] == "NOT_TESTABLE"


# ---------------------------------------------------------------------------
# 8. stock_diagnosis L4 helper (stock / bank / ETF)
# ---------------------------------------------------------------------------


def test_l4_helper_stock_scenario_carries_all_four_branches() -> None:
    bars = _clean_bars("2026-01-05", 255, base=40.0)
    index = _index_bars(bars)
    result = evaluate_expectation_v2_for_l4(
        _f10_bundle(),
        as_of_date="2026-12-25",
        symbol="603659.SH",
        name="璞泰来",
        asset_type="STOCK",
        price_unadjusted=40.0,
        pe_ttm=64.5,
        pb=1.94,
        hfq_bars=bars,
        index_bars=index,
        dividends=_dividend_rows(),
    )
    assert result["status"] == "PROPOSED"
    assert result["authority"] is False
    assert result["investment_value"] == "UNKNOWN"
    assert result["param_status"] == "V1_CANDIDATE_UNCALIBRATED"
    assert result["live_execution_blocked"] is True
    assert result["broker_connected"] is False
    assert result["kind"] == "STOCK"
    assert result["branch_a"]["status"] == "NOT_TESTABLE"
    assert result["branch_b1"]["reaction_quadrant"]["quadrant"] in {
        "NEUTRAL_OR_INSUFFICIENT",
        "POSITIVE_SURPRISE_CONFIRMED",
        "GOOD_NEWS_PRICED_IN_WARN",
    }
    assert result["branch_b2a_guidance"]["identity"] == "COMPANY_GUIDANCE"
    assert result["branch_b2a_guidance"]["not_market_consensus"] is True
    assert result["branch_b2a_guidance"]["status"] == "AVAILABLE"
    assert result["branch_b2a_guidance"]["guidance_count"] == 1
    assert result["branch_b2b_journal"]["status"] == "NO_USER_FROZEN_FORECAST"
    assert result["branch_b2b_journal"]["user_signed_count"] == 0
    assert result["branch_c"]["guard"] is None
    assert result["branch_c"]["model"] == "TWO_STAGE_EPS_FCFE"
    assert result["branch_c"]["ddm_dividend_view"]["status"] == "COMPUTED_AUXILIARY"
    assert result["forbidden_term_audit"]["passed"] is True
    assert scan_forbidden_terms(result, DEFAULT_FORBIDDEN_TERMS) == []


def test_l4_helper_bank_and_etf_scenarios_keep_guards() -> None:
    bars = _clean_bars("2026-01-05", 255, base=35.0)
    bank = evaluate_expectation_v2_for_l4(
        _f10_bundle(is_bank=True),
        as_of_date="2026-12-25",
        symbol="600036.SH",
        name="招商银行",
        asset_type="STOCK",
        is_bank=True,
        price_unadjusted=35.0,
        pb=0.8,
        hfq_bars=bars,
        index_bars=_index_bars(bars),
        dividends=_dividend_rows(),
    )
    assert bank["kind"] == "FINANCIAL"
    assert bank["branch_c"]["guard"] == "DCF_NOT_APPLICABLE_FINANCIAL"
    assert bank["branch_c"]["model"] == "PB_ROE_REVERSE"
    assert bank["branch_c"]["status"] == "COMPUTED"
    assert bank["branch_c"]["ddm_dividend_view"]["status"] == "COMPUTED_AUXILIARY"
    assert bank["branch_a"]["status"] == "NOT_TESTABLE"

    etf_bars = _clean_bars("2026-01-05", 255, base=1.2)
    etf = evaluate_expectation_v2_for_l4(
        {},
        as_of_date="2026-12-25",
        symbol="159792.SZ",
        name="港股通互联网ETF",
        asset_type="ETF",
        price_unadjusted=1.2,
        hfq_bars=etf_bars,
        index_bars=_index_bars(etf_bars),
    )
    assert etf["kind"] == "ETF"
    assert etf["branch_c"]["guard"] == "DCF_NOT_APPLICABLE_ETF"
    assert etf["branch_c"]["status"] == "NOT_APPLICABLE_ETF"
    assert etf["branch_b1"]["status"] == "NOT_APPLICABLE_ETF"
    assert etf["branch_a"]["status"] == "NOT_TESTABLE"


def test_l4_helper_redacts_forbidden_terms_from_guidance_text() -> None:
    bundle = _f10_bundle()
    banned = "\u4e3b\u529b\u51fa\u8d27"
    bundle["supply_events"]["forecasts"]["rows"] = [
        {
            "notice_date": "2026-07-15",
            "report_date": "2026-06-30",
            "forecast_type": "略增",
            "forecast_content": f"预计增长，注意{banned}说法需屏蔽 27% 至 37%",
            "ADD_AMP_LOWER": 27.0,
            "ADD_AMP_UPPER": 37.0,
        }
    ]
    result = evaluate_expectation_v2_for_l4(
        bundle,
        as_of_date="2026-12-25",
        symbol="603659.SH",
        price_unadjusted=40.0,
        pb=1.94,
    )
    assert result["branch_b2a_guidance"]["status"] == "AVAILABLE"
    assert result["forbidden_term_audit"]["passed"] is False
    assert result["forbidden_term_audit"]["redacted"] is True
    assert scan_forbidden_terms(result, DEFAULT_FORBIDDEN_TERMS) == []


# ---------------------------------------------------------------------------
# 9. evaluate_ondemand_fundamentals optional attachment + zero regression
# ---------------------------------------------------------------------------


def test_ondemand_fundamentals_v2_block_only_when_explicitly_requested() -> None:
    bundle = _f10_bundle()
    base = evaluate_ondemand_fundamentals(
        bundle, as_of_date="2026-12-25", last_close=40.0, daily_bars=None
    )
    assert "expectation_v2" not in base
    assert all(item["key"] != "fundamentals.expectation_v2" for item in base["evidences"])

    stub_payload = {"status": "PROPOSED", "authority": False, "stub": True}
    with_payload = evaluate_ondemand_fundamentals(
        bundle,
        as_of_date="2026-12-25",
        last_close=40.0,
        daily_bars=None,
        expectation_v2_payload=stub_payload,
    )
    assert with_payload["status"] == base["status"]
    assert with_payload["metrics"] == base["metrics"]
    assert with_payload["checks"] == base["checks"]
    assert with_payload["expectation_v2"] == stub_payload
    assert len(with_payload["evidences"]) == len(base["evidences"]) + 1

    with_symbol = evaluate_ondemand_fundamentals(
        bundle,
        as_of_date="2026-12-25",
        last_close=40.0,
        daily_bars=None,
        include_expectation_v2=True,
    )
    assert with_symbol["status"] == base["status"]
    assert with_symbol["metrics"] == base["metrics"]
    v2_block = with_symbol["expectation_v2"]
    assert v2_block["status"] == "PROPOSED"
    assert v2_block["branch_a"]["status"] == "NOT_TESTABLE"
    assert v2_block["param_status"] == "V1_CANDIDATE_UNCALIBRATED"


# ---------------------------------------------------------------------------
# 10. run_stock_diagnosis: zero change when V2 is off, additive L4 block when on
# ---------------------------------------------------------------------------


def test_run_stock_diagnosis_without_v2_is_bit_identical_and_with_v2_adds_l4_block() -> None:
    bundle = _diagnosis_bundle()
    baseline = run_stock_diagnosis(bundle)
    assert baseline.deterministic_sha256 == EXPECTED_BASELINE_DIAGNOSIS_SHA256
    baseline_l4 = next(layer for layer in baseline.layers if layer.layer_id == "L4")
    assert "expectation_v2" not in baseline_l4.metrics
    assert all(ref_id != "L4.stock.expectation_v2" for ref_id in baseline.evidence_registry)

    enabled = run_stock_diagnosis(bundle, include_expectation_v2=True)
    enabled_l4 = next(layer for layer in enabled.layers if layer.layer_id == "L4")
    assert enabled_l4.status == baseline_l4.status
    for key, value in baseline_l4.metrics.items():
        assert enabled_l4.metrics[key] == value
    assert "expectation_v2" in enabled_l4.metrics
    v2_block = enabled_l4.metrics["expectation_v2"]
    assert v2_block["status"] == "PROPOSED"
    assert v2_block["authority"] is False
    assert v2_block["branch_a"]["status"] == "NOT_TESTABLE"
    assert v2_block["branch_b2a_guidance"]["identity"] == "COMPANY_GUIDANCE"
    assert v2_block["branch_c"]["model"] == "TWO_STAGE_EPS_FCFE"
    assert "L4.stock.expectation_v2" in enabled.evidence_registry
    assert enabled.deterministic_sha256 != baseline.deterministic_sha256

    stub_payload = {
        "status": "PROPOSED",
        "authority": False,
        "branch_a": {"status": "NOT_TESTABLE"},
    }
    injected = run_stock_diagnosis(bundle, expectation_v2_payload=stub_payload)
    injected_l4 = next(layer for layer in injected.layers if layer.layer_id == "L4")
    assert injected_l4.status == baseline_l4.status
    assert injected_l4.metrics["expectation_v2"] == stub_payload
    assert "L4.stock.expectation_v2" in injected.evidence_registry
