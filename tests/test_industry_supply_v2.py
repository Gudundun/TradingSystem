"""Standalone offline tests for IDEA-006 Package D V2 + ADR-008 signal_vector parity."""

from __future__ import annotations

import copy
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from trading_system.market_radar import industry_supply as v1
from trading_system.market_radar import industry_supply_v2 as v2
from trading_system.signal_contracts import (
    ConflictStatus,
    ModuleSignalVector,
    adapt_industry_supply_v2,
    aggregate_signal_vectors,
)

SEVEN_SECTORS = {
    "通信",
    "半导体",
    "化工",
    "银行",
    "电力设备_锂电材料",
    "机械设备_人形机器人",
    "港股通互联网",
}

FORBIDDEN_WORDS = (
    "\u4e3b\u529b",
    "\u5e84\u5bb6",
    "\u673a\u6784\u5efa\u4ed3",
    "\u673a\u6784\u5438\u7b79",
    "\u6563\u6237\u6050\u614c",
    "\u4e3b\u529b\u75d5\u8ff9",
    "\u4e3b\u529b\u51fa\u8d27",
    "\u5e84\u5bb6\u51fa\u8d27",
)


def _create_synthetic_fin_db(db_path: Path, rows: list[tuple[Any, ...]]) -> None:
    con = sqlite3.connect(str(db_path))
    con.execute(
        """
        CREATE TABLE standard_facts (
            secucode TEXT,
            report_date TEXT,
            notice_date TEXT,
            industry_template TEXT,
            standard_account TEXT,
            value_num REAL,
            status TEXT
        )
        """
    )
    con.executemany(
        "INSERT INTO standard_facts VALUES (?, ?, ?, ?, ?, ?, 'MAPPED')",
        rows,
    )
    con.commit()
    con.close()


def test_v2_configs_have_seven_sectors_and_zero_seed_fake_events() -> None:
    ledger = v2.load_industry_supply_ledger_v2()
    anchors = v2.load_industry_anchor_events_v2()

    assert set(ledger["industries"].keys()) == SEVEN_SECTORS
    raw_ledger = json.dumps(ledger, ensure_ascii=False)
    raw_anchors = json.dumps(anchors, ensure_ascii=False)
    assert "SEED_EXAMPLE_" not in raw_ledger
    assert "SEED_EXAMPLE_" not in raw_anchors

    for ind_name, card in ledger["industries"].items():
        assert card["human_signed_off"] is False, f"{ind_name} must default unsigned"
        assert card["live_execution_blocked"] is True
        assert card["human_signoff"] == "HUMAN_ASSESSMENT_REQUIRED"

    assert ledger["industries"]["银行"]["financial_template"] == "bank"
    assert ledger["industries"]["港股通互联网"]["financial_template"] == v2.ETF_ISOLATED_TEMPLATE


def test_v2_dual_db_strict_pit_and_template_isolation(tmp_path: Path) -> None:
    ledger = v2.load_industry_supply_ledger_v2()
    db_main = tmp_path / "fin_main.sqlite"
    db_watch = tmp_path / "fin_watch.sqlite"

    # Populate strict-PIT rows: notice_date < as_of_date ("2026-12-22") included, >= excluded
    _create_synthetic_fin_db(
        db_main,
        [
            ("300308.SZ", "2026-06-30", "2026-08-25", "non_financial", "gross_margin", 35.0),
            ("300308.SZ", "2026-09-30", "2026-10-28", "non_financial", "gross_margin", 32.0),
            ("300308.SZ", "2026-09-30", "2026-10-28", "non_financial", "inventory_yoy", 0.45),
            # Future notice on 2026-12-22 must be strictly excluded when as_of="2026-12-22"
            ("300308.SZ", "2026-12-31", "2026-12-22", "non_financial", "gross_margin", 99.0),
            ("600036.SH", "2026-09-30", "2026-10-29", "bank", "net_interest_margin", 1.95),
            ("600036.SH", "2026-09-30", "2026-10-29", "bank", "npl_ratio", 0.94),
            ("600036.SH", "2026-09-30", "2026-10-29", "bank", "provision_coverage_ratio", 430.0),
        ],
    )
    _create_synthetic_fin_db(
        db_watch,
        [
            ("603659.SH", "2026-09-30", "2026-10-27", "non_financial", "gross_margin", 28.5),
        ],
    )

    proxy = v2.load_financial_proxy_v2(
        {"pilot_34": db_main, "user_watchlist": db_watch},
        ledger,
        as_of_date="2026-12-22",
    )
    assert set(proxy["industries"].keys()) == SEVEN_SECTORS

    # Strict PIT: 99.0 from 2026-12-22 must NOT leak into as_of=2026-12-22
    comm = proxy["industries"]["通信"]
    assert comm["metrics"]["gross_margin"]["latest"] == pytest.approx(32.0)

    # Bank template strictly isolates bank indicators from non-financial metrics
    bank = proxy["industries"]["银行"]
    assert bank["template"] == "bank"
    assert "net_interest_margin" in bank["metrics"]
    assert "gross_margin" not in bank["metrics"]

    # HK internet ETF strictly isolated (never fabricates A-share financials)
    hk = proxy["industries"]["港股通互联网"]
    assert hk["status"] == v2.ETF_ISOLATED_STATUS

    # Low-proxy sector (1 stock) emits explicit LOW_PROXY_SAMPLE_WARNING
    ev_card = ledger["industries"]["电力设备_锂电材料"]
    ev_conflict = v2.check_evidence_conflict_v2(
        ev_card, proxy["industries"]["电力设备_锂电材料"], ledger["conflict_rules"]
    )
    assert ev_conflict["low_proxy_sample_warning"] is True
    assert v2.LOW_PROXY_SAMPLE_WARNING in ev_conflict["warnings"]


