"""Batch 3 PR-B3-2 acceptance tests: discipline gate Wyckoff x hard-supply integration.

Covers:
* missing / uncovered / mainline-shape adapter resolution (honest UNKNOWN)
* all nine deterministic dimension-4 synthesis rules (ETF 3-day turning and
  left-hand-side divergence guard included)
* five-dimension observation upgrades to ``COMPLETE_FIVE_DIM`` only when no
  dimension is unknown; dimension 4 has no single-dimension veto power
* hard isolation assertion: main judge verdict, seven redlines, S1-S5, stop
  plans and precheck results are 100% identical with and without wyckoff input
* isolated supply/demand card (4 sections) and two read-only parallel rulers
* VAP disclaimer, new-high honest trailing-stop label, 3:1 / 1% risk ruler
* 100x share/unit guard (ETF uses 份, stock uses 股, never numeric + 手)
* zero unsourced actor phrases (including legacy 主力痕迹) and governance flags
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from tests.test_module3_discipline_gate import (
    GOOD_MARKET,
    _base_plan,
    _build_d5,
    _build_d6,
    _build_d7,
    _build_v4,
)
from trading_system.research_audit import discipline_gate as gate
from trading_system.research_audit import wyckoff_adapter as wa
from trading_system.research_audit.wyckoff_adapter import (
    DIM4_NAME,
    WYCKOFF_CARD_BOUNDARY_CN,
    build_risk_ruler_reference,
    build_vap_support_reference,
    build_wyckoff_supply_card,
    resolve_wyckoff_supply,
)
from trading_system.supply_demand import compute_risk_block, load_books_config

FORBIDDEN_WORDS = (
    "主力",
    "庄家",
    "机构建仓",
    "机构吸筹",
    "散户恐慌",
    "主力痕迹",
    "洗盘",
    "吸筹",
)
REDLINE_IDS = [
    "NO_ST",
    "NO_MID_DOWNTREND_CATCH",
    "NO_FULL_POSITION",
    "NO_CHASE_ACCELERATION",
    "DISCIPLINE_PLAN_REQUIRED",
    "NO_LEVERAGE_BORROWED_MONEY",
    "NO_RUMOR_WITHOUT_CHART",
]
VAP_REQUIRED_KEYS = {
    "support_hvn_raw",
    "support_hvn_hfq",
    "support_vol_share",
    "resistance_hvn_raw",
    "resistance_hvn_hfq",
    "disclaimer",
    "governance",
}
S1_S5_IDS = (
    "S1_VOLUME_BREAK_TREND_MA20",
    "S2_HARD_STOP_BREACHED",
    "S3_TOP_PATTERN",
    "S4_TRAILING_OR_TARGET",
    "S5_LOGIC_FUNDAMENTAL_BREAK",
)


@pytest.fixture(scope="module")
def rules() -> dict[str, Any]:
    return gate.load_discipline_rules()


@pytest.fixture(scope="module")
def ledger() -> dict[str, Any]:
    return gate.load_sample_holdings_ledger()


@pytest.fixture(scope="module")
def v4() -> dict[str, Any]:
    return _build_v4()


@pytest.fixture(scope="module")
def d7() -> dict[str, Any]:
    return _build_d7()


@pytest.fixture(scope="module")
def d6() -> dict[str, Any]:
    return _build_d6()


@pytest.fixture(scope="module")
def d5() -> dict[str, Any]:
    return _build_d5()


def _mini_entry(
    symbol: str = "TEST.SH",
    *,
    state: str = "EQUILIBRIUM",
    hard_dir: str = "NEUTRAL",
    position: int | None = 1,
    side_code: str = "TREND_CONTINUATION",
    short_term: dict[str, Any] | None = None,
    vpa: dict[str, Any] | None = None,
    risk: dict[str, Any] | None = None,
    vap: dict[str, Any] | None = None,
    hard_supply: dict[str, Any] | None = None,
    events_today: list[dict[str, Any]] | None = None,
    sot: dict[str, Any] | None = None,
    retrace_50: dict[str, Any] | None = None,
    spring: dict[str, Any] | None = None,
    crisis: dict[str, Any] | None = None,
    asset_kind: str = "STOCK",
) -> dict[str, Any]:
    hard: dict[str, Any] = {"direction": hard_dir, "deadband_brief_cn": "硬供需摘要"}
    if short_term is not None:
        hard["short_term"] = short_term
    if hard_supply:
        hard.update(hard_supply)
    latest: dict[str, Any] = {
        "as_of": "2026-12-22",
        "wyckoff_state": state,
        "position": (
            {"position": position, "label": f"位置 {position}"} if position is not None else {}
        ),
        "side_code": side_code,
        "side_label": side_code,
        "vpa": vpa or {"code": "X", "label": "测试量价", "bar_direction": "UP"},
        "vap": vap or {"disclaimer": wa.VAP_DISCLAIMER},
        "risk": risk or {},
        "events_today": events_today or [],
        "sot": sot or {},
        "retrace_50": retrace_50 or {},
        "spring": spring or {},
        "crisis": crisis or {},
    }
    return {
        "symbol": symbol,
        "asset_kind": asset_kind,
        "hard_supply": hard,
        "analysis": {"latest": latest},
    }


def _mini_payload(*entries: dict[str, Any]) -> dict[str, Any]:
    return {"user_symbols": list(entries)}


def _single_ledger(code: str) -> dict[str, Any]:
    return {
        "holdings": [
            {
                "holding_id": "TEST-H001",
                "synthetic_demo": True,
                "demo_flag": "SYNTHETIC_DEMO_HOLDINGS_NOT_REAL_ACCOUNT",
                "code": code,
                "name": "test",
                "entry_date": "2026-11-01",
                "entry_price_hfq": 100.0,
                "locked_stop_price_hfq": 50.0,
                "first_target_price_hfq": 9999.0,
                "highest_hfq_since_entry": 100.0,
                "position_pct": 0.2,
                "take_profit_method": "TARGET_LADDER",
            }
        ]
    }


def _holding_by_code(payload: dict[str, Any], code: str) -> dict[str, Any]:
    holdings = (
        payload["holdings_audit"]["holdings"]
        if "holdings_audit" in payload
        else payload["holdings"]
    )
    return next(h for h in holdings if h["code"] == code)


def _s6(obj: dict[str, Any]) -> dict[str, Any]:
    return next(t for t in obj["triggers"] if t["id"] == "S6_FIVE_DIM_GE3_DOWN")


def _dim4(observation: dict[str, Any]) -> dict[str, Any]:
    return next(d for d in observation["dimensions"] if d["dim"] == 4)


def _assert_governance(node: dict[str, Any]) -> None:
    assert node["authority"] is False
    assert node["investment_value"] == "UNKNOWN"
    assert node["live_execution_blocked"] is True
    assert node["broker_connected"] is False
    assert node["governance"]["status"] == "PROPOSED"
    assert node["governance"]["authority"] is False
    assert node["governance"]["investment_value"] == "UNKNOWN"
    assert node["governance"]["live_execution_blocked"] is True
    assert node["governance"]["broker_connected"] is False


# ---------------------------------------------------------------------------
# 1. Missing / uncovered / mainline shapes
# ---------------------------------------------------------------------------


def test_resolve_wyckoff_supply_missing_and_not_covered() -> None:
    missing = resolve_wyckoff_supply(None, "603659.SH")
    assert missing["status"] == "MISSING"
    assert missing["direction"] == "UNKNOWN"
    assert missing["direction_cn"] == "未知"
    assert missing["reason"] == "IDEA008_WYCKOFF_M25_INPUT_MISSING"
    assert missing["dim4_name"] == DIM4_NAME
    assert missing["reason_cn"]
    _assert_governance(missing)

    not_covered = resolve_wyckoff_supply({"user_symbols": []}, "603659.SH")
    assert not_covered["status"] == "NOT_COVERED"
    assert not_covered["direction"] == "UNKNOWN"
    assert not_covered["reason"] == "IDEA008_WYCKOFF_M25_SYMBOL_NOT_COVERED"

    wrong_symbol = resolve_wyckoff_supply(_mini_payload(_mini_entry("OTHER.SH")), "603659.SH")
    assert wrong_symbol["status"] == "NOT_COVERED"
    assert wrong_symbol["direction"] == "UNKNOWN"

    # Mainline analyze_m25 shape: single entry with top-level latest + hard_supply.
    single = {
        "symbol": "603659.SH",
        "asset_kind": "STOCK",
        "latest": {
            "wyckoff_state": "DEMAND_DOMINANT",
            "position": {"position": 1, "label": "位置 1"},
            "side_code": "TREND_CONTINUATION",
            "vpa": {"code": "HIGH_VOL_HIGH_BODY", "label": "高量高实体", "bar_direction": "UP"},
            "vap": {"disclaimer": wa.VAP_DISCLAIMER},
            "risk": {},
        },
        "hard_supply": {"direction": "DEMAND", "deadband_brief_cn": "硬供需摘要"},
    }
    ws = resolve_wyckoff_supply(single, "603659.SH")
    assert ws["status"] == "LOADED"
    assert ws["direction"] == "UP"
    assert ws["dim4_name"] == DIM4_NAME

    # Pre-resolved ws passthrough is deterministic and stays governed.
    again = resolve_wyckoff_supply(ws, "603659.SH")
    assert again["direction"] == ws["direction"]
    assert again["governance"]["status"] == "PROPOSED"


# ---------------------------------------------------------------------------
# 2. Nine deterministic dimension-4 synthesis rules
# ---------------------------------------------------------------------------


def test_resolve_wyckoff_supply_dim4_synthesis_rules() -> None:
    turning = {
        "window_days": 3,
        "change_pct": -4.25,
        "direction": "SHORT_TERM_NET_REDEMPTION",
        "turning": True,
    }
    cases: list[tuple[dict[str, Any], str]] = [
        # rule 1: both unknown -> UNKNOWN
        (_mini_payload(_mini_entry(state="EQUILIBRIUM", hard_dir="UNKNOWN")), "UNKNOWN"),
        (_mini_payload(_mini_entry(state="UNLISTED_STATE", hard_dir="UNKNOWN")), "UNKNOWN"),
        # rule 2: ETF 3-day redemption turning
        (
            _mini_payload(
                _mini_entry(state="SUPPLY_PRESSURE", hard_dir="DEMAND", short_term=turning)
            ),
            "DOWN",
        ),
        (
            _mini_payload(
                _mini_entry(
                    state="DEMAND_DOMINANT",
                    hard_dir="DEMAND",
                    position=4,
                    side_code="LEFT_SIDE_NO_BOTTOM_FISHING",
                    short_term=turning,
                )
            ),
            "DOWN",
        ),
        (
            _mini_payload(
                _mini_entry(state="DEMAND_DOMINANT", hard_dir="DEMAND", short_term=turning)
            ),
            "NEUTRAL",
        ),
        # rule 3: volume-price vs hard-supply divergence
        (_mini_payload(_mini_entry(state="DEMAND_DOMINANT", hard_dir="SUPPLY")), "NEUTRAL"),
        (_mini_payload(_mini_entry(state="SUPPLY_PRESSURE", hard_dir="DEMAND")), "NEUTRAL"),
        # rule 4: demand lean + demand/neutral/unknown hard supply
        (_mini_payload(_mini_entry(state="DEMAND_DOMINANT", hard_dir="DEMAND")), "UP"),
        (_mini_payload(_mini_entry(state="ABSORPTION_WATCH", hard_dir="NEUTRAL")), "UP"),
        (_mini_payload(_mini_entry(state="DEMAND_DOMINANT", hard_dir="UNKNOWN")), "UP"),
        # rule 5: neutral lean + demand hard supply (left-hand guard vs clean)
        (
            _mini_payload(
                _mini_entry(
                    state="EQUILIBRIUM",
                    hard_dir="DEMAND",
                    position=4,
                    side_code="LEFT_SIDE_NO_BOTTOM_FISHING",
                )
            ),
            "NEUTRAL",
        ),
        (
            _mini_payload(
                _mini_entry(
                    state="EQUILIBRIUM",
                    hard_dir="DEMAND",
                    position=3,
                    side_code="TREND_CONTINUATION",
                )
            ),
            "NEUTRAL",
        ),
        (_mini_payload(_mini_entry(state="EQUILIBRIUM", hard_dir="DEMAND")), "UP"),
        # rule 6: supply lean + supply/neutral/unknown hard supply
        (_mini_payload(_mini_entry(state="DISTRIBUTION_WATCH", hard_dir="SUPPLY")), "DOWN"),
        (_mini_payload(_mini_entry(state="SUPPLY_PRESSURE", hard_dir="NEUTRAL")), "DOWN"),
        (_mini_payload(_mini_entry(state="SUPPLY_PRESSURE", hard_dir="UNKNOWN")), "DOWN"),
        # rule 7: neutral lean + supply hard supply
        (_mini_payload(_mini_entry(state="EQUILIBRIUM", hard_dir="SUPPLY")), "DOWN"),
        # rule 8: both neutral
        (_mini_payload(_mini_entry(state="EQUILIBRIUM", hard_dir="NEUTRAL")), "NEUTRAL"),
        # rule 9: neutral lean + unknown hard supply (single snapshot ETF)
        (_mini_payload(_mini_entry(state="EQUILIBRIUM", hard_dir="UNKNOWN")), "UNKNOWN"),
    ]
    for payload, expected in cases:
        ws = resolve_wyckoff_supply(payload, "TEST.SH")
        assert ws["direction"] == expected, (payload, ws)
        assert ws["reason_cn"]

    turning_ws = resolve_wyckoff_supply(
        _mini_payload(_mini_entry(state="EQUILIBRIUM", hard_dir="SUPPLY", short_term=turning)),
        "TEST.SH",
    )
    assert turning_ws["etf_short_term_redemption_turning"] is True
    assert turning_ws["etf_short_term_alert_cn"] is not None
    assert "近 3 日" in turning_ws["etf_short_term_alert_cn"]
    assert "急转净赎回" in turning_ws["etf_short_term_alert_cn"]
    assert "-4.25%" in turning_ws["etf_short_term_alert_cn"]

    left_guard = resolve_wyckoff_supply(
        _mini_payload(
            _mini_entry(
                state="EQUILIBRIUM",
                hard_dir="DEMAND",
                position=4,
                side_code="LEFT_SIDE_NO_BOTTOM_FISHING",
            )
        ),
        "TEST.SH",
    )
    assert left_guard["direction"] == "NEUTRAL"
    assert left_guard["is_weak_structure"] is True
    assert "背离待复核" in left_guard["reason_cn"]
    assert left_guard["side_label_cn"] == "左手边（禁抄底）"

    snapshot = resolve_wyckoff_supply(
        _mini_payload(
            _mini_entry(
                "159792.SZ",
                state="EQUILIBRIUM",
                hard_dir="UNKNOWN",
                asset_kind="ETF",
                hard_supply={
                    "kind": "ETF",
                    "status_detail": "SINGLE_SNAPSHOT_ONLY",
                    "latest": {
                        "trade_date": "2026-12-22",
                        "shares_units": 123456789.0,
                        "snapshot_flag": "SINGLE_SNAPSHOT_ONLY",
                    },
                },
            )
        ),
        "159792.SZ",
    )
    assert snapshot["direction"] == "UNKNOWN"
    assert "单日快照" in snapshot["reason_cn"]
    assert any("单日快照" in item for item in snapshot["risk_highlights_cn"])
    assert any("未编造历史数据" in item for item in snapshot["risk_highlights_cn"])
    assert snapshot["etf_short_term_alert_cn"] is None


# ---------------------------------------------------------------------------
# 3. Five-dimension observation + S6 threshold (no single-dim veto)
# ---------------------------------------------------------------------------


def test_five_dim_complete_and_s6_requires_three_downs(
    rules: dict[str, Any],
    v4: dict[str, Any],
    d7: dict[str, Any],
    d6: dict[str, Any],
) -> None:
    market = gate.build_market_context(d7)
    sector = gate.build_sector_context(d6)

    # 600036: dim1 DOWN, dim2 DOWN (crafted bear alignment), dim3 UP, dim5 UP.
    v4_mod = copy.deepcopy(v4)
    v4_mod["stocks"]["600036.SH"]["technical_snapshot"]["ma_bear_alignment"] = True
    ledger = _single_ledger("600036.SH")
    before = gate.audit_holdings_post_close(ledger, v4_mod, rules, market, sector)
    before_h = before["holdings"][0]
    assert _s6(before_h)["triggered"] is False
    assert before_h["five_dim_observation"]["status"] == "PARTIAL_NO_L2_PROXY"
    assert _dim4(before_h["five_dim_observation"])["direction"] == "UNKNOWN"

    payload = _mini_payload(_mini_entry("600036.SH", state="SUPPLY_PRESSURE", hard_dir="SUPPLY"))
    after = gate.audit_holdings_post_close(
        ledger,
        v4_mod,
        rules,
        market,
        sector,
        wyckoff_m25_payload=payload,
    )
    after_h = after["holdings"][0]
    s6 = _s6(after_h)
    obs = after_h["five_dim_observation"]
    assert obs["status"] == "COMPLETE_FIVE_DIM"
    assert obs["status_cn"] == "五维完整观察"
    assert obs["unknown_count"] == 0
    assert obs["down_count"] == 3
    assert obs["up_count"] == 2
    assert _dim4(obs)["name"] == DIM4_NAME
    assert _dim4(obs)["direction"] == "DOWN"
    assert _dim4(obs)["proxy_tag"] == "IDEA008_M25_WYCKOFF_X_HARD_SUPPLY"
    assert s6["triggered"] is True
    assert s6["five_dim_status"] == "COMPLETE_FIVE_DIM"
    assert "S6_FIVE_DIM_GE3_DOWN" in after_h["triggered_ids"]
    assert s6["detail"].startswith("five_dim_down=3,")
    assert s6["down_count"] == 3

    # Dim 4 DOWN alone (no other dims down) must NOT trigger S6 (no veto).
    v4_single = _build_v4()
    solo = gate.audit_holdings_post_close(
        _single_ledger("600309.SH"),
        v4_single,
        rules,
        market,
        sector,
        wyckoff_m25_payload=_mini_payload(
            _mini_entry("600309.SH", state="SUPPLY_PRESSURE", hard_dir="SUPPLY")
        ),
    )
    solo_h = solo["holdings"][0]
    assert _dim4(solo_h["five_dim_observation"])["direction"] == "DOWN"
    assert solo_h["five_dim_observation"]["down_count"] == 1
    assert solo_h["five_dim_observation"]["status"] == "COMPLETE_FIVE_DIM"
    assert _s6(solo_h)["triggered"] is False
    assert "S6_FIVE_DIM_GE3_DOWN" not in solo_h["triggered_ids"]


# ---------------------------------------------------------------------------
# 4. Main judge 100% identical before and after Wyckoff input
# ---------------------------------------------------------------------------


def test_isolation_main_judge_identical_before_and_after_wyckoff(
    rules: dict[str, Any],
    ledger: dict[str, Any],
    v4: dict[str, Any],
    d7: dict[str, Any],
    d6: dict[str, Any],
    d5: dict[str, Any],
) -> None:
    m25 = _mini_payload(
        _mini_entry("600309.SH", state="EQUILIBRIUM", hard_dir="NEUTRAL"),
        _mini_entry("002371.SZ", state="DEMAND_DOMINANT", hard_dir="DEMAND"),
        _mini_entry("601138.SH", state="SUPPLY_PRESSURE", hard_dir="SUPPLY"),
        _mini_entry("601818.SH", state="DISTRIBUTION_WATCH", hard_dir="SUPPLY"),
    )
    before = gate.build_workbench(
        v4_payload=v4,
        market_payload=d7,
        sector_payload=d6,
        valuation_payload=d5,
        rules=rules,
        ledger=ledger,
    )
    after = gate.build_workbench(
        v4_payload=v4,
        market_payload=d7,
        sector_payload=d6,
        valuation_payload=d5,
        rules=rules,
        ledger=ledger,
        wyckoff_m25_payload=m25,
    )
    assert before["wyckoff_context"]["status"] == "MISSING"
    assert after["wyckoff_context"]["status"] == "LOADED"
    assert after["status"] == "PROPOSED"
    assert after["broker_connected"] is False

    expected_dim4 = {
        "600309.SH": "NEUTRAL",
        "002371.SZ": "UP",
        "601138.SH": "DOWN",
        "601818.SH": "DOWN",
    }
    before_h = {h["code"]: h for h in before["holdings_audit"]["holdings"]}
    after_h = {h["code"]: h for h in after["holdings_audit"]["holdings"]}
    assert set(before_h) == set(after_h) == set(expected_dim4)
    for code, bh in before_h.items():
        ah = after_h[code]
        assert ah["verdict"] == bh["verdict"]
        assert ah["triggered_ids"] == bh["triggered_ids"]
        assert ah["suggested_trailing_stop_hfq"] == bh["suggested_trailing_stop_hfq"]
        assert ah["suggested_trailing_stop_raw_ref"] == bh["suggested_trailing_stop_raw_ref"]
        assert ah["locked_stop_price_hfq"] == bh["locked_stop_price_hfq"]
        assert ah["locked_stop_price_raw_ref"] == bh["locked_stop_price_raw_ref"]
        assert ah["stop_distance_pct"] == bh["stop_distance_pct"]
        assert ah["raw_close"] == bh["raw_close"]
        assert ah["hfq_close"] == bh["hfq_close"]
        b_trig = {t["id"]: t for t in bh["triggers"]}
        a_trig = {t["id"]: t for t in ah["triggers"]}
        for tid in S1_S5_IDS:
            assert tid in b_trig and tid in a_trig
            for key in ("name", "triggered", "severity", "detail"):
                assert a_trig[tid][key] == b_trig[tid][key]
        b_s6, a_s6 = _s6(bh), _s6(ah)
        assert a_s6["triggered"] == b_s6["triggered"]
        # Main-judge trigger count is identical; after filling dim 4 the
        # five-dim observation counts match the upstream V4 counts.
        assert a_s6["trigger_down_count"] == b_s6["trigger_down_count"]
        assert a_s6["trigger_down_count"] == v4["stocks"][code]["five_dim_resonance"]["down_count"]
        assert a_s6["down_count"] == v4["stocks"][code]["five_dim_resonance"]["down_count"]
        assert a_s6["up_count"] == v4["stocks"][code]["five_dim_resonance"]["up_count"]
        assert a_s6["unknown_count"] == 0
        assert a_s6["five_dim_status"] == "COMPLETE_FIVE_DIM"
        assert b_s6["unknown_count"] == 1
        assert b_s6["five_dim_status"] == "PARTIAL_NO_L2_PROXY"
        b_dims = {d["dim"]: d["direction"] for d in b_s6["dimensions"]}
        a_dims = {d["dim"]: d["direction"] for d in a_s6["dimensions"]}
        for dim in (1, 2, 3, 5):
            assert a_dims[dim] == b_dims[dim]
        assert b_dims[4] == "UNKNOWN"
        assert a_dims[4] == expected_dim4[code]
        assert ah["five_dim_observation"]["dim4_name"] == DIM4_NAME
        # Read-only outputs are mounted and degraded cleanly before input.
        assert bh["wyckoff_supply_card"]["dim4_direction"] == "UNKNOWN"
        assert ah["wyckoff_supply_card"]["dim4_direction"] == expected_dim4[code]
        assert ah["wyckoff_supply_card"]["boundary_note_cn"] == WYCKOFF_CARD_BOUNDARY_CN
        assert VAP_REQUIRED_KEYS <= set(ah["vap_support_reference"])
        assert VAP_REQUIRED_KEYS <= set(bh["vap_support_reference"])

    # 34-stock precheck: seven redlines, stop plans and verdicts are identical.
    before_pre = before["pre_trade_precheck"]
    after_pre = after["pre_trade_precheck"]
    assert after_pre["summary"] == before_pre["summary"]
    before_rows = {r["code"]: r for r in before_pre["stocks"]}
    after_rows = {r["code"]: r for r in after_pre["stocks"]}
    assert set(before_rows) == set(after_rows)
    for code, br in before_rows.items():
        ar = after_rows[code]
        assert [r["id"] for r in ar["redline_results"]] == REDLINE_IDS
        assert [r["id"] for r in br["redline_results"]] == REDLINE_IDS
        assert ar["precheck_verdict"] == br["precheck_verdict"]
        assert ar["plan_verdict_default"] == br["plan_verdict_default"]
        assert ar["blocked_redlines"] == br["blocked_redlines"]
        assert ar["redline_passed"] == br["redline_passed"]
        assert ar["redline_results"] == br["redline_results"]
        assert ar["stop_plan"] == br["stop_plan"]
        assert ar["wyckoff_supply_card"]["dim4_direction"] == expected_dim4.get(code, "UNKNOWN")
        vap_disclaimer = ar["vap_support_reference"]["disclaimer"]
        assert wa.VAP_DISCLAIMER in vap_disclaimer
        assert "仅作只读对照，不改动默认参考止损选择逻辑" in vap_disclaimer
        assert ar["risk_ruler_reference"]["teaching_only_label"] == "教学试算·非实盘指令"

    # Detailed pre-trade plan: verdict, seven redlines, reasons, stop plan,
    # take-profit and checklist are identical.
    stock_600309 = gate.normalize_stock(v4["stocks"]["600309.SH"])
    plan_before = gate.evaluate_pre_trade_plan(_base_plan(), rules, stock_600309, GOOD_MARKET, None)
    plan_after = gate.evaluate_pre_trade_plan(
        _base_plan(),
        rules,
        stock_600309,
        GOOD_MARKET,
        None,
        wyckoff_m25_payload=m25,
    )
    for key in (
        "verdict",
        "redlines",
        "reasons",
        "stop_plan",
        "take_profit",
        "checklist_8",
        "macro_position_cap",
        "fear_bias_check",
        "warnings",
    ):
        assert plan_after[key] == plan_before[key], key
    assert plan_before["wyckoff_supply_card"]["dim4_direction"] == "UNKNOWN"
    assert plan_after["wyckoff_supply_card"]["dim4_direction"] == "NEUTRAL"

    # Same result when passed as wyckoff_by_symbol mapping.
    by_symbol = {e["symbol"]: e for e in m25["user_symbols"]}
    after_by_symbol = gate.build_workbench(
        v4_payload=v4,
        market_payload=d7,
        sector_payload=d6,
        valuation_payload=d5,
        rules=rules,
        ledger=ledger,
        wyckoff_by_symbol=by_symbol,
    )
    for code in expected_dim4:
        assert (
            _holding_by_code(after_by_symbol, code)["wyckoff_supply_card"]
            == _holding_by_code(after, code)["wyckoff_supply_card"]
        )
        assert (
            _holding_by_code(after_by_symbol, code)["verdict"]
            == (_holding_by_code(before, code)["verdict"])
        )


# ---------------------------------------------------------------------------
# 5. Missing input degrades to UNKNOWN
# ---------------------------------------------------------------------------


def test_missing_wyckoff_payload_degrades_to_unknown(
    rules: dict[str, Any],
    ledger: dict[str, Any],
    v4: dict[str, Any],
    d7: dict[str, Any],
    d6: dict[str, Any],
) -> None:
    market = gate.build_market_context(d7)
    sector = gate.build_sector_context(d6)
    result = gate.audit_holdings_post_close(ledger, v4, rules, market, sector)
    for holding in result["holdings"]:
        card = holding["wyckoff_supply_card"]
        assert card["dim4_direction"] == "UNKNOWN"
        assert card["dim4_direction_cn"] == "未知"
        assert card["dim4_reason_cn"]
        assert card["boundary_note_cn"] == WYCKOFF_CARD_BOUNDARY_CN
        assert (
            "只作二级市场供需验真对照，不覆盖主裁判七条红线与止损纪律" in (card["boundary_note_cn"])
        )
        assert card["dim4_name"] == DIM4_NAME
        _assert_governance(card)
        vap = holding["vap_support_reference"]
        assert VAP_REQUIRED_KEYS <= set(vap)
        assert vap["support_hvn_raw"] is None
        assert vap["support_vol_share"] is None
        assert "VAP 仅代表成交密集记忆区，非主动买/卖净流入" in vap["disclaimer"]
        assert "仅作只读对照，不改动默认参考止损选择逻辑" in vap["disclaimer"]
        _assert_governance(vap)
        ruler = holding["risk_ruler_reference"]
        assert ruler["status"] == "UNKNOWN"
        assert ruler["recommended_shares_lot"] is None
        assert ruler["target_raw"] is None
        assert ruler["share_unit"] in ("股", "份")
        assert ruler["teaching_only_label"] == "教学试算·非实盘指令"
        _assert_governance(ruler)
        obs = holding["five_dim_observation"]
        assert obs["dim4_name"] == DIM4_NAME
        assert _dim4(obs)["direction"] == "UNKNOWN"
        assert _dim4(obs)["proxy_tag"] == "IDEA008_M25_INPUT_MISSING"
        assert _dim4(obs)["name"] == DIM4_NAME
        assert obs["status"] in ("PARTIAL_NO_L2_PROXY", "PARTIAL_TECH_ONLY_NO_FUNDAMENTAL")

    h_600309 = _holding_by_code(result, "600309.SH")
    assert h_600309["five_dim_observation"]["status"] == "PARTIAL_NO_L2_PROXY"
    assert h_600309["five_dim_observation"]["unknown_count"] == 1
    assert _s6(h_600309)["triggered"] is False
    assert _s6(_holding_by_code(result, "601138.SH"))["triggered"] is True
    assert _s6(_holding_by_code(result, "601818.SH"))["triggered"] is True

    pre = gate.batch_preline_34(v4, rules, market, sector, None)
    for row in pre["stocks"]:
        assert row["wyckoff_supply_card"]["dim4_direction"] == "UNKNOWN"
        assert row["risk_ruler_reference"]["status"] == "UNKNOWN"
        assert row["risk_ruler_reference"]["recommended_shares_lot"] is None
        assert VAP_REQUIRED_KEYS <= set(row["vap_support_reference"])
        assert row["vap_support_reference"]["support_hvn_raw"] is None


# ---------------------------------------------------------------------------
# 6. Card contract, VAP ruler, risk ruler and unit guard
# ---------------------------------------------------------------------------


def test_wyckoff_card_and_readonly_references_contract() -> None:
    turning = {
        "window_days": 3,
        "change_pct": -4.25,
        "direction": "SHORT_TERM_NET_REDEMPTION",
        "turning": True,
    }
    rich = _mini_entry(
        "603659.SH",
        state="EQUILIBRIUM",
        hard_dir="NEUTRAL",
        position=4,
        side_code="LEFT_SIDE_NO_BOTTOM_FISHING",
        vpa={
            "code": "LOW_VOL_HIGH_BODY",
            "label": "低量高实体（异常：无量诱多/假突破，不追）",
            "bar_direction": "DOWN",
        },
        vap={
            "disclaimer": wa.VAP_DISCLAIMER,
            "support_hvn": {
                "available": True,
                "price_raw": 17.7039,
                "price_hfq": 77.0782,
                "vol_share": 0.16147,
            },
            "resistance_hvn": {
                "available": True,
                "price_raw": 20.0177,
                "price_hfq": 88.0,
                "vol_share": 0.1,
            },
        },
        events_today=[
            {
                "event_code": "VOLUME_PRICE_ANOMALY",
                "event_cn": "量价异常线索",
                "date": "2026-12-22",
            }
        ],
        sot={
            "status": "SOT_TOP_WARN",
            "last_top_warn": {"date": "2026-12-05", "event_cn": "突破幅度递减"},
        },
        retrace_50={"status": "RETRACE_50_SUPPLY_WARN", "wave_end_date": "2026-12-01"},
        spring={"latest": {"date": "2026-12-10", "event_cn": "弹簧测试成功"}},
        crisis={"latest": {"date": "2026-12-11", "event_cn": "1-3 日危机管理预警"}},
        hard_supply={
            "deadband_brief_cn": "硬供需中性摘要",
            "idea002_events": {"reduction_count": 5, "buyback_count": 1},
            "holder": {"stance": "CONVERGENCE"},
            "margin": {"stance": "LEVERAGE_INCREASE", "balance_changes": {"5": 0.12}},
        },
    )
    ws = resolve_wyckoff_supply(_mini_payload(rich), "603659.SH")
    assert ws["direction"] == "NEUTRAL"
    assert ws["vpa"]["bar_direction"] == "DOWN"
    assert "缩量/低量急挫" in ws["vpa"]["label"]
    assert "警惕无承接" in ws["vpa"]["label"]
    assert "诱多" not in json.dumps(ws, ensure_ascii=False)

    card = build_wyckoff_supply_card(
        ws,
        trend_direction="UP",
        main_judge_note="主裁判持仓结论：健康持有；本卡不改变主裁判结论",
    )
    assert card["boundary_note_cn"] == WYCKOFF_CARD_BOUNDARY_CN
    assert card["dim4_name"] == DIM4_NAME
    assert card["position"] == 4
    assert card["position_label"].startswith("位置 4")
    assert card["side_label_cn"] == "左手边（禁抄底）"
    assert card["wyckoff_state_cn"] == "供需均衡"
    assert card["vpa"]["code"] == "LOW_VOL_HIGH_BODY"
    assert card["vpa"]["bar_direction"] == "DOWN"
    assert card["vpa"]["bar_direction_cn"] == "下跌日"
    assert "缩量/低量急挫" in card["vpa"]["label"]
    assert "诱多" not in json.dumps(card, ensure_ascii=False)
    assert any("顶部需求衰减警示" in e for e in card["key_events_cn"])
    assert any("回撤 50%" in e for e in card["key_events_cn"])
    assert any("弹簧事件" in e for e in card["key_events_cn"])
    assert any("危机管理线索" in e for e in card["key_events_cn"])
    assert any("减持 5 条" in x for x in card["risk_highlights_cn"])
    assert any("暴增 +12.00%" in x for x in card["risk_highlights_cn"])
    assert any("筹码收敛" in x for x in card["risk_highlights_cn"])
    assert card["hard_supply_direction_cn"] == "中性"
    assert card["hard_supply_brief_cn"] == "硬供需中性摘要"
    assert "主裁判持仓结论：健康持有" in card["conflict_note_cn"]
    assert "不改变主裁判结论" in card["conflict_note_cn"]
    assert "左手边" in card["conflict_note_cn"]
    _assert_governance(card)

    vap_ref = build_vap_support_reference(ws)
    assert vap_ref["support_hvn_raw"] == pytest.approx(17.7039, abs=1e-4)
    assert vap_ref["support_hvn_hfq"] == pytest.approx(77.0782, abs=1e-4)
    assert vap_ref["support_vol_share"] == pytest.approx(0.16147, abs=1e-4)
    assert vap_ref["resistance_hvn_raw"] == pytest.approx(20.0177, abs=1e-4)
    assert "VAP 仅代表成交密集记忆区，非主动买/卖净流入" in vap_ref["disclaimer"]
    assert "仅作只读对照，不改动默认参考止损选择逻辑" in vap_ref["disclaimer"]
    _assert_governance(vap_ref)

    # ETF 3-day turning + left-hand weak structure -> DOWN with alert.
    etf_entry = _mini_entry(
        "515880.SH",
        state="EQUILIBRIUM",
        hard_dir="DEMAND",
        position=4,
        side_code="LEFT_SIDE_NO_BOTTOM_FISHING",
        short_term=turning,
        asset_kind="ETF",
        hard_supply={"deadband_brief_cn": "基金份额：份额显著净申购（近5日 +2.00%）"},
    )
    etf_ws = resolve_wyckoff_supply(_mini_payload(etf_entry), "515880.SH")
    etf_card = build_wyckoff_supply_card(
        etf_ws,
        trend_direction="DOWN",
        main_judge_note="主裁判买前闸门：红线拦截；本卡不改变七条红线结果",
    )
    assert etf_card["dim4_direction"] == "DOWN"
    assert etf_card["etf_short_term_alert_cn"] is not None
    assert "近 3 日" in etf_card["etf_short_term_alert_cn"]
    assert "急转净赎回" in etf_card["etf_short_term_alert_cn"]
    assert "-4.25%" in etf_card["etf_short_term_alert_cn"]
    assert "左手边" in etf_card["dim4_reason_cn"]
    assert "不改变七条红线结果" in etf_card["conflict_note_cn"]
    assert etf_card["hard_supply_direction"] == "DEMAND"
    assert "份额" in etf_card["hard_supply_brief_cn"]


def test_risk_ruler_units_new_high_and_zero_lot() -> None:
    cfg = load_books_config()
    etf_risk = compute_risk_block(
        entry_raw=1.234,
        raw_ratio=1.0,
        support_hvn_raw=1.10,
        prior_low_20_raw=None,
        resistance_hvn_raw=1.40,
        prior_high_60_raw=1.45,
        is_new_high_60=False,
        has_60d_window=True,
        config=cfg,
        asset_kind="ETF",
    )
    etf_ws = resolve_wyckoff_supply(
        _mini_payload(
            _mini_entry(
                "515880.SH",
                state="EQUILIBRIUM",
                hard_dir="NEUTRAL",
                risk=etf_risk,
                asset_kind="ETF",
            )
        ),
        "515880.SH",
    )
    ruler_etf = build_risk_ruler_reference(etf_ws)
    assert ruler_etf["status"] == "OK"
    assert ruler_etf["share_unit"] == "份"
    assert ruler_etf["binding_constraint"] == "RISK_RULER_1PCT"
    assert ruler_etf["binding_constraint_cn"] == "1% 单笔风险预算反推仓位（更保守）"
    assert ruler_etf["risk_ruler_shares_lot"] == 6400
    assert ruler_etf["recommended_shares_lot"] == 6400
    assert ruler_etf["recommended_display"] == "6400 份"
    assert "均按 100 股/份整手取整" in ruler_etf["share_unit_note"]
    assert ruler_etf["teaching_only_label"] == "教学试算·非实盘指令"
    etf_blob = json.dumps(ruler_etf, ensure_ascii=False)
    assert "6400 手" not in etf_blob
    assert "6400 份" in etf_blob
    _assert_governance(ruler_etf)

    new_high_risk = compute_risk_block(
        entry_raw=50.0,
        raw_ratio=1.0,
        support_hvn_raw=45.0,
        prior_low_20_raw=None,
        resistance_hvn_raw=None,
        prior_high_60_raw=None,
        is_new_high_60=True,
        has_60d_window=True,
        config=cfg,
        asset_kind="STOCK",
    )
    new_high_ws = resolve_wyckoff_supply(
        _mini_payload(
            _mini_entry(
                "002472.SZ",
                state="DEMAND_DOMINANT",
                hard_dir="DEMAND",
                risk=new_high_risk,
            )
        ),
        "002472.SZ",
    )
    ruler_nh = build_risk_ruler_reference(new_high_ws)
    assert ruler_nh["status"] == "OK"
    assert ruler_nh["share_unit"] == "股"
    assert ruler_nh["target_status"] == "NEW_HIGH_NO_UPPER_HVN"
    assert ruler_nh["target_raw"] is None
    assert ruler_nh["reward_risk_ratio"] is None
    assert ruler_nh["meets_reward_risk_3to1"] is None
    assert "移动止损" in ruler_nh["target_label"]
    assert "HVN" not in ruler_nh["target_label"]
    assert ruler_nh["recommended_shares_lot"] == 100
    assert ruler_nh["recommended_display"] == "100 股"
    nh_blob = json.dumps(ruler_nh, ensure_ascii=False)
    assert "100 手" not in nh_blob
    assert "100 股" in nh_blob

    zero_risk = compute_risk_block(
        entry_raw=100.0,
        raw_ratio=1.0,
        support_hvn_raw=91.0,
        prior_low_20_raw=None,
        resistance_hvn_raw=None,
        prior_high_60_raw=None,
        is_new_high_60=False,
        has_60d_window=True,
        config=cfg,
        asset_kind="STOCK",
    )
    zero_ws = resolve_wyckoff_supply(
        _mini_payload(
            _mini_entry("603662.SH", state="DEMAND_DOMINANT", hard_dir="DEMAND", risk=zero_risk)
        ),
        "603662.SH",
    )
    ruler_zero = build_risk_ruler_reference(zero_ws)
    assert ruler_zero["recommended_shares_lot"] == 0
    assert ruler_zero["binding_constraint"] == "ZERO_LOT"
    assert "不允许开仓" in ruler_zero["binding_constraint_cn"]
    assert "0 手" not in ruler_zero["binding_constraint_cn"]
    assert ruler_zero["recommended_display"] == "0 股"

    # The 100x bug guard also holds for every unit string in the reference.
    for ruler in (ruler_etf, ruler_nh, ruler_zero):
        for key in ("risk_ruler_display", "initial_cap_display", "recommended_display"):
            display = ruler[key]
            if display is not None:
                assert display.endswith(("份", "股"))
                assert not display.endswith("手")


# ---------------------------------------------------------------------------
# 7. Pre-trade mounting (evaluate_pre_trade_plan + batch_preline_34)
# ---------------------------------------------------------------------------


def test_pre_trade_mounts_card_and_references_without_changing_redlines(
    rules: dict[str, Any],
    v4: dict[str, Any],
    d7: dict[str, Any],
    d6: dict[str, Any],
) -> None:
    stock = gate.normalize_stock(v4["stocks"]["600309.SH"])
    payload = _mini_payload(_mini_entry("600309.SH", state="DEMAND_DOMINANT", hard_dir="DEMAND"))
    before = gate.evaluate_pre_trade_plan(_base_plan(), rules, stock, GOOD_MARKET, None)
    after = gate.evaluate_pre_trade_plan(
        _base_plan(),
        rules,
        stock,
        GOOD_MARKET,
        None,
        wyckoff_m25_payload=payload,
    )
    for key in ("verdict", "redlines", "stop_plan", "take_profit", "checklist_8", "reasons"):
        assert after[key] == before[key], key
    card = after["wyckoff_supply_card"]
    assert card["dim4_direction"] == "UP"
    assert card["dim4_direction_cn"] == "偏多"
    assert card["wyckoff_state_cn"] == "需求占优"
    assert card["boundary_note_cn"] == WYCKOFF_CARD_BOUNDARY_CN
    assert "本卡不改变七条红线结果" in card["conflict_note_cn"]
    assert before["wyckoff_supply_card"]["dim4_direction"] == "UNKNOWN"
    assert VAP_REQUIRED_KEYS <= set(after["vap_support_reference"])
    assert after["risk_ruler_reference"]["teaching_only_label"] == "教学试算·非实盘指令"
    _assert_governance(card)
    _assert_governance(after["vap_support_reference"])
    _assert_governance(after["risk_ruler_reference"])

    # Passing a pre-resolved ws through wyckoff_supply works identically.
    resolved = resolve_wyckoff_supply(payload, "600309.SH")
    via_supply = gate.evaluate_pre_trade_plan(
        _base_plan(),
        rules,
        stock,
        GOOD_MARKET,
        None,
        wyckoff_supply=resolved,
    )
    assert via_supply["wyckoff_supply_card"] == card
    assert via_supply["redlines"] == before["redlines"]

    # Missing stock record still mounts degraded read-only outputs.
    missing = gate.evaluate_pre_trade_plan(
        _base_plan(code="999999.SH"),
        rules,
        None,
        GOOD_MARKET,
        None,
        wyckoff_m25_payload=payload,
    )
    assert missing["verdict"] == "PLAN_NEEDS_REVISION"
    assert missing["wyckoff_supply_card"]["dim4_direction"] == "UNKNOWN"
    assert VAP_REQUIRED_KEYS <= set(missing["vap_support_reference"])

    # Batch precheck: same summary and redline results, row-level cards mounted.
    market = gate.build_market_context(d7)
    sector = gate.build_sector_context(d6)
    batch_before = gate.batch_preline_34(v4, rules, market, sector, None)
    batch_after = gate.batch_preline_34(
        v4,
        rules,
        market,
        sector,
        None,
        wyckoff_by_symbol={"600309.SH": payload["user_symbols"][0]},
    )
    assert batch_after["summary"] == batch_before["summary"]
    rows_before = {r["code"]: r for r in batch_before["stocks"]}
    rows_after = {r["code"]: r for r in batch_after["stocks"]}
    for code, br in rows_before.items():
        ar = rows_after[code]
        assert ar["precheck_verdict"] == br["precheck_verdict"]
        assert ar["redline_results"] == br["redline_results"]
        assert ar["stop_plan"] == br["stop_plan"]
    assert rows_after["600309.SH"]["wyckoff_supply_card"]["dim4_direction"] == "UP"
    assert rows_after["002371.SZ"]["wyckoff_supply_card"]["dim4_direction"] == "UNKNOWN"


# ---------------------------------------------------------------------------
# 8. Banned actor phrases = 0 and governance flags
# ---------------------------------------------------------------------------


def test_zero_unsourced_actor_phrases_and_governance(
    rules: dict[str, Any],
    ledger: dict[str, Any],
    v4: dict[str, Any],
    d7: dict[str, Any],
    d6: dict[str, Any],
    d5: dict[str, Any],
) -> None:
    m25 = _mini_payload(
        _mini_entry(
            "600309.SH",
            state="EQUILIBRIUM",
            hard_dir="NEUTRAL",
            position=4,
            side_code="LEFT_SIDE_NO_BOTTOM_FISHING",
            vpa={
                "code": "LOW_VOL_HIGH_BODY",
                "label": "低量高实体（异常：无量诱多/假突破，不追）",
                "bar_direction": "DOWN",
            },
            hard_supply={
                "deadband_brief_cn": "硬供需中性摘要",
                "idea002_events": {"reduction_count": 2, "buyback_count": 0},
            },
        ),
        _mini_entry("002371.SZ", state="DEMAND_DOMINANT", hard_dir="DEMAND"),
        _mini_entry("601138.SH", state="SUPPLY_PRESSURE", hard_dir="SUPPLY"),
        _mini_entry("601818.SH", state="DISTRIBUTION_WATCH", hard_dir="SUPPLY"),
    )
    payload = gate.build_workbench(
        v4_payload=v4,
        market_payload=d7,
        sector_payload=d6,
        valuation_payload=d5,
        rules=rules,
        ledger=ledger,
        wyckoff_m25_payload=m25,
    )
    blob = json.dumps(payload, ensure_ascii=False)
    for word in FORBIDDEN_WORDS:
        assert word not in blob, word
    assert "诱多" not in json.dumps(
        _holding_by_code(payload, "600309.SH")["wyckoff_supply_card"], ensure_ascii=False
    )
    assert "主力痕迹" not in blob
    assert "主力痕迹" not in Path(gate.__file__).read_text(encoding="utf-8")
    assert "主力痕迹" not in Path(wa.__file__).read_text(encoding="utf-8")

    card = _holding_by_code(payload, "600309.SH")["wyckoff_supply_card"]
    assert card["dim4_name"] == DIM4_NAME == "供需与筹码证据(威科夫×硬供需)"
    assert payload["status"] == "PROPOSED"
    assert payload["authority"] is False
    assert payload["investment_value"] == "UNKNOWN"
    assert payload["live_execution_blocked"] is True
    assert payload["broker_connected"] is False
    assert payload["governance"]["status"] == "PROPOSED"
    _assert_governance(card)
    _assert_governance(_holding_by_code(payload, "600309.SH")["vap_support_reference"])
    _assert_governance(_holding_by_code(payload, "600309.SH")["risk_ruler_reference"])

    # Determinism: two identical calls produce identical cards.
    again = gate.audit_holdings_post_close(
        ledger,
        v4,
        rules,
        gate.build_market_context(d7),
        gate.build_sector_context(d6),
        wyckoff_m25_payload=m25,
    )
    first = gate.audit_holdings_post_close(
        ledger,
        v4,
        rules,
        gate.build_market_context(d7),
        gate.build_sector_context(d6),
        wyckoff_m25_payload=m25,
    )
    assert json.dumps(again, sort_keys=True, ensure_ascii=False) == json.dumps(
        first, sort_keys=True, ensure_ascii=False
    )


def test_public_exports_include_adapter() -> None:
    from trading_system import research_audit

    for name in (
        "DIM4_NAME",
        "WYCKOFF_CARD_BOUNDARY_CN",
        "build_risk_ruler_reference",
        "build_vap_support_reference",
        "build_wyckoff_supply_card",
        "resolve_wyckoff_supply",
        "wyckoff_adapter",
    ):
        assert hasattr(research_audit, name), name
