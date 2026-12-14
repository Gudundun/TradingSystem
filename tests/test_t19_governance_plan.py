"""Tests for T19 Formal Gate 3 V1 IPS governance and plan bundle engine."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Literal

import pytest
from pydantic import ValidationError

from trading_system.t19_shadow.contracts import (
    Gate1EvidencePayload,
    Gate2ResearchPayload,
    MarketPriceEvidence,
    ResearchClaim,
)
from trading_system.t19_shadow.governance_plan import (
    FormalGate3DecisionBundle,
    IPSGovernanceConfig,
    PortfolioPositionContext,
    build_formal_gate3_bundle,
)

AS_OF_DATE = date(2026, 12, 14)


def _metrics() -> dict[str, dict[str, Any]]:
    return {
        "revenue": {
            "label": "营业收入",
            "current": {
                "state": "VALUE",
                "value": "221488251000.00",
                "raw": "221,488,251,000.00",
            },
            "prior_or_yoy": {"state": "VALUE", "value": "13.59", "raw": "13.59%"},
            "ytd": {
                "state": "VALUE",
                "value": "566303672000.00",
                "raw": "566,303,672,000.00",
            },
            "ytd_yoy": {"state": "VALUE", "value": "0.01", "raw": "0.01%"},
        },
        "net_profit": {
            "label": "归属于上市公司股东的净利润",
            "current": {
                "state": "VALUE",
                "value": "10019570000.00",
                "raw": "10,019,570,000.00",
            },
            "prior_or_yoy": {"state": "VALUE", "value": "28.08", "raw": "28.08%"},
            "ytd": {
                "state": "VALUE",
                "value": "22344978000.00",
                "raw": "22,344,978,000.00",
            },
            "ytd_yoy": {"state": "VALUE", "value": "-4.24", "raw": "-4.24%"},
        },
        "operating_cashflow": {
            "label": "经营活动产生的现金流量净额",
            "current": {"state": "UNDISCLOSED", "value": None, "raw": "—"},
            "prior_or_yoy": {"state": "UNDISCLOSED", "value": None, "raw": "—"},
            "ytd": {
                "state": "VALUE",
                "value": "54469572000.00",
                "raw": "54,469,572,000.00",
            },
            "ytd_yoy": {"state": "VALUE", "value": "33.36", "raw": "33.36%"},
        },
    }


def _gate1(
    *,
    symbol: str = "002594.SZ",
    security_name: str = "比亚迪",
    price: str = "98.50",
    price_date: str = "2026-12-13",
    unaudited: bool = True,
    metrics: dict[str, dict[str, Any]] | None = None,
) -> Gate1EvidencePayload:
    return Gate1EvidencePayload(
        symbol=symbol,
        pdf_filename="BYD_2026Q3.pdf",
        pdf_sha256="a" * 64,
        pdf_cas_key="cas-gate1-byd",
        extractor="cn-quarterly-pdf@1",
        page_count=2,
        security_code=symbol.split(".")[0],
        security_name=security_name,
        announcement_no="2026-045",
        report_period="2026Q3",
        report_title="2026年第三季度报告",
        unaudited=unaudited,
        unaudited_quote="第三季度财务会计报告是否经过审计：否" if unaudited else "",
        currency="元",
        currency_source="EXPLICIT_RMB_CNY",
        layout="Q3_FOUR_COL",
        period_header="本报告期 本报告期比上年同期增减 年初至报告期末 年初至报告期末比上年同期增减",
        metrics=metrics if metrics is not None else _metrics(),
        market_price=MarketPriceEvidence(
            symbol=symbol,
            price_cny=price,
            price_date=price_date,
            source="stub_quote",
            observed_at=datetime(2026, 12, 13, 6, 30, tzinfo=UTC),
        ),
        pit_cutoff_at=datetime(2026, 12, 13, 7, 0, tzinfo=UTC),
    )


def _gate2(
    *,
    symbol: str = "002594.SZ",
    suggested_action: Literal["BUY", "HOLD", "WATCH"] = "BUY",
    stance: Literal["BULLISH", "NEUTRAL", "CAUTIOUS"] = "BULLISH",
    citation_check_passed: bool = True,
    citation_warnings: tuple[str, ...] = (),
) -> Gate2ResearchPayload:
    return Gate2ResearchPayload(
        symbol=symbol,
        report_period="2026Q3",
        thesis_headline="比亚迪2026Q3单季盈利提速，现金流充沛",
        summary="2026Q3单季营收与归母净利润同比增长，经营现金流改善。",
        stance=stance,
        suggested_action=suggested_action,
        bullish_points=("单季归母净利同比增长28.08%", "前三季经营现金流同比增长33.36%"),
        risk_points=("行业价格竞争可能压缩毛利率", "三季报未经审计"),
        claims=(
            ResearchClaim(
                metric_key="revenue",
                statement="Q3单季营收2214.88亿元",
                cited_value="221,488,251,000.00",
                page=2,
                quote="营业收入（元） 221,488,251,000.00",
            ),
        ),
        citation_check_passed=citation_check_passed,
        citation_warnings=citation_warnings,
        requested_model="workbuddy/deepseek-v4.1-flash",
        actual_provider="magpie-local",
        actual_model="workbuddy/deepseek-v4.1-flash",
        base_url="http://127.0.0.1:3425/v1",
        input_tokens=420,
        output_tokens=210,
        cached_tokens=64,
        latency_ms=125,
        prompt_cas_key="prompt-cas-key",
        response_cas_key="response-cas-key",
        gate1_artifact_sha256="b" * 64,
    )


def _portfolio(
    *,
    cash: str = "200000.00",
    existing_shares: int = 0,
    existing_avg_cost: str | None = None,
    other_value: str = "0.00",
) -> PortfolioPositionContext:
    return PortfolioPositionContext(
        cash_cny=Decimal(cash),
        existing_shares=existing_shares,
        existing_avg_cost_cny=Decimal(existing_avg_cost) if existing_avg_cost else None,
        other_positions_value_cny=Decimal(other_value),
    )


def _valuation(zone: str) -> dict[str, Any]:
    if zone == "UNDERVALUED":
        scenarios = {"BEAR": "82.00", "BASE": "105.00", "BULL": "125.00"}
    else:
        scenarios = {"BEAR": "65.00", "BASE": "78.00", "BULL": "92.00"}
    return {
        "valuation_zone": zone,
        "scenarios": {name: {"implied_price_cny": price} for name, price in scenarios.items()},
    }


def _checks_by_family(bundle: FormalGate3DecisionBundle, family: str) -> list[Any]:
    return [check for check in bundle.family_checks if check.family == family]


def test_watch_plan_zero_shares_with_fallback_price_zones() -> None:
    bundle = build_formal_gate3_bundle(
        _gate1(),
        _gate2(suggested_action="WATCH", stance="NEUTRAL"),
        _portfolio(),
        as_of_date=AS_OF_DATE,
    )

    assert bundle.schema_version == "t19.governance-plan@1"
    assert bundle.selected_action == "WATCH"
    assert bundle.target_shares == 0
    assert bundle.overall_governance_outcome == "PASS"
    assert bundle.human_override is None
    assert bundle.plan_expires_on == "2027-01-13"
    assert bundle.estimated_notional_cny == "0.00"
    assert bundle.estimated_commission_cny == "0.00"
    assert bundle.cash_after_estimate_cny == "200000.00"
    assert len(bundle.family_checks) == 10
    for family in (
        "InvestmentScopePolicy",
        "PortfolioConstraintPolicy",
        "ApprovalPolicy",
        "ExecutionPolicy",
    ):
        assert _checks_by_family(bundle, family)

    assert len(bundle.alternatives) == 3
    assert [alt.action for alt in bundle.alternatives] == ["BUY", "HOLD", "WATCH"]
    selected = [alt for alt in bundle.alternatives if alt.selected]
    assert len(selected) == 1
    assert selected[0].action == "WATCH"
    assert selected[0].target_shares == 0

    assert len(bundle.tranches) == 1
    assert bundle.tranches[0].shares == 0
    assert bundle.tranches[0].estimated_notional_cny == "0.00"
    assert "0 股" in bundle.tranches[0].label

    assert bundle.price_zones.reference_price_cny == "98.50"
    assert bundle.price_zones.entry_zone_cny == "93.58 ~ 98.50"
    assert bundle.price_zones.review_stop_cny == "90.62"
    assert "未提供完整结构化估值情景" in bundle.price_zones.basis
    assert "保守百分比" in bundle.price_zones.basis

    assert len(bundle.invalidation_triggers) >= 2
    assert any(
        "比亚迪" in trigger and "2026Q3" in trigger and "22344978000.00" in trigger
        for trigger in bundle.invalidation_triggers
    )
    assert any("54469572000.00" in trigger for trigger in bundle.invalidation_triggers)
    assert all(trigger.strip() for trigger in bundle.invalidation_triggers)
    assert bundle.key_unknowns


def test_normal_buy_plan_multi_tranche_and_three_candidates() -> None:
    bundle = build_formal_gate3_bundle(
        _gate1(),
        _gate2(suggested_action="BUY", stance="BULLISH"),
        _portfolio(),
        valuation=_valuation("UNDERVALUED"),
        as_of_date=AS_OF_DATE,
    )

    assert bundle.selected_action == "BUY"
    assert bundle.target_shares == 300
    assert bundle.overall_governance_outcome == "PASS"
    assert bundle.estimated_notional_cny == "29550.00"
    assert bundle.estimated_commission_cny == "7.39"
    assert bundle.cash_after_estimate_cny == "170442.61"
    assert bundle.total_equity_cny == "200000.00"
    assert bundle.post_single_weight_pct == "14.78"
    assert bundle.post_total_risk_pct == "14.78"
    assert bundle.post_cash_buffer_pct == "85.22"
    assert bundle.conviction == "HIGH"
    assert bundle.confidence == "MEDIUM"

    assert len(bundle.alternatives) == 3
    buy_alt, hold_alt, watch_alt = bundle.alternatives
    assert buy_alt.action == "BUY"
    assert buy_alt.selected is True
    assert buy_alt.target_shares == 300
    assert buy_alt.estimated_notional_cny == "29550.00"
    assert buy_alt.rejection_reason is None
    assert hold_alt.selected is False
    assert watch_alt.selected is False
    assert hold_alt.rejection_reason
    assert watch_alt.rejection_reason

    assert len(bundle.tranches) == 2
    first, second = bundle.tranches
    assert first.tranche_no == 1
    assert first.shares == 100
    assert second.tranche_no == 2
    assert second.shares == 200
    assert first.shares + second.shares == bundle.target_shares
    assert first.shares % 100 == 0
    assert second.shares % 100 == 0

    assert bundle.price_zones.reference_price_cny == "98.50"
    assert bundle.price_zones.entry_zone_cny == "82.00 ~ 105.00"
    assert bundle.price_zones.add_zone_cny == "≤ 82.00"
    assert bundle.price_zones.trim_zone_cny == "≥ 125.00"
    assert bundle.price_zones.review_stop_cny == "75.44"
    assert "BEAR=82.00" in bundle.price_zones.basis
    assert "BASE=105.00" in bundle.price_zones.basis
    assert "BULL=125.00" in bundle.price_zones.basis

    valuation_check = next(
        check for check in bundle.family_checks if check.rule_id == "APPROVAL_VALUATION_EXPENSIVE"
    )
    assert valuation_check.outcome == "PASS"
    assert "UNDERVALUED" in valuation_check.actual_value


def test_expensive_valuation_auto_downgrades_buy_to_watch() -> None:
    bundle = build_formal_gate3_bundle(
        _gate1(),
        _gate2(suggested_action="BUY", stance="BULLISH"),
        _portfolio(),
        valuation=_valuation("EXPENSIVE"),
        as_of_date=AS_OF_DATE,
    )

    assert bundle.selected_action == "WATCH"
    assert bundle.target_shares == 0
    assert bundle.overall_governance_outcome == "PASS"
    valuation_check = next(
        check for check in bundle.family_checks if check.rule_id == "APPROVAL_VALUATION_EXPENSIVE"
    )
    assert valuation_check.outcome == "WARN"
    assert "EXPENSIVE" in valuation_check.detail
    assert "降级" in valuation_check.detail

    buy_alt = bundle.alternatives[0]
    watch_alt = bundle.alternatives[2]
    assert buy_alt.action == "BUY"
    assert buy_alt.selected is False
    assert buy_alt.rejection_reason is not None
    assert "EXPENSIVE" in buy_alt.rejection_reason
    assert watch_alt.selected is True
    assert "EXPENSIVE" in watch_alt.summary
    assert bundle.tranches[0].shares == 0
    assert "EXPENSIVE" in bundle.tranches[0].condition
    assert bundle.price_zones.entry_zone_cny == "65.00 ~ 78.00"
    assert bundle.price_zones.review_stop_cny == "59.80"


def test_nonzero_holdings_reduce_budget_and_protect_cash_buffer() -> None:
    bundle = build_formal_gate3_bundle(
        _gate1(),
        _gate2(suggested_action="BUY", stance="BULLISH"),
        _portfolio(
            cash="500000.00",
            existing_shares=200,
            existing_avg_cost="91.00",
            other_value="100000.00",
        ),
        as_of_date=AS_OF_DATE,
    )

    assert bundle.selected_action == "BUY"
    assert bundle.target_shares == 700
    assert bundle.overall_governance_outcome == "PASS"
    assert bundle.total_equity_cny == "619700.00"
    assert bundle.estimated_notional_cny == "68950.00"
    assert bundle.estimated_commission_cny == "17.24"
    assert bundle.cash_after_estimate_cny == "431032.76"
    assert bundle.post_single_weight_pct == "14.31"
    assert bundle.post_total_risk_pct == "30.44"
    assert bundle.post_cash_buffer_pct == "69.56"
    assert bundle.alternatives[0].target_shares == 700
    assert Decimal(bundle.post_single_weight_pct) <= Decimal("15.00")
    assert Decimal(bundle.post_cash_buffer_pct) >= Decimal("20.00")

    no_room = build_formal_gate3_bundle(
        _gate1(),
        _gate2(suggested_action="BUY", stance="BULLISH"),
        _portfolio(cash="150000.00", existing_shares=300, other_value="40000.00"),
        as_of_date=AS_OF_DATE,
    )
    assert no_room.selected_action == "WATCH"
    assert no_room.target_shares == 0
    execution_check = next(
        check for check in no_room.family_checks if check.rule_id == "EXECUTION_LOT_CASH_T1"
    )
    assert "不足 1 手" in execution_check.detail
    assert no_room.alternatives[0].selected is False
    assert no_room.alternatives[0].rejection_reason is not None
    assert "不足 1 手" in no_room.alternatives[0].rejection_reason
    assert no_room.alternatives[2].selected is True
    assert "不足 1 手" in no_room.alternatives[2].summary


def test_citation_failure_blocks_unoverridden_buy() -> None:
    bundle = build_formal_gate3_bundle(
        _gate1(),
        _gate2(
            suggested_action="BUY",
            stance="BULLISH",
            citation_check_passed=False,
            citation_warnings=("Metric revenue cited_value mismatch",),
        ),
        _portfolio(),
        as_of_date=AS_OF_DATE,
    )

    assert bundle.selected_action == "WATCH"
    assert bundle.target_shares == 0
    assert bundle.overall_governance_outcome == "PASS"
    citation_check = next(
        check for check in bundle.family_checks if check.rule_id == "APPROVAL_CITATION_CHECK"
    )
    assert citation_check.outcome == "WARN"
    assert "引用核验" in citation_check.detail
    assert "Metric revenue cited_value mismatch" in citation_check.detail
    buy_alt = bundle.alternatives[0]
    assert buy_alt.selected is False
    assert buy_alt.rejection_reason is not None
    assert "引用核验" in buy_alt.rejection_reason
    assert any("引用核验警告" in unknown for unknown in bundle.key_unknowns)


def test_st_and_illegal_exchange_fail_investment_scope() -> None:
    st_bundle = build_formal_gate3_bundle(
        _gate1(security_name="*ST测试"),
        _gate2(suggested_action="BUY", stance="BULLISH"),
        _portfolio(),
        as_of_date=AS_OF_DATE,
    )
    assert st_bundle.overall_governance_outcome == "REJECT"
    st_scope = _checks_by_family(st_bundle, "InvestmentScopePolicy")
    assert any(check.outcome == "FAIL" for check in st_scope)
    st_eligibility = next(check for check in st_scope if check.rule_id == "SCOPE_ELIGIBILITY")
    assert st_eligibility.outcome == "FAIL"
    assert "ST" in st_eligibility.detail

    hk_bundle = build_formal_gate3_bundle(
        _gate1(symbol="00700.HK", security_name="腾讯控股"),
        _gate2(symbol="00700.HK", suggested_action="BUY", stance="BULLISH"),
        _portfolio(),
        as_of_date=AS_OF_DATE,
    )
    assert hk_bundle.overall_governance_outcome == "REJECT"
    hk_eligibility = next(
        check for check in hk_bundle.family_checks if check.rule_id == "SCOPE_ELIGIBILITY"
    )
    assert hk_eligibility.outcome == "FAIL"
    assert "HK" in hk_eligibility.detail

    stale_bundle = build_formal_gate3_bundle(
        _gate1(price_date="2026-12-01"),
        _gate2(suggested_action="BUY", stance="BULLISH"),
        _portfolio(),
        as_of_date=AS_OF_DATE,
    )
    assert stale_bundle.overall_governance_outcome == "REJECT"
    freshness = next(
        check for check in stale_bundle.family_checks if check.rule_id == "SCOPE_QUOTE_FRESHNESS"
    )
    assert freshness.outcome == "FAIL"
    assert "13 天" in freshness.detail


def test_valid_human_override_passes_and_is_recorded() -> None:
    reason = "人工复核后决定小仓位试建仓"
    bundle = build_formal_gate3_bundle(
        _gate1(),
        _gate2(suggested_action="WATCH", stance="NEUTRAL"),
        _portfolio(),
        valuation=_valuation("UNDERVALUED"),
        as_of_date=AS_OF_DATE,
        override_action="BUY",
        override_shares=200,
        override_reason=reason,
    )

    assert bundle.overall_governance_outcome == "PASS"
    assert bundle.selected_action == "BUY"
    assert bundle.target_shares == 200
    assert bundle.estimated_notional_cny == "19700.00"
    assert bundle.estimated_commission_cny == "5.00"
    assert bundle.cash_after_estimate_cny == "180295.00"
    assert bundle.post_single_weight_pct == "9.85"
    assert bundle.human_override is not None
    assert bundle.human_override.applied is True
    assert bundle.human_override.original_action == "WATCH"
    assert bundle.human_override.original_shares == 0
    assert bundle.human_override.final_action == "BUY"
    assert bundle.human_override.final_shares == 200
    assert bundle.human_override.reason == reason
    assert len(bundle.tranches) == 2
    assert [step.shares for step in bundle.tranches] == [100, 100]
    assert bundle.alternatives[0].selected is True


def test_invalid_human_overrides_are_rejected_with_explicit_rules() -> None:
    non_lot = build_formal_gate3_bundle(
        _gate1(),
        _gate2(suggested_action="BUY", stance="BULLISH"),
        _portfolio(),
        as_of_date=AS_OF_DATE,
        override_action="BUY",
        override_shares=150,
        override_reason="非整手覆写",
    )
    assert non_lot.overall_governance_outcome == "REJECT"
    assert non_lot.selected_action == "BUY"
    assert non_lot.target_shares == 150
    assert any(
        check.rule_id == "EXECUTION_LOT_CASH_T1" and check.outcome == "FAIL"
        for check in non_lot.family_checks
    )
    non_lot_alt = non_lot.alternatives[0]
    assert non_lot_alt.selected is True
    assert non_lot_alt.rejection_reason is not None
    assert "EXECUTION_LOT_CASH_T1" in non_lot_alt.rejection_reason

    over_cap = build_formal_gate3_bundle(
        _gate1(),
        _gate2(suggested_action="BUY", stance="BULLISH"),
        _portfolio(),
        as_of_date=AS_OF_DATE,
        override_action="BUY",
        override_shares=400,
        override_reason="突破 15% 单标的上限",
    )
    assert over_cap.overall_governance_outcome == "REJECT"
    assert over_cap.selected_action == "BUY"
    assert over_cap.target_shares == 400
    single_check = next(
        check
        for check in over_cap.family_checks
        if check.rule_id == "PORTFOLIO_SINGLE_POSITION_CAP"
    )
    assert single_check.outcome == "FAIL"
    assert "19.70%" in single_check.actual_value
    assert over_cap.alternatives[0].rejection_reason is not None
    assert "PORTFOLIO_SINGLE_POSITION_CAP" in over_cap.alternatives[0].rejection_reason

    relaxed_config = IPSGovernanceConfig(
        max_single_position_pct=Decimal("100.00"),
        max_total_risk_asset_pct=Decimal("100.00"),
        min_cash_buffer_pct=Decimal("0.00"),
    )
    no_cash = build_formal_gate3_bundle(
        _gate1(),
        _gate2(suggested_action="BUY", stance="BULLISH"),
        _portfolio(cash="9850.00"),
        config=relaxed_config,
        as_of_date=AS_OF_DATE,
        override_action="BUY",
        override_shares=100,
        override_reason="现金不足覆写",
    )
    assert no_cash.overall_governance_outcome == "REJECT"
    assert no_cash.cash_after_estimate_cny == "-5.00"
    cash_checks = [check for check in no_cash.family_checks if check.outcome == "FAIL"]
    cash_rule_ids = {check.rule_id for check in cash_checks}
    assert "EXECUTION_LOT_CASH_T1" in cash_rule_ids
    assert "PORTFOLIO_CASH_BUFFER" in cash_rule_ids
    execution_fail = next(
        check for check in cash_checks if check.rule_id == "EXECUTION_LOT_CASH_T1"
    )
    assert "现金不足" in execution_fail.detail
    assert "缺口 5.00" in execution_fail.detail

    citation_blocked = build_formal_gate3_bundle(
        _gate1(),
        _gate2(
            suggested_action="BUY",
            stance="BULLISH",
            citation_check_passed=False,
            citation_warnings=("Metric revenue cited_value mismatch",),
        ),
        _portfolio(),
        as_of_date=AS_OF_DATE,
        override_action="BUY",
        override_shares=200,
        override_reason="引用未过仍覆写买入",
    )
    assert citation_blocked.overall_governance_outcome == "REJECT"
    assert any(
        check.rule_id == "APPROVAL_CITATION_CHECK" and check.outcome == "FAIL"
        for check in citation_blocked.family_checks
    )


def test_action_share_invariants_never_violated_on_invalid_override() -> None:
    buy_zero = build_formal_gate3_bundle(
        _gate1(),
        _gate2(suggested_action="BUY", stance="BULLISH"),
        _portfolio(),
        as_of_date=AS_OF_DATE,
        override_action="BUY",
        override_shares=0,
        override_reason="0 股买入覆写",
    )
    assert buy_zero.overall_governance_outcome == "REJECT"
    assert buy_zero.selected_action == "WATCH"
    assert buy_zero.target_shares == 0
    assert buy_zero.human_override is not None
    assert buy_zero.human_override.final_action == "BUY"
    assert buy_zero.human_override.final_shares == 0

    watch_shares = build_formal_gate3_bundle(
        _gate1(),
        _gate2(suggested_action="BUY", stance="BULLISH"),
        _portfolio(),
        as_of_date=AS_OF_DATE,
        override_action="WATCH",
        override_shares=100,
        override_reason="观察却带股数",
    )
    assert watch_shares.overall_governance_outcome == "REJECT"
    assert watch_shares.selected_action == "WATCH"
    assert watch_shares.target_shares == 0
    execution_fail = next(
        check for check in watch_shares.family_checks if check.rule_id == "EXECUTION_LOT_CASH_T1"
    )
    assert execution_fail.outcome == "FAIL"
    assert "必须为 0 股" in execution_fail.detail

    negative = build_formal_gate3_bundle(
        _gate1(),
        _gate2(suggested_action="BUY", stance="BULLISH"),
        _portfolio(),
        as_of_date=AS_OF_DATE,
        override_action="BUY",
        override_shares=-100,
        override_reason="负股数覆写",
    )
    assert negative.overall_governance_outcome == "REJECT"
    assert negative.selected_action == "WATCH"
    assert negative.target_shares == 0
    assert negative.human_override is not None
    assert negative.human_override.final_shares == -100


def test_models_are_frozen_and_forbid_extra_fields() -> None:
    with pytest.raises(ValidationError):
        IPSGovernanceConfig.model_validate({"unknown_field": True})
    with pytest.raises(ValidationError):
        PortfolioPositionContext.model_validate({"cash_cny": "100.00", "extra": 1})

    bundle = build_formal_gate3_bundle(
        _gate1(),
        _gate2(suggested_action="WATCH", stance="NEUTRAL"),
        _portfolio(),
        as_of_date=AS_OF_DATE,
    )
    with pytest.raises(ValidationError):
        bundle.__setattr__("target_shares", 100)
    with pytest.raises(ValidationError):
        bundle.price_zones.__setattr__("basis", "mutated")
