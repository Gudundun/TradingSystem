"""Pure-offline tests for the user-confirmed personal discipline risk policy.

Covers the 2026-12-25 personal risk policy patch:
* config values and normalized helper defaults;
* single-stock 20% cap and add-on-loss hard block in NO_FULL_POSITION;
* -10% new-position hard stop floor vs tighter technical stop;
* legacy trapped holdings exempt from retro S2/S4 hard stop;
* new holdings without locked stop auto-apply the -10% floor;
* zero behavior change on the existing sample holdings ledger.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from tests.test_module3_discipline_gate import (
    GOOD_MARKET,
    _base_plan,
    _build_d6,
    _build_d7,
    _build_v4,
    _single_holding_ledger,
)
from trading_system.research_audit import discipline_gate as gate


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


def _stock(v4: dict[str, Any], code: str = "600309.SH") -> dict[str, Any]:
    return gate.normalize_stock(v4["stocks"][code])


def _blocked_detail(result: dict[str, Any], rid: str) -> str:
    redlines = result["redlines"]
    assert redlines is not None
    item = next(r for r in redlines["results"] if r["id"] == rid)
    return str(item["detail"])


def _audit_one(
    rules: dict[str, Any],
    v4: dict[str, Any],
    d7: dict[str, Any],
    d6: dict[str, Any],
    holding: dict[str, Any],
) -> dict[str, Any]:
    result = gate.audit_holdings_post_close(
        {"holdings": [holding]},
        v4,
        rules,
        gate.build_market_context(d7),
        gate.build_sector_context(d6),
    )
    holding_result: dict[str, Any] = result["holdings"][0]
    return holding_result


# ---------------------------------------------------------------------------
# 1. Config and helper normalization
# ---------------------------------------------------------------------------


def test_config_and_policy_helper_values(rules: dict[str, Any]) -> None:
    assert rules["position_rules"]["single_stock_max_pct"] == 0.2
    policy = rules["personal_risk_policy"]
    assert policy["user_confirmed_date"] == "2026-12-25"
    assert policy["single_stock_max_pct"] == 0.2
    assert policy["new_position_hard_stop_pct"] == -0.1
    assert policy["legacy_holding_policy"] == "LEGACY_HOLDING_EXEMPT_FROM_RETRO_STOP"
    assert policy["legacy_no_average_down_on_loss"] is True
    assert "严禁浮亏摊平" in policy["note"]
    assert "20%" in policy["note"]
    assert "-10%" in policy["note"]

    normalized = gate._personal_risk_policy(rules)
    assert normalized["single_stock_max_pct"] == 0.2
    assert normalized["new_position_hard_stop_pct"] == -0.1
    assert normalized["legacy_holding_policy"] == "LEGACY_HOLDING_EXEMPT_FROM_RETRO_STOP"
    assert normalized["legacy_no_average_down_on_loss"] is True

    defaults = gate._personal_risk_policy({})
    assert defaults["single_stock_max_pct"] == 0.2
    assert defaults["new_position_hard_stop_pct"] == -0.1
    assert defaults["legacy_holding_policy"] == "LEGACY_HOLDING_EXEMPT_FROM_RETRO_STOP"
    assert defaults["legacy_no_average_down_on_loss"] is True


# ---------------------------------------------------------------------------
# 2. Single-stock 20% cap
# ---------------------------------------------------------------------------


def test_single_stock_cap_blocks_above_20pct(rules: dict[str, Any], v4: dict[str, Any]) -> None:
    stock = _stock(v4)
    blocked = gate.evaluate_pre_trade_plan(
        _base_plan(proposed_single_stock_pct=0.25), rules, stock, GOOD_MARKET, None
    )
    assert "NO_FULL_POSITION" in blocked["redlines"]["blocked_ids"]
    assert blocked["verdict"] == "PLAN_BLOCKED_BY_REDLINE"
    detail = _blocked_detail(blocked, "NO_FULL_POSITION")
    assert "SINGLE_STOCK_CAP_EXCEEDED" in detail
    assert "single_stock_max_pct=0.2" in detail

    allowed = gate.evaluate_pre_trade_plan(
        _base_plan(proposed_single_stock_pct=0.2), rules, stock, GOOD_MARKET, None
    )
    assert "NO_FULL_POSITION" not in allowed["redlines"]["blocked_ids"]
    assert allowed["verdict"] == "PLAN_APPROVED_FOR_HUMAN_SIGN"


def test_single_stock_cap_uses_normalized_policy_value(
    rules: dict[str, Any], v4: dict[str, Any]
) -> None:
    custom = copy.deepcopy(rules)
    custom["personal_risk_policy"]["single_stock_max_pct"] = 0.15
    result = gate.evaluate_pre_trade_plan(
        _base_plan(proposed_single_stock_pct=0.16), custom, _stock(v4), GOOD_MARKET, None
    )
    assert "NO_FULL_POSITION" in result["redlines"]["blocked_ids"]
    assert "single_stock_max_pct=0.15" in _blocked_detail(result, "NO_FULL_POSITION")


# ---------------------------------------------------------------------------
# 3. Add-on-loss hard block
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "overrides",
    [
        {"is_add_on_loss": True},
        {"legacy_holding": True, "action": "ADD", "current_pnl_pct": -0.12},
        {"legacy_holding": True, "action": "add", "current_pnl_pct": -0.0001},
    ],
)
def test_add_on_loss_is_hard_blocked(
    rules: dict[str, Any], v4: dict[str, Any], overrides: dict[str, Any]
) -> None:
    result = gate.evaluate_pre_trade_plan(
        _base_plan(**overrides), rules, _stock(v4), GOOD_MARKET, None
    )
    assert "NO_FULL_POSITION" in result["redlines"]["blocked_ids"]
    assert result["verdict"] == "PLAN_BLOCKED_BY_REDLINE"
    detail = _blocked_detail(result, "NO_FULL_POSITION")
    assert "NO_ADD_ON_LOSS / 严禁浮亏摊平" in detail


@pytest.mark.parametrize(
    "overrides",
    [
        {"legacy_holding": True, "action": "ADD", "current_pnl_pct": 0.05},
        {"legacy_holding": True, "action": "BUY", "current_pnl_pct": -0.12},
        {"legacy_holding": False, "action": "ADD", "current_pnl_pct": -0.12},
    ],
)
def test_add_on_loss_guard_does_not_block_other_cases(
    rules: dict[str, Any], v4: dict[str, Any], overrides: dict[str, Any]
) -> None:
    result = gate.evaluate_pre_trade_plan(
        _base_plan(**overrides), rules, _stock(v4), GOOD_MARKET, None
    )
    assert "NO_FULL_POSITION" not in result["redlines"]["blocked_ids"]
    assert result["verdict"] == "PLAN_APPROVED_FOR_HUMAN_SIGN"


# ---------------------------------------------------------------------------
# 4. New-position -10% hard stop floor
# ---------------------------------------------------------------------------


def test_new_position_hard_stop_floor_raises_looser_technical_stop(
    rules: dict[str, Any], v4: dict[str, Any]
) -> None:
    stock = _stock(v4)
    result = gate.compute_stop_plan(
        "UPTREND_PULLBACK",
        stock,
        rules,
        anchors={"pattern_stop_price": 1700.0},
        entry_price_hfq=2000.0,
    )
    assert result["status"] == "OK"
    assert result["stop_price_hfq"] == 1800.0
    assert result["hard_stop_cap_applied"] is True
    assert result["new_position_hard_stop_hfq"] == 1800.0
    assert result["new_position_hard_stop_pct"] == -0.1
    assert "PERSONAL_HARD_STOP_FLOOR" in result["anchor_source"]
    ratio = stock["raw_close"] / stock["hfq_close"]
    assert result["stop_price_raw_ref"] == round(1800.0 * ratio, 4)
    assert result["stop_distance_pct"] == round(1800.0 / stock["hfq_close"] - 1.0, 6)


def test_tighter_technical_stop_is_kept_unchanged(
    rules: dict[str, Any], v4: dict[str, Any]
) -> None:
    stock = _stock(v4)
    result = gate.compute_stop_plan(
        "UPTREND_PULLBACK",
        stock,
        rules,
        anchors={"pattern_stop_price": 1880.0},
        entry_price_hfq=2000.0,
    )
    assert result["status"] == "OK"
    assert result["stop_price_hfq"] == 1880.0
    assert result["hard_stop_cap_applied"] is False
    assert result["new_position_hard_stop_hfq"] == 1800.0
    assert result["new_position_hard_stop_pct"] == -0.1
    assert "PERSONAL_HARD_STOP_FLOOR" not in result["anchor_source"]


def test_explicit_stop_and_missing_entry_keep_original_behavior(
    rules: dict[str, Any], v4: dict[str, Any]
) -> None:
    stock = _stock(v4)
    explicit = gate.compute_stop_plan(
        "UPTREND_PULLBACK",
        stock,
        rules,
        anchors={"pattern_stop_price": 1700.0},
        explicit_stop_hfq=1700.0,
        entry_price_hfq=2000.0,
    )
    assert explicit["stop_price_hfq"] == 1700.0
    assert explicit["hard_stop_cap_applied"] is False
    assert explicit["anchor_source"] == "EXPLICIT_STOP"

    no_entry = gate.compute_stop_plan(
        "UPTREND_PULLBACK",
        stock,
        rules,
        anchors={"pattern_stop_price": 1700.0},
    )
    assert no_entry["stop_price_hfq"] == 1700.0
    assert "hard_stop_cap_applied" not in no_entry
    assert "new_position_hard_stop_hfq" not in no_entry
    assert "new_position_hard_stop_pct" not in no_entry


def test_missing_anchor_uses_hard_stop_floor_when_entry_provided(
    rules: dict[str, Any], v4: dict[str, Any]
) -> None:
    stock = copy.deepcopy(_stock(v4))
    stock["ma20_hfq"] = None
    result = gate.compute_stop_plan(
        "UPTREND_PULLBACK",
        stock,
        rules,
        anchors={},
        entry_price_hfq=2000.0,
    )
    assert result["status"] == "OK"
    assert result["stop_price_hfq"] == 1800.0
    assert result["hard_stop_cap_applied"] is True
    assert result["anchor_source"] == "PERSONAL_HARD_STOP_FLOOR"
    assert result["fallback_used"] is True

    without_entry = gate.compute_stop_plan("UPTREND_PULLBACK", stock, rules, anchors={})
    assert without_entry["status"] == "MISSING_STOP_ANCHOR"


def test_evaluate_pre_trade_plan_passes_entry_price_and_mounts_policy(
    rules: dict[str, Any], v4: dict[str, Any]
) -> None:
    stock = _stock(v4)
    base = gate.evaluate_pre_trade_plan(_base_plan(), rules, stock, GOOD_MARKET, None)
    # entry 2232.0 -> -10% floor 2008.8; technical stop 2200.0 is tighter.
    assert base["stop_plan"]["stop_price_hfq"] == 2200.0
    assert base["stop_plan"]["hard_stop_cap_applied"] is False
    assert base["stop_plan"]["new_position_hard_stop_hfq"] == 2008.8
    assert base["stop_plan"]["new_position_hard_stop_pct"] == -0.1
    assert base["personal_risk_policy"]["single_stock_max_pct"] == 0.2
    assert base["personal_risk_policy"]["new_position_hard_stop_pct"] == -0.1
    assert base["verdict"] == "PLAN_APPROVED_FOR_HUMAN_SIGN"

    raised = gate.evaluate_pre_trade_plan(
        _base_plan(entry_price_hfq=2500.0, anchors={"pattern_stop_price": 2200.0}),
        rules,
        stock,
        GOOD_MARKET,
        None,
    )
    assert raised["stop_plan"]["stop_price_hfq"] == 2250.0
    assert raised["stop_plan"]["hard_stop_cap_applied"] is True
    assert raised["stop_plan"]["new_position_hard_stop_hfq"] == 2250.0

    missing = gate.evaluate_pre_trade_plan(
        _base_plan(code="999999.SH"), rules, None, GOOD_MARKET, None
    )
    assert missing["personal_risk_policy"]["single_stock_max_pct"] == 0.2


# ---------------------------------------------------------------------------
# 5. Legacy trapped holdings: exempt from retro stop, no average down
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "legacy_marker",
    [
        {"legacy_holding": True},
        {"exempt_from_retro_stop": True},
        {"position_origin": "LEGACY_TRAPPED"},
        {"position_origin": "legacy_holding"},
    ],
)
def test_legacy_holding_exempt_from_retro_s2_s4(
    rules: dict[str, Any],
    v4: dict[str, Any],
    d7: dict[str, Any],
    d6: dict[str, Any],
    legacy_marker: dict[str, Any],
) -> None:
    holding: dict[str, Any] = _single_holding_ledger(
        "600309.SH",
        locked_stop_price_hfq=2300.0,
        highest_hfq_since_entry=2600.0,
        **legacy_marker,
    )["holdings"][0]
    result = _audit_one(rules, v4, d7, d6, holding)
    assert result["verdict"] == "HOLD_HEALTHY"
    assert result["triggered_ids"] == []
    triggers = {t["id"]: t for t in result["triggers"]}
    s2 = triggers["S2_HARD_STOP_BREACHED"]
    assert s2["triggered"] is False
    assert s2["severity"] is None
    assert s2["exempt_from_retro_stop"] is True
    assert s2["policy_code"] == "LEGACY_HOLDING_EXEMPT_FROM_RETRO_STOP"
    assert s2["raw_hard_stop_breached"] is True
    assert "历史遗留旧持仓豁免回溯硬止损，不回溯强割，严禁浮亏摊平" in s2["detail"]
    s4 = triggers["S4_TRAILING_OR_TARGET"]
    assert s4["triggered"] is False
    assert s4["severity"] is None
    assert s4["exempt_from_retro_stop"] is True
    assert s4["policy_code"] == "LEGACY_HOLDING_EXEMPT_FROM_RETRO_STOP"
    assert s4["raw_trailing_breached"] is True
    assert "历史遗留旧持仓豁免回溯移动止损，不回溯强割，严禁浮亏摊平" in s4["detail"]
    assert result["legacy_holding"] is True
    assert result["legacy_holding_policy"] == "LEGACY_HOLDING_EXEMPT_FROM_RETRO_STOP"
    assert result["add_on_loss_blocked"] is True
    assert result["legacy_guard_note_cn"] == (
        "历史被套旧持仓不回溯强割，严禁浮亏摊平；后续新开仓严格执行 -10% 硬止损"
    )


def test_non_legacy_holding_with_same_params_still_triggers_s2_s4(
    rules: dict[str, Any], v4: dict[str, Any], d7: dict[str, Any], d6: dict[str, Any]
) -> None:
    holding: dict[str, Any] = _single_holding_ledger(
        "600309.SH",
        locked_stop_price_hfq=2300.0,
        highest_hfq_since_entry=2600.0,
    )["holdings"][0]
    result = _audit_one(rules, v4, d7, d6, holding)
    assert result["verdict"] == "EXIT_TRIGGERED"
    assert "S2_HARD_STOP_BREACHED" in result["triggered_ids"]
    assert "S4_TRAILING_OR_TARGET" in result["triggered_ids"]
    assert "legacy_holding" not in result
    assert result["single_stock_max_pct"] == 0.2
    assert result["single_stock_cap_exceeded"] is False


def test_legacy_holding_target_reached_still_trims(
    rules: dict[str, Any], v4: dict[str, Any], d7: dict[str, Any], d6: dict[str, Any]
) -> None:
    holding: dict[str, Any] = _single_holding_ledger(
        "600309.SH",
        locked_stop_price_hfq=1000.0,
        highest_hfq_since_entry=2232.0978,
        first_target_price_hfq=2000.0,
        legacy_holding=True,
    )["holdings"][0]
    result = _audit_one(rules, v4, d7, d6, holding)
    s4 = next(t for t in result["triggers"] if t["id"] == "S4_TRAILING_OR_TARGET")
    assert s4["triggered"] is True
    assert s4["severity"] == "TRIM"
    assert "S4_TRAILING_OR_TARGET" in result["triggered_ids"]
    assert result["verdict"] == "TRIM_HALF_WARN"


def test_legacy_holding_without_locked_stop_does_not_auto_derive(
    rules: dict[str, Any], v4: dict[str, Any], d7: dict[str, Any], d6: dict[str, Any]
) -> None:
    holding: dict[str, Any] = _single_holding_ledger(
        "600309.SH",
        locked_stop_price_hfq=None,
        legacy_holding=True,
    )["holdings"][0]
    result = _audit_one(rules, v4, d7, d6, holding)
    assert result["locked_stop_price_hfq"] is None


# ---------------------------------------------------------------------------
# 6. New holdings without locked stop auto-apply the -10% floor
# ---------------------------------------------------------------------------


def test_new_holding_without_locked_stop_auto_uses_minus_10pct(
    rules: dict[str, Any], v4: dict[str, Any], d7: dict[str, Any], d6: dict[str, Any]
) -> None:
    holding: dict[str, Any] = _single_holding_ledger(
        "600309.SH",
        locked_stop_price_hfq=None,
        entry_price_hfq=2232.0978,
        highest_hfq_since_entry=2232.0978,
    )["holdings"][0]
    result = _audit_one(rules, v4, d7, d6, holding)
    expected_stop = round(2232.0978 * 0.9, 4)
    assert expected_stop == 2008.888
    assert result["locked_stop_price_hfq"] == expected_stop
    ratio = result["raw_close"] / result["hfq_close"]
    assert result["locked_stop_price_raw_ref"] == round(expected_stop * ratio, 4)
    assert result["stop_distance_pct"] == round(expected_stop / result["hfq_close"] - 1.0, 6)
    assert "S2_HARD_STOP_BREACHED" not in result["triggered_ids"]
    assert result["verdict"] == "HOLD_HEALTHY"


def test_new_holding_auto_hard_stop_triggers_s2_when_breached(
    rules: dict[str, Any], v4: dict[str, Any], d7: dict[str, Any], d6: dict[str, Any]
) -> None:
    holding: dict[str, Any] = _single_holding_ledger(
        "601138.SH",
        locked_stop_price_hfq=None,
        entry_price_hfq=46.075,
        highest_hfq_since_entry=46.075,
    )["holdings"][0]
    result = _audit_one(rules, v4, d7, d6, holding)
    expected_stop = round(46.075 * 0.9, 4)
    assert expected_stop == 41.4675
    assert result["locked_stop_price_hfq"] == expected_stop
    s2 = next(t for t in result["triggers"] if t["id"] == "S2_HARD_STOP_BREACHED")
    assert s2["triggered"] is True
    assert s2["severity"] == "EXIT"
    assert "S2_HARD_STOP_BREACHED" in result["triggered_ids"]
    assert result["verdict"] == "EXIT_TRIGGERED"


def test_explicit_locked_stop_is_preserved(
    rules: dict[str, Any],
    v4: dict[str, Any],
    d7: dict[str, Any],
    d6: dict[str, Any],
    ledger: dict[str, Any],
) -> None:
    result = gate.audit_holdings_post_close(
        ledger, v4, rules, gate.build_market_context(d7), gate.build_sector_context(d6)
    )
    expected = {
        "600309.SH": 2000.0,
        "002371.SZ": 3150.0,
        "601138.SH": 44.695,
        "601818.SH": 5.6,
    }
    by_code = {h["code"]: h for h in result["holdings"]}
    for code, stop in expected.items():
        assert by_code[code]["locked_stop_price_hfq"] == stop


# ---------------------------------------------------------------------------
# 7. Existing sample ledger and 34-stock precheck have zero behavior change
# ---------------------------------------------------------------------------


def test_sample_ledger_behavior_unchanged(
    rules: dict[str, Any],
    v4: dict[str, Any],
    d7: dict[str, Any],
    d6: dict[str, Any],
    ledger: dict[str, Any],
) -> None:
    result = gate.audit_holdings_post_close(
        ledger, v4, rules, gate.build_market_context(d7), gate.build_sector_context(d6)
    )
    by_code = {h["code"]: h for h in result["holdings"]}
    assert result["summary"]["verdict_counts"] == {
        "HOLD_HEALTHY": 1,
        "TRIM_HALF_WARN": 1,
        "EXIT_TRIGGERED": 2,
    }
    assert by_code["600309.SH"]["verdict"] == "HOLD_HEALTHY"
    assert by_code["600309.SH"]["triggered_ids"] == []
    assert by_code["002371.SZ"]["verdict"] == "TRIM_HALF_WARN"
    assert by_code["002371.SZ"]["triggered_ids"] == ["S4_TRAILING_OR_TARGET"]
    assert "S2_HARD_STOP_BREACHED" in by_code["601138.SH"]["triggered_ids"]
    assert "S6_FIVE_DIM_GE3_DOWN" in by_code["601138.SH"]["triggered_ids"]
    assert "S5_LOGIC_FUNDAMENTAL_BREAK" in by_code["601818.SH"]["triggered_ids"]
    assert "S6_FIVE_DIM_GE3_DOWN" in by_code["601818.SH"]["triggered_ids"]
    for holding in result["holdings"]:
        assert "legacy_holding" not in holding
        assert holding["single_stock_max_pct"] == 0.2
        assert holding["single_stock_cap_exceeded"] is False
    summary_policy = result["summary"]["personal_risk_policy"]
    assert summary_policy["single_stock_max_pct"] == 0.2
    assert summary_policy["new_position_hard_stop_pct"] == -0.1
    assert summary_policy["legacy_holding_policy"] == "LEGACY_HOLDING_EXEMPT_FROM_RETRO_STOP"
    assert summary_policy["legacy_no_average_down_on_loss"] is True

    pre = gate.batch_preline_34(
        v4,
        rules,
        gate.build_market_context(d7),
        gate.build_sector_context(d6),
        None,
    )
    assert pre["summary"]["total"] == 34
    assert pre["summary"]["redline_passed"] == 18
    assert pre["summary"]["redline_blocked"] == 16
