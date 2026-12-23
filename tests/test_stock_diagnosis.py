"""Unit tests for the V1 one-click stock diagnosis engine package."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from trading_system.stock_diagnosis import (
    AI_INTERPRETATION_SCHEMA,
    ENGINE_VERSION,
    SCHEMA_VERSION,
    DiagnosisHistoryStore,
    DiagnosisInputBundle,
    TradePlanInput,
    build_ai_interpretation_prompt,
    compare_diagnosis_dicts,
    compute_deterministic_sha256,
    interpret_diagnosis_with_ai,
    run_stock_diagnosis,
    verify_ai_citations,
)


# --------------------------------------------------------------------------- #
# Builders
# --------------------------------------------------------------------------- #
def _next_weekday_day(current: date) -> date:
    current += timedelta(days=1)
    while current.weekday() >= 5:
        current += timedelta(days=1)
    return current


def _platform_breakout_bars(start: str = "2026-01-05", box_days: int = 55) -> list[dict[str, Any]]:
    bars: list[dict[str, Any]] = []
    current = date.fromisoformat(start)
    while current.weekday() >= 5:
        current += timedelta(days=1)
    for index in range(box_days):
        close = 10.0 + (0.05 if index % 2 == 0 else -0.05)
        bars.append(
            {
                "trade_date": current.isoformat(),
                "open": 10.0,
                "high": 10.15,
                "low": 9.85,
                "close": close,
                "volume": 1000.0,
                "amount": 10_000_000.0,
            }
        )
        current = _next_weekday_day(current)
    bars.append(
        {
            "trade_date": current.isoformat(),
            "open": 10.2,
            "high": 10.9,
            "low": 10.15,
            "close": 10.8,
            "volume": 4000.0,
            "amount": 43_200_000.0,
        }
    )
    return bars


def _flat_etf_bars(
    start: str,
    *,
    count: int = 30,
    close: float = 4.0,
    volume: float = 20_000_000.0,
    amount: float = 80_000_000.0,
) -> list[dict[str, Any]]:
    bars: list[dict[str, Any]] = []
    current = date.fromisoformat(start)
    while current.weekday() >= 5:
        current += timedelta(days=1)
    for _ in range(count):
        bars.append(
            {
                "trade_date": current.isoformat(),
                "open": close,
                "high": round(close * 1.01, 4),
                "low": round(close * 0.99, 4),
                "close": close,
                "volume": volume,
                "amount": amount,
            }
        )
        current = _next_weekday_day(current)
    return bars


def _full_stock_bundle(
    *,
    bars: list[dict[str, Any]] | None = None,
    as_of_date: str | None = None,
    market_dashboard: dict[str, Any] | None = None,
    sentiment: dict[str, Any] | None = None,
    macro_cycle: dict[str, Any] | None = None,
    announcements: list[dict[str, Any]] | None = None,
    trade_plan: TradePlanInput | None = None,
    scope_check: dict[str, Any] | None = None,
    code: str = "600519",
    name: str = "测试白酒",
) -> DiagnosisInputBundle:
    daily_bars = bars if bars is not None else _platform_breakout_bars()
    effective_as_of = as_of_date if as_of_date is not None else str(daily_bars[-1]["trade_date"])
    if announcements is None:
        announcements = [
            {
                "id": "A1",
                "date": "2026-02-10",
                "title": "关于以集中竞价方式回购股份的公告",
                "source": "cninfo",
            },
            {
                "id": "A2",
                "date": "2026-03-01",
                "title": "2026年第一季度业绩预增公告",
                "source": "cninfo",
            },
        ]
    if market_dashboard is None:
        market_dashboard = {
            "tradable": True,
            "three_lights": {"volume": "GREEN", "leadership": "GREEN", "profit": "GREEN"},
            "style": "均衡",
        }
    if sentiment is None:
        sentiment = {
            "stage": "FERMENT",
            "limit_up_count": 60,
            "limit_down_count": 5,
            "broken_board_rate": 0.22,
        }
    if macro_cycle is None:
        macro_cycle = {
            "status": "OK",
            "slow_clock_zone": "NEUTRAL",
            "slow_clock_zone_cn": "中性",
            "dual_clock_regime": "DUAL_OK",
            "dual_clock_regime_cn": "双时钟正常",
            "cap_tightened": False,
            "effective_total_position_max_pct": 0.9,
            "policy_conclusion": "政策台账：常规跟踪，未收紧",
            "policy_signoff": {"signed_by": "owner", "date": "2026-03-01"},
        }
    return DiagnosisInputBundle(
        code=code,
        canonical=f"{code}.SH",
        name=name,
        as_of_date=effective_as_of,
        price_basis="TDX_UNADJUSTED",
        daily_bars=daily_bars,
        quote_snapshot={
            "industry": "食品饮料",
            "pe_ttm": 25.0,
            "pb": 6.0,
            "market_cap": 1_800_000_000_000.0,
            "turnover_rate": 0.8,
        },
        input_provenance={"tdx_day_file": "sh600519.day", "snapshot_date": effective_as_of},
        macro_cycle=macro_cycle,
        market_dashboard=market_dashboard,
        sentiment=sentiment,
        sector_radar={
            "industries": [
                {"name": "食品饮料", "rank": 3, "stage": "主升", "score": 88.0},
                {"name": "银行", "rank": 12, "stage": "分歧", "score": 61.0},
            ]
        },
        industry_supply={"industries": {"食品饮料": {"stage": "供需平衡", "note": "试点行业"}}},
        mainline_scan={"hits": [{"code": "600519", "mainline": "消费复苏", "role": "中军"}]},
        matched_blocks=[{"name": "白酒", "strength": "强"}, {"name": "消费复苏", "strength": "强"}],
        screening_v4_stock={
            "v3_quadrant": "Q2",
            "buy_checklist": {"tier": "A", "pass_count": 8, "fail_count": 0, "unknown_count": 0},
            "five_dim_resonance": {"verdict": "共振", "up_count": 4, "down_count": 1},
            "earnings_gaps": [{"event": "一季报预增", "impact": "POSITIVE"}],
            "crash_resilience": {"status": "OK"},
            "valuation": {"pe_ttm": 25.0, "pb": 6.0},
            "reverse_valuation": {"branch_b_status": "OK", "feasible_band": [1400.0, 1700.0]},
        },
        valuation_stock={"pe_ttm": 25.0, "pb": 6.0, "raw_close": 10.8},
        announcements=announcements,
        lhb_records=[
            {"date": "2026-03-10", "net_buy_amount": 5_000_000.0, "reason": "日涨幅偏离值达7%"}
        ],
        news_catalysts=[
            {
                "title": "消费复苏主线催化报道",
                "date": "2026-03-12",
                "tone": "POSITIVE",
                "source": "news",
            }
        ],
        scope_check=scope_check,
        trade_plan=trade_plan,
    )


def _report_dict(bundle: DiagnosisInputBundle) -> dict[str, Any]:
    return run_stock_diagnosis(bundle).to_dict()


def _layer(report: dict[str, Any], layer_id: str) -> dict[str, Any]:
    for layer in report["layers"]:
        if layer["layer_id"] == layer_id:
            return dict(layer)
    raise AssertionError(f"layer {layer_id} missing")


@dataclass(frozen=True)
class _FakeReply:
    ok: bool = True
    content: str | None = None
    failure: str | None = None
    actual_provider: str = "fake-provider"
    actual_model: str | None = "fake-model"
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None
    latency_ms: int | None = 5


class _FakeProvider:
    def __init__(self, reply: _FakeReply | None = None, error: Exception | None = None) -> None:
        self.reply = reply if reply is not None else _FakeReply()
        self.error = error
        self.calls: list[tuple[str, str, str | None, bool]] = []

    def generate_chat(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        model: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 2048,
        json_mode: bool = False,
    ) -> _FakeReply:
        self.calls.append((system_prompt, user_prompt, model, json_mode))
        if self.error is not None:
            raise self.error
        return self.reply


# --------------------------------------------------------------------------- #
# 1. Full stock diagnosis & honest degradation
# --------------------------------------------------------------------------- #
def test_full_stock_diagnosis_eight_layers_and_governance() -> None:
    bundle = _full_stock_bundle()
    report_obj = run_stock_diagnosis(bundle)
    report = report_obj.to_dict()

    assert report["schema"] == SCHEMA_VERSION
    assert report["engine_version"] == ENGINE_VERSION
    assert report["asset_type"] == "STOCK"
    assert [layer["layer_id"] for layer in report["layers"]] == [
        "L1",
        "L2",
        "L3",
        "L4",
        "L5",
        "L6",
        "L7",
    ]
    assert all(layer["theory_basis"] for layer in report["layers"])
    assert all(layer["source_modules"] for layer in report["layers"])

    governance = report["governance"]
    assert governance["status"] == "PROPOSED"
    assert governance["authority"] is False
    assert governance["investment_value"] == "UNKNOWN"
    assert governance["live_execution_blocked"] is True
    assert governance["broker_connected"] is False
    assert governance["real_money"] is False
    assert governance["ai_used"] is False

    l4 = _layer(report, "L4")
    assert l4["status"] == "PASS"
    assert l4["coverage"] == "DEEP_POOL_V4_ZONE"
    assert l4["metrics"]["v3_quadrant"] == "Q2"
    assert l4["metrics"]["buy_checklist"]["tier"] == "A"
    assert l4["metrics"]["reverse_valuation"]["branch_a_status"] == "NOT_TESTABLE"
    assert l4["metrics"]["reverse_valuation"]["branch_b_status"] == "OK"

    l6 = _layer(report, "L6")
    assert l6["status"] == "PASS"
    assert l6["metrics"]["patterns_ran"] is True
    assert l6["metrics"]["timing_available"] is True
    pattern_ids = {item["pattern_id"] for item in l6["metrics"]["recent_pattern_signals"]}
    assert "PLATFORM_BREAKOUT" in pattern_ids
    assert l6["metrics"]["price_basis"] == "TDX_UNADJUSTED"
    assert l6["metrics"]["support_20d"] is not None
    assert l6["metrics"]["resistance_60d"] is not None
    assert l6["metrics"]["ma20"] is not None
    assert l6["metrics"]["atr14"] is not None
    assert l6["metrics"]["one_word_lock"] is False

    summary = report["summary"]
    assert summary["overall_stance"] == "FAVORABLE_RESEARCH_SETUP"
    assert len(summary["layer_matrix"]) == 7
    assert summary["headline"]
    assert "强烈买入" not in summary["headline"]
    assert "推荐购买" not in summary["headline"]
    for key in (
        "strengths",
        "risks",
        "watch_conditions",
        "invalidation_draft",
        "missing_evidence",
    ):
        assert isinstance(summary[key], list)

    registry = report["evidence_registry"]
    for ref_id in (
        "L1.macro.position_cap",
        "L2.market.lights",
        "L6.price.close",
        "L6.tech.pattern_recent",
    ):
        assert ref_id in registry
    for layer in report["layers"]:
        for item in layer["evidences"]:
            assert item["ref_id"] in registry

    # deterministic hash reproducible across two runs of the same input
    second = run_stock_diagnosis(bundle).to_dict()
    assert second["deterministic_sha256"] == report["deterministic_sha256"]
    assert second["diag_run_id"] == report["diag_run_id"]
    assert compute_deterministic_sha256(report) == report["deterministic_sha256"]


def test_pool_outside_stock_degrades_honestly_to_partial_quote_only() -> None:
    bars = _platform_breakout_bars()
    as_of = str(bars[-1]["trade_date"])
    bundle = DiagnosisInputBundle(
        code="300999",
        name="池外任意股",
        as_of_date=as_of,
        daily_bars=bars,
        quote_snapshot={
            "industry": "专用设备",
            "pe_ttm": 40.0,
            "pb": 3.2,
            "market_cap": 8_000_000_000.0,
            "turnover_rate": 3.5,
        },
    )
    report = _report_dict(bundle)
    l4 = _layer(report, "L4")
    assert l4["coverage"] == "PARTIAL_QUOTE_ONLY"
    assert l4["status"] == "WARN"
    assert l4["metrics"]["valuation"]["pe_ttm"] == 40.0
    assert any("非 34 股深度财报池，待 V2 按需财报补齐" in item for item in l4["unknowns"])
    assert l4["metrics"]["reverse_valuation"]["branch_a_status"] == "NOT_TESTABLE"
    assert _layer(report, "L1")["status"] == "UNKNOWN"
    assert _layer(report, "L2")["status"] == "UNKNOWN"
    assert _layer(report, "L3")["status"] == "UNKNOWN"
    assert _layer(report, "L6")["status"] == "PASS"
    assert report["summary"]["overall_stance"] == "INSUFFICIENT_EVIDENCE"


# --------------------------------------------------------------------------- #
# 2. ETF routing
# --------------------------------------------------------------------------- #
def test_etf_auto_detection_and_branch_switching() -> None:
    bars = _flat_etf_bars("2026-01-05")
    as_of = str(bars[-1]["trade_date"])
    bundle = DiagnosisInputBundle(
        code="510300",
        name="沪深300ETF",
        as_of_date=as_of,
        daily_bars=bars,
        etf_info={"listing_date": "2012-05-28"},
        announcements=[{"id": "X1", "date": as_of, "title": "关于股东减持的公告"}],
        lhb_records=[{"date": as_of, "net_buy_amount": 1_000_000.0}],
        news_catalysts=[{"title": "宽基资金流入", "date": as_of, "tone": "POSITIVE"}],
    )
    report = _report_dict(bundle)
    assert report["asset_type"] == "ETF"

    l4 = _layer(report, "L4")
    assert l4["status"] == "PASS"
    assert l4["metrics"]["etf_category"] == "BROAD_INDEX"
    assert l4["metrics"]["settlement_rule"] == "T+1"
    assert l4["metrics"]["avg20_amount"] >= 50_000_000.0
    assert l4["metrics"]["listed_trading_days"] >= 20
    assert l4["metrics"]["financial_statements"] == "N/A (ETF)"
    assert l4["metrics"]["v3_quadrant"] == "N/A (ETF)"

    l5 = _layer(report, "L5")
    assert l5["status"] == "PASS"
    assert l5["metrics"]["announcements"] == "N/A (ETF)"
    assert l5["metrics"]["lhb_records"] == "N/A (ETF)"
    assert l5["metrics"]["announcement_red_hits"] == []

    l6 = _layer(report, "L6")
    assert l6["metrics"]["patterns_ran"] is True
    assert l6["metrics"]["timing_available"] is True
    assert l6["metrics"]["bars_count"] == len(bars)

    l3 = _layer(report, "L3")
    assert l3["metrics"]["etf_category"] == "BROAD_INDEX"
    assert l3["metrics"]["mainline_roles"] == "N/A (ETF)"


def test_etf_low_liquidity_triggers_block_and_conflict() -> None:
    bars = _flat_etf_bars("2026-01-05", amount=10_000_000.0)
    as_of = str(bars[-1]["trade_date"])
    bundle = DiagnosisInputBundle(
        code="159915",
        name="创业板ETF",
        as_of_date=as_of,
        daily_bars=bars,
    )
    report = _report_dict(bundle)
    assert report["asset_type"] == "ETF"
    l4 = _layer(report, "L4")
    assert l4["status"] == "BLOCK"
    conflict_ids = [item["conflict_id"] for item in report["conflicts"]]
    assert "CONFLICT_L4_ETF_LIQUIDITY" in conflict_ids
    assert _layer(report, "L7")["status"] == "BLOCK"
    assert report["summary"]["overall_stance"] == "CONFLICT_OR_RISK_DOMINANT"


# --------------------------------------------------------------------------- #
# 3. Strict PIT truncation & deterministic reproducibility
# --------------------------------------------------------------------------- #
def test_pit_truncation_ignores_future_bars_and_announcements() -> None:
    base_bars = _platform_breakout_bars()
    as_of = str(base_bars[-1]["trade_date"])
    future_date = (date.fromisoformat(as_of) + timedelta(days=10)).isoformat()
    future_bars_a = [
        {
            "trade_date": future_date,
            "open": 10.8,
            "high": 11.9,
            "low": 10.7,
            "close": 11.88,
            "volume": 9900.0,
            "amount": 100_000_000.0,
        },
        {
            "trade_date": (date.fromisoformat(as_of) + timedelta(days=11)).isoformat(),
            "open": 11.9,
            "high": 12.0,
            "low": 11.5,
            "close": 11.6,
            "volume": 8800.0,
            "amount": 90_000_000.0,
        },
    ]
    future_bars_b = [
        {**future_bars_a[0], "close": 5.0, "high": 5.2, "low": 4.8, "volume": 1.0},
        {**future_bars_a[1], "close": 4.0, "high": 4.2, "low": 3.8, "volume": 1.0},
    ]
    future_ann_a = [{"id": "FUTURE_A", "date": future_date, "title": "关于控股股东减持股份的公告"}]
    future_ann_b = [{"id": "FUTURE_B", "date": future_date, "title": "关于收到立案告知书的公告"}]

    bundle_a = _full_stock_bundle(
        bars=base_bars + future_bars_a,
        as_of_date=as_of,
        announcements=[
            {
                "id": "A1",
                "date": "2026-02-10",
                "title": "关于以集中竞价方式回购股份的公告",
            },
            *future_ann_a,
        ],
    )
    bundle_b = _full_stock_bundle(
        bars=base_bars + future_bars_b,
        as_of_date=as_of,
        announcements=[
            {
                "id": "A1",
                "date": "2026-02-10",
                "title": "关于以集中竞价方式回购股份的公告",
            },
            *future_ann_b,
        ],
    )
    report_a = _report_dict(bundle_a)
    report_b = _report_dict(bundle_b)

    l6 = _layer(report_a, "L6")
    assert l6["metrics"]["bars_count"] == len(base_bars)
    assert l6["metrics"]["last_bar_date"] == as_of
    assert l6["metrics"]["pit_excluded_bars"] == 2
    assert report_a["input_provenance"]["bars_excluded_future"] == 2

    l5 = _layer(report_a, "L5")
    assert l5["metrics"]["announcement_red_hits"] == []
    assert l5["metrics"]["announcement_stats"]["excluded_future"] == 1
    assert "L5.ann.FUTURE_A" not in report_a["evidence_registry"]
    assert "L5.ann.FUTURE_B" not in report_b["evidence_registry"]
    assert report_a["input_provenance"]["announcements_stats"]["excluded_future"] == 1

    # Identical input twice → identical hash; different future payloads → identical hash.
    assert _report_dict(bundle_a)["deterministic_sha256"] == report_a["deterministic_sha256"]
    assert report_a["deterministic_sha256"] == report_b["deterministic_sha256"]
    assert report_a["diag_run_id"] == report_b["diag_run_id"]
    assert report_a["summary"]["overall_stance"] == report_b["summary"]["overall_stance"]


# --------------------------------------------------------------------------- #
# 4. Cross-layer conflicts
# --------------------------------------------------------------------------- #
def test_cross_layer_conflict_detection_buy_vs_red_market_and_redflag() -> None:
    bundle = _full_stock_bundle(
        market_dashboard={
            "tradable": False,
            "three_lights": {"volume": "RED", "leadership": "GREEN", "profit": "GREEN"},
            "style": "防御",
        },
        sentiment={"stage": "EBB", "limit_up_count": 12, "limit_down_count": 40},
        announcements=[
            {
                "id": "R1",
                "date": "2026-03-02",
                "title": "关于持股5%以上股东减持股份计划的公告",
                "source": "cninfo",
            }
        ],
    )
    report = _report_dict(bundle)
    assert _layer(report, "L2")["status"] == "BLOCK"
    assert _layer(report, "L5")["status"] == "BLOCK"
    assert _layer(report, "L6")["status"] == "PASS"
    conflicts = {item["conflict_id"]: item for item in report["conflicts"]}
    assert "CONFLICT_L6_L2_MARKET_HEADWIND" in conflicts
    assert "CONFLICT_L6_L5_ANNOUNCEMENT_REDFLAG" in conflicts
    assert conflicts["CONFLICT_L6_L2_MARKET_HEADWIND"]["severity"] == "HIGH"
    assert conflicts["CONFLICT_L6_L5_ANNOUNCEMENT_REDFLAG"]["severity"] == "HIGH"
    assert set(conflicts["CONFLICT_L6_L2_MARKET_HEADWIND"]["layers"]) == {"L6", "L2"}
    assert set(conflicts["CONFLICT_L6_L5_ANNOUNCEMENT_REDFLAG"]["layers"]) == {"L6", "L5"}
    for item in conflicts.values():
        for ref in item["evidence_refs"]:
            assert ref in report["evidence_registry"]
    assert _layer(report, "L7")["status"] == "BLOCK"
    assert report["summary"]["overall_stance"] == "CONFLICT_OR_RISK_DOMINANT"


def test_scope_block_and_chase_vs_macro_defense_conflicts() -> None:
    macro_defensive = {
        "status": "OK",
        "slow_clock_zone": "OVERHEATED",
        "slow_clock_zone_cn": "过热",
        "dual_clock_regime": "DEFENSIVE",
        "dual_clock_regime_cn": "双时钟防守",
        "cap_tightened": True,
        "effective_total_position_max_pct": 0.6,
        "policy_conclusion": "政策台账：风险警戒，收紧仓位",
    }
    bars = _platform_breakout_bars()
    # Make the breakout bar gap far above MA20 to trigger chase-vs-defense conflict.
    bars[-1]["close"] = 13.0
    bars[-1]["high"] = 13.2
    bars[-1]["open"] = 12.0
    bundle = _full_stock_bundle(
        bars=bars,
        macro_cycle=macro_defensive,
        scope_check={"allowed": False, "reason": "T07 标的不在允许研究范围"},
    )
    report = _report_dict(bundle)
    assert _layer(report, "L1")["status"] == "WARN"
    conflict_ids = {item["conflict_id"] for item in report["conflicts"]}
    assert "CONFLICT_T07_SCOPE_BLOCKED" in conflict_ids
    assert "CONFLICT_L6_L1_MACRO_CAP" in conflict_ids
    assert "CONFLICT_L6_L1_CHASE_VS_DEFENSE" in conflict_ids
    l7 = _layer(report, "L7")
    assert l7["status"] == "BLOCK"
    assert l7["metrics"]["scope_blocked"] is True
    assert report["summary"]["overall_stance"] == "CONFLICT_OR_RISK_DOMINANT"


def test_trade_plan_discipline_gate_position_cap_and_stop_refs() -> None:
    plan = TradePlanInput(
        planned_buy_price=10.8,
        stop_loss_price=10.15,
        position_pct=0.5,
        proposed_total_position_pct=0.95,
        setup_type="PLATFORM_BREAKOUT",
        take_profit_method="TARGET_LADDER",
        reasons=[
            {"text": "平台放量突破配合主线中军定位", "evidence_type": "TECHNICAL"},
            {"text": "所属食品饮料行业排名前三且供需平衡", "evidence_type": "SECTOR"},
            {"text": "公告回购与业绩预增形成正向催化", "evidence_type": "CATALYST"},
        ],
        uses_leverage_or_debt=True,
        chart_confirmed=True,
    )
    macro_defensive = {
        "status": "OK",
        "slow_clock_zone": "OVERHEATED",
        "slow_clock_zone_cn": "过热",
        "dual_clock_regime": "DEFENSIVE",
        "dual_clock_regime_cn": "双时钟防守",
        "cap_tightened": True,
        "effective_total_position_max_pct": 0.6,
    }
    bundle = _full_stock_bundle(trade_plan=plan, macro_cycle=macro_defensive)
    report = _report_dict(bundle)
    l7 = _layer(report, "L7")
    metrics = l7["metrics"]
    assert l7["status"] == "BLOCK"
    assert metrics["plan_provided"] is True
    blocked = set(metrics["discipline_blocked_ids"])
    assert "NO_FULL_POSITION" in blocked
    assert "NO_LEVERAGE_BORROWED_MONEY" in blocked
    assert metrics["discipline_verdict"] == "PLAN_BLOCKED_BY_REDLINE"
    assert metrics["suggested_total_position_cap"] == 0.6
    assert metrics["suggested_first_entry_cap"] == 0.2
    stop_refs = metrics["stop_references"]
    assert stop_refs["near_20d_low"]["price"] is not None
    assert stop_refs["ma20"]["price"] is not None
    assert stop_refs["two_atr"]["price"] is not None
    assert metrics["discipline_stop_plan"]["status"] == "OK"
    assert metrics["discipline_stop_plan"]["stop_price_hfq"] == 10.15


# --------------------------------------------------------------------------- #
# 5. AI interpreter & citation verification
# --------------------------------------------------------------------------- #
def _valid_ai_payload(report: dict[str, Any]) -> dict[str, Any]:
    close_value = _layer(report, "L6")["metrics"]["last_close"]
    return {
        "plain_summary": "技术面出现平台突破，基本面与公告催化偏正向，仅作研究解读。",
        "cited_facts": [
            {
                "claim": "近20日出现平台突破形态",
                "evidence_ref": "L6.tech.pattern_recent",
                "cited_value": "PLATFORM_BREAKOUT",
            },
            {"claim": "最新收盘价", "evidence_ref": "L6.price.close", "cited_value": close_value},
        ],
        "announcement_digest": [
            {
                "announcement_id": "A1",
                "summary": "公司发布回购公告",
                "evidence_ref": "L5.ann.A1",
            }
        ],
        "bull_bear_divergence": [
            {
                "side": "BULL",
                "point": "主线角色为中军",
                "evidence_ref": "L3.stock.mainline",
                "cited_value": "中军",
            }
        ],
        "data_gaps": [],
        "caveats": ["仅研究参考，不构成投资建议"],
    }


def test_ai_interpreter_valid_citations_pass_and_tokens_unknown() -> None:
    bundle = _full_stock_bundle()
    report = _report_dict(bundle)
    system_prompt, user_prompt = build_ai_interpretation_prompt(report, bundle.announcements)
    assert "严格 JSON" in system_prompt
    assert "evidence_registry_whitelist" in user_prompt
    assert "L6.price.close" in user_prompt
    assert "L5.ann.A1" in user_prompt

    content = json.dumps(_valid_ai_payload(report), ensure_ascii=False)
    provider = _FakeProvider(reply=_FakeReply(ok=True, content=content))
    result = interpret_diagnosis_with_ai(
        report,
        raw_announcements=bundle.announcements,
        provider=provider,
        model="test-model",
    )
    assert result["available"] is True
    assert result["error"] is None
    assert result["raw_response"] == content
    assert result["parsed"] is not None
    verification = result["citation_verification"]
    assert verification["verified_count"] == 4
    assert verification["unverified_count"] == 0
    assert verification["citation_pass_rate"] == 1.0
    assert verification["all_verified"] is True
    assert result["token_usage"]["input_tokens"] == "UNKNOWN"
    assert result["token_usage"]["output_tokens"] == "UNKNOWN"
    assert result["token_usage"]["provenance"] == "UNKNOWN"
    assert result["cost_estimate"] == "UNKNOWN"
    assert isinstance(result["latency_ms"], int)
    assert result["model"] == "fake-model"
    assert result["governance"]["authority"] is False
    assert result["governance"]["cannot_override_rules"] is True
    assert result["governance"]["schema"] == AI_INTERPRETATION_SCHEMA
    assert len(result["prompt_sha256"]) == 64
    assert result["prompt_preview"].startswith("请基于以下冻结诊断报告")

    # prompt hash deterministic across repeated calls
    second = interpret_diagnosis_with_ai(
        report, raw_announcements=bundle.announcements, provider=provider, model="test-model"
    )
    assert second["prompt_sha256"] == result["prompt_sha256"]
    assert provider.calls[0][2] == "test-model"
    assert provider.calls[0][3] is True


def test_ai_interpreter_marks_forged_ref_and_tampered_number_unverified() -> None:
    report = _report_dict(_full_stock_bundle())
    close_value = float(_layer(report, "L6")["metrics"]["last_close"])
    forged = {
        "plain_summary": "伪造引用与篡改数字示例",
        "cited_facts": [
            {"claim": "不存在的证据", "evidence_ref": "L6.tech.not_exist", "cited_value": 1.0},
            {
                "claim": "篡改后的收盘价",
                "evidence_ref": "L6.price.close",
                "cited_value": close_value + 99.0,
            },
        ],
        "announcement_digest": [
            {
                "announcement_id": "FAKE_ID",
                "summary": "伪造公告",
                "evidence_ref": "L5.ann.A1",
            }
        ],
        "bull_bear_divergence": [
            {"side": "BEAR", "point": "缺少引用", "evidence_ref": "L2.market.not_exist"}
        ],
    }
    verification = verify_ai_citations(
        forged,
        report,
        raw_announcements=_full_stock_bundle().announcements,
    )
    assert verification["verified_count"] == 0
    assert verification["unverified_count"] == 4
    assert verification["all_verified"] is False
    assert verification["citation_pass_rate"] == 0.0
    reasons = {item["reason"] for item in verification["unverified_items"]}
    assert "UNKNOWN_REF_ID" in reasons
    assert any(reason.startswith("VALUE_MISMATCH") for reason in reasons)
    assert "UNKNOWN_ANNOUNCEMENT_ID" in reasons

    # Also verify a single value mismatch is isolated while the rest still passes.
    mixed = _valid_ai_payload(report)
    mixed["cited_facts"][1]["cited_value"] = close_value + 50.0
    mixed_check = verify_ai_citations(
        mixed, report, raw_announcements=_full_stock_bundle().announcements
    )
    assert mixed_check["unverified_count"] == 1
    assert mixed_check["verified_count"] == 3
    assert mixed_check["all_verified"] is False


def test_ai_interpreter_degrades_gracefully_on_provider_errors() -> None:
    report = _report_dict(_full_stock_bundle())

    raising = interpret_diagnosis_with_ai(
        report, provider=_FakeProvider(error=RuntimeError("boom"))
    )
    assert raising["available"] is False
    assert str(raising["error"]).startswith("PROVIDER_EXCEPTION")
    assert raising["parsed"] is None
    assert raising["citation_verification"] is None
    assert raising["cost_estimate"] == "UNKNOWN"
    assert raising["token_usage"]["input_tokens"] == "UNKNOWN"
    assert raising["governance"]["authority"] is False
    assert raising["governance"]["cannot_override_rules"] is True

    failed = interpret_diagnosis_with_ai(
        report,
        provider=_FakeProvider(reply=_FakeReply(ok=False, failure="PROVIDER_TIMEOUT")),
    )
    assert failed["available"] is False
    assert failed["error"] == "PROVIDER_TIMEOUT"

    bad_json = interpret_diagnosis_with_ai(
        report,
        provider=_FakeProvider(reply=_FakeReply(ok=True, content="not-json-at-all")),
    )
    assert bad_json["available"] is False
    assert str(bad_json["error"]).startswith("AI_JSON_PARSE_FAILED")
    assert bad_json["raw_response"] == "not-json-at-all"


def test_ai_interpreter_reports_measured_token_counts_when_provider_returns_them() -> None:
    bundle = _full_stock_bundle()
    report = _report_dict(bundle)
    content = json.dumps(_valid_ai_payload(report), ensure_ascii=False)
    provider = _FakeProvider(
        reply=_FakeReply(
            ok=True, content=content, input_tokens=123, output_tokens=45, cached_tokens=0
        )
    )
    result = interpret_diagnosis_with_ai(
        report, raw_announcements=bundle.announcements, provider=provider
    )
    assert result["available"] is True
    assert result["token_usage"]["input_tokens"] == 123
    assert result["token_usage"]["output_tokens"] == 45
    assert result["token_usage"]["cached_tokens"] == 0
    assert result["cost_estimate"] == "UNKNOWN"


# --------------------------------------------------------------------------- #
# 6. Append-only history store
# --------------------------------------------------------------------------- #
def test_store_save_get_integrity_sidecar_and_immutability(tmp_path: Path) -> None:
    store = DiagnosisHistoryStore(tmp_path)
    bundle = _full_stock_bundle()
    report = _report_dict(bundle)
    run_id = str(report["diag_run_id"])

    saved = store.save_run(report)
    assert saved["diag_run_id"] == run_id
    assert saved["overall_stance"] == "FAVORABLE_RESEARCH_SETUP"

    # idempotent save of identical report
    again = store.save_run(report)
    assert again == saved

    fetched = store.get_run(run_id)
    assert fetched is not None
    assert fetched["integrity_ok"] is True
    assert fetched["summary"]["headline"] == report["summary"]["headline"]
    assert fetched["ai_interpretations"] == []

    run_file = tmp_path / "runs" / f"{run_id}.json"
    assert run_file.exists()
    frozen_text_before = run_file.read_text(encoding="utf-8")

    # sidecar append does not touch frozen report
    ai_payload = {"available": True, "plain_summary": "AI 解读示例", "parsed": {}}
    annotations = store.append_ai_interpretation(run_id, ai_payload)
    assert len(annotations["ai_interpretations"]) == 1
    assert annotations["diag_run_id"] == run_id
    store.update_user_note(
        run_id,
        action_tag="WATCH",
        note="观察平台突破后回踩确认",
        linked_review_entry_id="review-0001",
    )
    assert run_file.read_text(encoding="utf-8") == frozen_text_before
    sidecar = tmp_path / "annotations" / f"{run_id}.json"
    assert sidecar.exists()

    merged = store.get_run(run_id)
    assert merged is not None
    assert merged["integrity_ok"] is True
    assert len(merged["ai_interpretations"]) == 1
    assert merged["ai_interpretations"][0]["plain_summary"] == "AI 解读示例"
    assert merged["annotations"]["user_action_tag"] == "WATCH"
    assert merged["annotations"]["user_note"] == "观察平台突破后回踩确认"
    assert merged["annotations"]["linked_review_entry_id"] == "review-0001"
    assert merged["annotations"]["user_note_updated_at"] is not None

    # tampering frozen JSON on disk is detected by integrity self-check
    tampered = json.loads(frozen_text_before)
    tampered["summary"]["headline"] = "被篡改的标题"
    run_file.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    tampered_read = store.get_run(run_id)
    assert tampered_read is not None
    assert tampered_read["integrity_ok"] is False
    assert (
        tampered_read["integrity_detail"]["expected_sha256"]
        != (tampered_read["integrity_detail"]["recomputed_sha256"])
    )
    run_file.write_text(frozen_text_before, encoding="utf-8")
    restored = store.get_run(run_id)
    assert restored is not None
    assert restored["integrity_ok"] is True

    # immutability: same run id with modified-but-rehashed content is rejected
    modified = json.loads(frozen_text_before)
    modified["summary"]["headline"] = "修改后重新计算哈希"
    modified.pop("deterministic_sha256", None)
    new_sha = compute_deterministic_sha256(modified)
    modified["deterministic_sha256"] = new_sha
    with pytest.raises(FileExistsError):
        store.save_run(modified)

    # payload with stale hash is rejected before writing
    bad_hash = json.loads(frozen_text_before)
    bad_hash["diag_run_id"] = "diag_other_run_id"
    bad_hash["summary"]["headline"] = "哈希不一致"
    with pytest.raises(ValueError):
        store.save_run(bad_hash)

    assert store.get_run("diag_missing") is None
    with pytest.raises(FileNotFoundError):
        store.append_ai_interpretation("diag_missing", ai_payload)
    with pytest.raises(FileNotFoundError):
        store.update_user_note("diag_missing", note="x")
    with pytest.raises(KeyError):
        store.compare_runs(run_id, "diag_missing")


def test_store_list_runs_filters_and_compare_runs(tmp_path: Path) -> None:
    store = DiagnosisHistoryStore(tmp_path)
    first_bundle = _full_stock_bundle()
    first_report = _report_dict(first_bundle)
    store.save_run(first_report)

    # Second run: next trading day with higher close + yellow market + tightened macro
    bars = _platform_breakout_bars()
    last_date = date.fromisoformat(str(bars[-1]["trade_date"]))
    next_day = _next_weekday_day(last_date)
    bars.append(
        {
            "trade_date": next_day.isoformat(),
            "open": 10.8,
            "high": 11.4,
            "low": 10.7,
            "close": 11.2,
            "volume": 1500.0,
            "amount": 16_800_000.0,
        }
    )
    second_bundle = _full_stock_bundle(
        bars=bars,
        as_of_date=next_day.isoformat(),
        market_dashboard={
            "tradable": True,
            "three_lights": {"volume": "YELLOW", "leadership": "GREEN", "profit": "GREEN"},
            "style": "均衡",
        },
        macro_cycle={
            "status": "OK",
            "slow_clock_zone": "OVERHEATED",
            "slow_clock_zone_cn": "过热",
            "cap_tightened": True,
            "effective_total_position_max_pct": 0.6,
            "policy_conclusion": "政策台账：风险警戒",
        },
    )
    second_report = _report_dict(second_bundle)
    assert second_report["diag_run_id"] != first_report["diag_run_id"]
    store.save_run(second_report)

    listed = store.list_runs()
    assert len(listed) == 2
    assert {row["diag_run_id"] for row in listed} == {
        first_report["diag_run_id"],
        second_report["diag_run_id"],
    }
    by_stock = store.list_runs(code="600519", asset_type="STOCK", engine_version=ENGINE_VERSION)
    assert len(by_stock) == 2
    assert store.list_runs(code="000001") == []
    assert store.list_runs(asset_type="ETF") == []
    assert len(store.list_runs(limit=1)) == 1
    assert store.list_runs(limit=0) == []

    comparison = store.compare_runs(first_report["diag_run_id"], second_report["diag_run_id"])
    assert comparison["changed"] is True
    assert comparison["code_match"] is True
    assert comparison["price_change"]["from"] == 10.8
    assert comparison["price_change"]["to"] == 11.2
    assert comparison["price_change"]["pct"] is not None
    assert comparison["price_change"]["pct"] > 0
    assert comparison["overall_stance"]["a"] == "FAVORABLE_RESEARCH_SETUP"
    assert comparison["overall_stance"]["b"] == "CAUTIOUS_WATCH"
    status_by_layer = {row["layer_id"]: row for row in comparison["layer_status_changes"]}
    assert status_by_layer["L2"]["status_a"] == "PASS"
    assert status_by_layer["L2"]["status_b"] == "WARN"
    assert status_by_layer["L2"]["changed"] is True
    assert status_by_layer["L1"]["status_a"] == "PASS"
    assert status_by_layer["L1"]["status_b"] == "WARN"
    assert "L1.effective_total_position_max_pct" in comparison["metric_deltas"]
    assert comparison["metric_deltas"]["L1.effective_total_position_max_pct"]["delta"] == -0.3
    assert any("L1:" in risk or "L2:" in risk for risk in comparison["new_risks"])
    for key in ("new_conflicts", "resolved_conflicts", "resolved_risks", "added_metrics"):
        assert isinstance(comparison[key], list)

    same = compare_diagnosis_dicts(first_report, first_report)
    assert same["changed"] is False
    assert same["price_change"]["pct"] == 0.0
    assert all(not row["changed"] for row in same["layer_status_changes"])
    assert same["new_conflicts"] == []
    assert same["resolved_conflicts"] == []


def test_discipline_precheck_blocked_ids_and_readable_run_id() -> None:
    bundle = _full_stock_bundle()
    bundle.discipline_precheck_stock = {
        "verdict": "BLOCK_REDLINE",
        "blocked_ids": ["NO_MID_DOWNTREND_CATCH", "STOP_REQUIRED"],
    }
    report = _report_dict(bundle)
    assert report["diag_run_id"].startswith(
        f"diag_{bundle.as_of_date.replace('-', '')}_{bundle.code}_"
    )
    l7 = _layer(report, "L7")
    assert l7["status"] == "BLOCK"
    assert l7["metrics"]["discipline_blocked_ids"] == ["NO_MID_DOWNTREND_CATCH", "STOP_REQUIRED"]
    assert report["summary"]["overall_stance"] == "CONFLICT_OR_RISK_DOMINANT"