def test_user_manual_event_same_day_blocked_next_day_active(tmp_path: Path) -> None:
    user_path = tmp_path / "user_events.json"
    user_path.write_text(
        json.dumps(
            {
                "events": [
                    {
                        "event_id": "user::test-2026-12-22",
                        "summary": "人工录入真实海外线索",
                        "first_public_at": "2026-12-22",
                        "time_precision": "DATE",
                        "target_industries": ["通信"],
                        "source_origin": v2.SOURCE_ORIGIN_USER,
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    same_day = v2.load_user_manual_events(user_path, as_of_date="2026-12-22")
    assert len(same_day["events"]) == 0
    assert len(same_day["excluded"]) == 1

    next_day = v2.load_user_manual_events(user_path, as_of_date="2026-12-23")
    assert len(next_day["events"]) == 1
    assert next_day["events"][0]["conclude_alone_allowed"] is False


def test_cyclical_stage4_gate_unsigned_forced_false_and_signal_vector_veto() -> None:
    ledger = v2.load_industry_supply_ledger_v2()
    chem = copy.deepcopy(ledger["industries"]["化工"])
    chem["supply_stage"] = "OVERSUPPLY"
    chem["cyclical_stage4_gate_eligible"] = True
    countdown = {"status": "SUPPLY_BALANCE_RED_ALERT", "months_to_balance": 1.0}
    resonance = {"resonance_state": "SUPPLY_DIVERGENCE"}
    conflict = {"status": "NO_CONFLICT", "warnings": [], "proxy_sample_size": 8}
    adapter = {"adapter_mode": v2.ADAPTER_MODE}

    # Unsigned card MUST force cyclical_stage4_block_long_horizon = False -> gate = 1
    hook_unsigned = v2.build_discipline_hooks_v2(
        "化工",
        resonance,
        countdown,
        chem,
        conflict,
        adapter,
        human_signed_off_override=False,
    )
    assert hook_unsigned["cyclical_stage4_block_long_horizon"] is False
    vec_unsigned = ModuleSignalVector.from_dict(hook_unsigned["signal_vector"])
    assert vec_unsigned.gate == 1
    assert vec_unsigned.coverage <= 0.50

    # Signed card in cyclical Stage 4 activates block = True -> gate = 0 hard veto!
    hook_signed = v2.build_discipline_hooks_v2(
        "化工",
        resonance,
        countdown,
        chem,
        conflict,
        adapter,
        human_signed_off_override=True,
    )
    assert hook_signed["cyclical_stage4_block_long_horizon"] is True
    vec_signed = ModuleSignalVector.from_dict(hook_signed["signal_vector"])
    assert vec_signed.gate == 0
    assert "INDUSTRY_SUPPLY_STAGE4_CYCLICAL_BLOCK" in vec_signed.veto_reasons

    # Verify ADR-008 L3 aggregation respects the hard veto even against bullish price signals
    v_bull = ModuleSignalVector("multi_timeframe", "化工", "2026-12-26", 1, 0.85, 0.85, 1.0)
    agg = aggregate_signal_vectors([v_bull, vec_signed])
    assert agg.system_gate == 0
    assert agg.conflict_status == ConflictStatus.VETOED
    assert agg.system_score == 0.0


def test_never_infer_supply_stage_from_price_crash_and_unknown_coverage() -> None:
    ledger = v2.load_industry_supply_ledger_v2()
    comm = ledger["industries"]["通信"]
    assert comm["supply_stage"] == "SHORTAGE"
    # Even when price axis crashes, supply stage remains untouched by evaluate_dual_axis
    crash_price = {"proxy_four_state": "破位退潮", "pullback_depth": -0.35}
    dual = v1.evaluate_dual_axis(
        "通信",
        crash_price,
        comm,
        {"status": "HEALTHY_WATCH"},
        {"status": "NO_CONFLICT"},
        [],
    )
    assert dual["supply_axis"]["supply_stage"] == "SHORTAGE"

    # Unknown stage / ETF isolated without signed supply -> coverage == 0.0 (UNKNOWN != 0)
    hk = copy.deepcopy(ledger["industries"]["港股通互联网"])
    hk["supply_stage"] = "UNKNOWN"
    v_hk = adapt_industry_supply_v2(hk, as_of="2026-12-26")
    assert v_hk.coverage == 0.0
    assert v_hk.confidence == 0.0


def test_v2_module_and_configs_zero_forbidden_words() -> None:
    base = Path(__file__).resolve().parents[1] / "src" / "trading_system" / "market_radar"
    for p in (
        base / "industry_supply_v2.py",
        base / "configs" / "industry_supply_ledger_v2.json",
        base / "configs" / "industry_anchor_events_v2.json",
    ):
        txt = p.read_text(encoding="utf-8")
        hits = [w for w in FORBIDDEN_WORDS if w in txt]
        assert not hits, f"Forbidden words in {p.name}: {hits}"
