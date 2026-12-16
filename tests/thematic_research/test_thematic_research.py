"""Offline acceptance tests for the thematic research diagnosis engine."""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError
from datetime import date
from pathlib import Path
from typing import Any, cast

import pytest

from trading_system.thematic_research import (
    DIAGNOSIS_REPORT_SCHEMA,
    RUBRIC_SCHEMA,
    RubricPack,
    audit_diagnosis_card,
    evaluate_stock_card,
    evaluate_theme_board,
    export_card_markdown,
    list_rubrics,
    load_rubric,
    scan_announcements,
    validate_rubric_dict,
)


def humanoid_rubric() -> RubricPack:
    return load_rubric("humanoid_robotics")


def biotech_rubric_dict() -> dict[str, Any]:
    return {
        "schema": RUBRIC_SCHEMA,
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "calibration_status": "V1_CANDIDATE_UNCALIBRATED",
        "rubric_id": "biotech_pipeline",
        "ui_theme_id": "biotech",
        "name": "创新药管线研究模板",
        "version": "0.1",
        "industry_archetype": "clinical_pipeline",
        "applicable_stage": "临床验证与商业化过渡期",
        "valuation_anchor": {
            "mode": "custom",
            "description": "按风险调整后的管线净现值人工核验，不套用主业 PE。",
        },
        "dimensions": [
            {
                "id": "clinical_validation",
                "name": "临床验证",
                "weight": 35.0,
                "description": "关键临床终点与注册进度。",
                "high_standard": "关键试验达到主要终点并获批。",
                "medium_standard": "关键试验推进中，数据尚待读出。",
                "low_standard": "仅有临床前或早期概念数据。",
            },
            {
                "id": "pipeline_depth",
                "name": "管线厚度",
                "weight": 30.0,
                "description": "多资产梯队与适应症分散度。",
                "high_standard": "多个差异化资产进入中后期临床。",
                "medium_standard": "一个中后期资产加早期梯队。",
                "low_standard": "单一早期资产依赖。",
            },
            {
                "id": "commercialization",
                "name": "商业化能力",
                "weight": 20.0,
                "description": "准入、渠道、医保和销售放量。",
                "high_standard": "已上市产品形成规模收入。",
                "medium_standard": "商业化团队和准入路径已建立。",
                "low_standard": "尚无商业化路径证据。",
            },
            {
                "id": "cash_runway",
                "name": "现金跑道",
                "weight": 15.0,
                "description": "现金储备与研发支出覆盖期。",
                "high_standard": "现金跑道覆盖三年以上。",
                "medium_standard": "现金跑道覆盖一到三年。",
                "low_standard": "现金跑道不足一年。",
            },
        ],
        "rating_bands": {"s_min": 85.0, "a_min": 65.0},
        "red_flags": [
            {
                "id": "pivotal_failure",
                "name": "关键临床失败",
                "severity": "VETO_CAP_C",
                "description": "关键注册试验未达到主要终点。",
            },
            {
                "id": "safety_hold",
                "name": "安全性暂停",
                "severity": "VETO_CAP_A",
                "description": "监管或 DSMB 要求暂停临床。",
            },
            {
                "id": "cash_warning",
                "name": "现金跑道预警",
                "severity": "WARN",
                "description": "现金跑道明显不足。",
            },
        ],
        "announcement_rules": [
            {
                "id": "clinical_success",
                "category": "clinical_readout",
                "tone": "green",
                "description": "关键临床达到终点或产品获批",
                "keywords": ["达到主要终点", "获批上市"],
                "exclude_keywords": ["未达到主要终点"],
            },
            {
                "id": "clinical_hold",
                "category": "clinical_hold",
                "tone": "red",
                "description": "临床暂停或失败",
                "keywords": ["暂停临床", "临床失败"],
                "exclude_keywords": ["恢复临床"],
            },
            {
                "id": "financing",
                "category": "financing",
                "tone": "blue",
                "description": "股权融资",
                "keywords": ["定增", "配股"],
                "exclude_keywords": [],
            },
        ],
        "camps": [
            {
                "id": "platform_biotech",
                "name": "平台型",
                "description": "多技术平台与多资产组合。",
            },
            {
                "id": "single_asset",
                "name": "单品型",
                "description": "依赖单一核心资产。",
            },
        ],
        "hard_metric_fields": [
            {"key": "pipeline_phase", "label": "管线阶段", "description": "临床阶段"},
            {
                "key": "cash_runway_months",
                "label": "现金跑道",
                "description": "现金可覆盖月数",
                "unit": "月",
            },
        ],
        "sop_phases": [
            {
                "id": "data_readout",
                "name": "数据读出期",
                "timing": "关键数据披露前后",
                "objective": "核对试验设计与终点统计。",
                "actions": ["核对临床注册号、方案和原始公告。"],
            }
        ],
        "seed_cards": [],
    }


def biotech_rubric() -> RubricPack:
    return validate_rubric_dict(biotech_rubric_dict())


def full_scores(rubric: RubricPack, ratio: float) -> dict[str, dict[str, Any]]:
    return {
        dimension.id: {
            "score": dimension.weight * ratio,
            "status": "SCORED",
            "note": "",
            "evidence_refs": [],
        }
        for dimension in rubric.dimensions
    }


def make_card(
    rubric: RubricPack,
    *,
    dimension_scores: dict[str, dict[str, Any]] | None = None,
    **overrides: Any,
) -> dict[str, Any]:
    camp_id = rubric.camps[0].id if rubric.camps else ""
    card: dict[str, Any] = {
        "code": "600000.SH",
        "name": "测试公司",
        "rubric_id": rubric.rubric_id,
        "updated_at": "2026-12-16",
        "camp_id": camp_id,
        "segment": "测试环节",
        "hard_metrics": {},
        "dimension_scores": (
            dimension_scores
            if dimension_scores is not None
            else full_scores(rubric, 1.0)
        ),
        "red_flags_triggered": [],
        "catalysts": ["测试催化"],
        "risks": ["测试风险"],
        "action_stance": "观察并核验",
        "market_cap_yi": None,
        "core_business_net_profit_yi": None,
        "is_seed_example": False,
        "verification_status": "TEST_FIXTURE",
        "source_note": "offline test fixture",
    }
    card.update(overrides)
    return card


def evidence_ref(
    dimension_id: str,
    *,
    when: str = "2025-12-31",
    family: str = "cninfo_announcement",
    ref_id: str | None = None,
) -> dict[str, Any]:
    return {
        "ref_id": ref_id or f"{dimension_id}-ref",
        "source_id": "CNINFO",
        "source_family": family,
        "disclosed_at": when,
        "fact_kind": "ANNOUNCEMENT",
        "quoted_location": "正文第 1 页",
        "content": "offline test evidence",
    }


def audited_card(
    rubric: RubricPack,
    *,
    family: str = "cninfo_announcement",
    when: str = "2025-12-31",
    **overrides: Any,
) -> dict[str, Any]:
    scores = full_scores(rubric, 1.0)
    for dimension in rubric.dimensions:
        scores[dimension.id]["evidence_refs"] = [
            evidence_ref(dimension.id, when=when, family=family)
        ]
    return make_card(rubric, dimension_scores=scores, **overrides)


# ---------------------------------------------------------------------------
# Rubric loading and validation
# ---------------------------------------------------------------------------


def test_builtin_rubric_loads_with_expected_governance() -> None:
    rubric = humanoid_rubric()
    assert rubric.schema == RUBRIC_SCHEMA
    assert rubric.status == "PROPOSED"
    assert rubric.authority is False
    assert rubric.investment_value == "UNKNOWN"
    assert rubric.calibration_status == "V1_CANDIDATE_UNCALIBRATED"
    assert rubric.rubric_id == "humanoid_robotics"
    assert rubric.ui_theme_id == "robotics"
    assert rubric.industry_archetype == "0_to_1_hardware"


def test_humanoid_template_is_faithful_to_attachment() -> None:
    rubric = humanoid_rubric()
    assert len(rubric.pricing_anchors) == 3
    assert len(rubric.anti_cocoon_metrics) == 3
    assert len(rubric.global_benchmarks) == 6
    assert {item.name for item in rubric.global_benchmarks} >= {
        "特斯拉 Optimus",
        "Figure AI",
        "波士顿动力 Atlas",
        "宇树科技 Unitree",
        "优必选 UBTECH",
        "智元机器人 Agibot",
    }
    assert all(
        item.as_of_note == "截至 2026 年末研究简报整理，随产业进展人工更新"
        for item in rubric.global_benchmarks
    )
    assert [camp.id for camp in rubric.camps] == [
        "tesla_core",
        "tesla_expected",
        "domestic_shipping",
        "sub_theme_speculative",
        "high_risk_chips",
    ]
    assert [item.key for item in rubric.hard_metric_fields] == [
        "capex_evidence",
        "shareholder_actions",
        "core_business_profit_basis",
    ]
    assert rubric.valuation_anchor.mode == "core_business_pe"
    assert rubric.valuation_anchor.safe_pe_max == 30.0
    assert rubric.valuation_anchor.moderate_pe_max == 45.0
    assert [item.weight for item in rubric.dimensions] == [30.0, 25.0, 20.0, 15.0, 10.0]
    assert len(rubric.red_flags) == 4
    assert all(flag.severity == "VETO_CAP_C" for flag in rubric.red_flags)
    assert [
        (rule.category, rule.tone) for rule in rubric.announcement_rules
    ] == [
        ("capex_overseas", "green"),
        ("shareholder_positive", "green"),
        ("shareholder_cashout", "red"),
        ("wordplay_or_ma", "red"),
        ("earnings_validation", "blue"),
    ]
    assert len(rubric.sop_phases) == 3
    assert len(rubric.seed_cards) == 6


def test_list_rubrics_returns_required_summary_fields() -> None:
    summaries = list_rubrics()
    humanoid = next(item for item in summaries if item["rubric_id"] == "humanoid_robotics")
    assert humanoid == {
        "rubric_id": "humanoid_robotics",
        "ui_theme_id": "robotics",
        "name": "人形机器人主题投研诊断模板",
        "version": "1.0",
        "industry_archetype": "0_to_1_hardware",
        "applicable_stage": "行业 0→1 量产前夜（主题预期向业绩兑现过渡期）",
        "dimension_count": 5,
        "red_flag_count": 4,
        "seed_card_count": 6,
        "status": "PROPOSED",
        "calibration_status": "V1_CANDIDATE_UNCALIBRATED",
    }


@pytest.mark.parametrize(
    "bad_id",
    ["../humanoid_robotics", "humanoid/robotics", "Humanoid", "", "humanoid.py"],
)
def test_load_rubric_rejects_unsafe_ids(bad_id: str) -> None:
    with pytest.raises(ValueError):
        load_rubric(bad_id)


def test_load_rubric_unknown_id_raises_file_not_found() -> None:
    with pytest.raises(FileNotFoundError):
        load_rubric("no_such_rubric")


def test_load_rubric_and_list_from_extra_directory(tmp_path: Path) -> None:
    target = tmp_path / "biotech-pipeline.json"
    target.write_text(
        json.dumps(biotech_rubric_dict(), ensure_ascii=False),
        encoding="utf-8",
    )
    rubric = load_rubric("biotech_pipeline", extra_dirs=[tmp_path])
    assert rubric.rubric_id == "biotech_pipeline"
    assert rubric.valuation_anchor.mode == "custom"
    summaries = list_rubrics(extra_dirs=[tmp_path])
    assert any(item["rubric_id"] == "biotech_pipeline" for item in summaries)


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("schema", "thematic.rubric@2"),
        ("status", "APPROVED"),
        ("authority", True),
        ("investment_value", "HIGH"),
        ("calibration_status", "CALIBRATED"),
    ],
)
def test_validate_rubric_rejects_wrong_governance(
    field: str,
    bad_value: object,
) -> None:
    raw = biotech_rubric_dict()
    raw[field] = bad_value
    with pytest.raises(ValueError):
        validate_rubric_dict(raw)


def test_validate_rubric_rejects_weight_sum_not_100() -> None:
    raw = biotech_rubric_dict()
    dimensions = cast(list[dict[str, Any]], raw["dimensions"])
    dimensions[0]["weight"] = 31.0
    with pytest.raises(ValueError, match="sum to 100"):
        validate_rubric_dict(raw)


def test_validate_rubric_rejects_nonpositive_weight() -> None:
    raw = biotech_rubric_dict()
    dimensions = cast(list[dict[str, Any]], raw["dimensions"])
    dimensions[0]["weight"] = 0.0
    with pytest.raises(ValueError, match="positive"):
        validate_rubric_dict(raw)


def test_validate_rubric_rejects_duplicate_dimension_ids() -> None:
    raw = biotech_rubric_dict()
    dimensions = cast(list[dict[str, Any]], raw["dimensions"])
    dimensions[1]["id"] = dimensions[0]["id"]
    with pytest.raises(ValueError, match="Duplicate dimension id"):
        validate_rubric_dict(raw)


def test_validate_rubric_rejects_fewer_than_two_dimensions() -> None:
    raw = biotech_rubric_dict()
    dimensions = cast(list[dict[str, Any]], raw["dimensions"])
    dimensions[0]["weight"] = 100.0
    raw["dimensions"] = [dimensions[0]]
    with pytest.raises(ValueError, match="at least 2"):
        validate_rubric_dict(raw)


def test_validate_rubric_rejects_invalid_red_flag_severity() -> None:
    raw = biotech_rubric_dict()
    flags = cast(list[dict[str, Any]], raw["red_flags"])
    flags[0]["severity"] = "BLOCK"
    with pytest.raises(ValueError, match="severity"):
        validate_rubric_dict(raw)


def test_validate_rubric_rejects_invalid_valuation_mode() -> None:
    raw = biotech_rubric_dict()
    anchor = cast(dict[str, Any], raw["valuation_anchor"])
    anchor["mode"] = "dcf"
    with pytest.raises(ValueError, match="valuation_anchor.mode"):
        validate_rubric_dict(raw)


def test_validate_rubric_rejects_seed_card_flag_removed() -> None:
    raw = biotech_rubric_dict()
    raw["seed_cards"] = [
        {
            "code": "000001",
            "is_seed_example": False,
            "verification_status": "SEED_EXAMPLE_NEEDS_VERIFY",
        }
    ]
    with pytest.raises(ValueError, match="is_seed_example"):
        validate_rubric_dict(raw)


def test_validate_rubric_rejects_seed_card_wrong_verification() -> None:
    raw = biotech_rubric_dict()
    raw["seed_cards"] = [
        {
            "code": "000001",
            "is_seed_example": True,
            "verification_status": "VERIFIED",
        }
    ]
    with pytest.raises(ValueError, match="verification_status"):
        validate_rubric_dict(raw)


def test_rubric_models_are_frozen_and_to_dict_round_trip() -> None:
    rubric = humanoid_rubric()
    with pytest.raises(FrozenInstanceError):
        rubric.status = "APPROVED"  # type: ignore[misc]
    rebuilt = validate_rubric_dict(rubric.to_dict())
    assert rebuilt.to_dict() == rubric.to_dict()


# ---------------------------------------------------------------------------
# Scoring, UNKNOWN handling, coverage and red flags
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_code", "expected"),
    [("002050", "002050"), ("002050.SZ", "002050"), ("SZ002050", "002050")],
)
def test_code_normalization(raw_code: str, expected: str) -> None:
    card = make_card(humanoid_rubric(), code=raw_code)
    report = evaluate_stock_card(humanoid_rubric(), card)
    assert report["code"] == expected


def test_invalid_code_is_rejected() -> None:
    card = make_card(humanoid_rubric(), code="2050")
    with pytest.raises(ValueError, match="6-digit"):
        evaluate_stock_card(humanoid_rubric(), card)


def test_card_rubric_mismatch_is_rejected() -> None:
    card = make_card(humanoid_rubric(), rubric_id="biotech_pipeline")
    with pytest.raises(ValueError, match="does not match"):
        evaluate_stock_card(humanoid_rubric(), card)


def test_dimension_score_out_of_range_raises() -> None:
    rubric = humanoid_rubric()
    scores = full_scores(rubric, 1.0)
    scores["capex_capacity"]["score"] = 30.1
    with pytest.raises(ValueError, match="between"):
        evaluate_stock_card(rubric, make_card(rubric, dimension_scores=scores))


def test_non_finite_dimension_score_raises() -> None:
    rubric = humanoid_rubric()
    scores = full_scores(rubric, 1.0)
    scores["capex_capacity"]["score"] = float("nan")
    with pytest.raises(ValueError, match="finite"):
        evaluate_stock_card(rubric, make_card(rubric, dimension_scores=scores))


def test_unknown_dimensions_are_not_converted_to_zero() -> None:
    rubric = humanoid_rubric()
    scores: dict[str, dict[str, Any]] = {
        "capex_capacity": {
            "score": 24.0,
            "status": "SCORED",
            "note": "已核查",
            "evidence_refs": [],
        },
        "supply_chain_moat": {
            "score": None,
            "status": "UNKNOWN",
            "note": "无来源",
            "evidence_refs": [],
        },
        "commercialization": {
            "score": 16.0,
            "status": "SCORED",
            "note": "已核查",
            "evidence_refs": [],
        },
        "chips_shareholder": {
            "score": 15.0,
            "status": "SCORED",
            "note": "已核查",
            "evidence_refs": [],
        },
        "core_safety_cushion": {
            "score": 10.0,
            "status": "SCORED",
            "note": "已核查",
            "evidence_refs": [],
        },
    }
    report = evaluate_stock_card(rubric, make_card(rubric, dimension_scores=scores))
    assert report["raw_scored_points"] == 65.0
    assert report["scored_weight"] == 75.0
    assert report["coverage_ratio"] == 0.75
    assert report["normalized_score"] == 86.7
    assert report["conservative_score"] == 65.0
    assert report["unknown_dimensions"] == ["supply_chain_moat"]
    breakdown = cast(list[dict[str, Any]], report["dimension_breakdown"])
    unknown = next(item for item in breakdown if item["dimension_id"] == "supply_chain_moat")
    assert unknown["status"] == "UNKNOWN"
    assert unknown["score"] is None
    assert unknown["pct_of_weight"] is None
    assert unknown["contribution_points"] is None
    assert report["rating_confidence"] == "MEDIUM_PARTIAL_COVERAGE"


def test_all_unknown_returns_unscored() -> None:
    rubric = humanoid_rubric()
    scores: dict[str, dict[str, Any]] = {
        dimension.id: {
            "score": None,
            "status": "UNKNOWN",
            "note": "未核查",
            "evidence_refs": [],
        }
        for dimension in rubric.dimensions
    }
    report = evaluate_stock_card(rubric, make_card(rubric, dimension_scores=scores))
    assert report["raw_scored_points"] == 0.0
    assert report["scored_weight"] == 0.0
    assert report["coverage_ratio"] == 0.0
    assert report["normalized_score"] is None
    assert report["base_rating"] == "UNSCORED"
    assert report["final_rating"] == "UNSCORED"
    assert report["rating_confidence"] == "UNSCORED"
    assert report["sop_bucket"] == "UNSCORED"


def test_high_coverage_has_full_confidence() -> None:
    report = evaluate_stock_card(humanoid_rubric(), make_card(humanoid_rubric()))
    assert report["coverage_ratio"] == 1.0
    assert report["rating_confidence"] == "FULL_COVERAGE"


def test_low_coverage_has_low_confidence() -> None:
    rubric = humanoid_rubric()
    scores = full_scores(rubric, 1.0)
    for dimension_id in list(scores)[1:]:
        scores[dimension_id] = {
            "score": None,
            "status": "UNKNOWN",
            "note": "",
            "evidence_refs": [],
        }
    report = evaluate_stock_card(rubric, make_card(rubric, dimension_scores=scores))
    assert report["scored_weight"] == 30.0
    assert report["rating_confidence"] == "LOW_PARTIAL_COVERAGE"


def test_explicit_unknown_status_ignores_provided_score() -> None:
    rubric = humanoid_rubric()
    scores = full_scores(rubric, 1.0)
    scores["capex_capacity"]["status"] = "UNKNOWN"
    report = evaluate_stock_card(rubric, make_card(rubric, dimension_scores=scores))
    breakdown = cast(list[dict[str, Any]], report["dimension_breakdown"])
    capex = next(item for item in breakdown if item["dimension_id"] == "capex_capacity")
    assert capex["score"] is None
    assert "capex_capacity" in report["unknown_dimensions"]


@pytest.mark.parametrize(
    ("ratio", "expected_rating"),
    [(0.8, "S"), (0.6, "A"), (0.5, "C")],
)
def test_rating_bands(ratio: float, expected_rating: str) -> None:
    rubric = humanoid_rubric()
    report = evaluate_stock_card(
        rubric,
        make_card(rubric, dimension_scores=full_scores(rubric, ratio)),
    )
    assert report["base_rating"] == expected_rating
    assert report["final_rating"] == expected_rating


def test_veto_cap_c_forces_s_rating_to_c() -> None:
    rubric = humanoid_rubric()
    card = make_card(rubric, red_flags_triggered=["high_premium_cross_ma"])
    report = evaluate_stock_card(rubric, card)
    assert report["base_rating"] == "S"
    assert report["final_rating"] == "C"
    assert report["high_risk_veto"] is True
    assert report["veto_applied"] is True
    assert report["sop_bucket"] == "AVOID_HIGH_RISK"


def test_veto_cap_a_caps_s_rating_to_a() -> None:
    rubric = biotech_rubric()
    card = make_card(
        rubric,
        dimension_scores=full_scores(rubric, 1.0),
        red_flags_triggered=["safety_hold"],
    )
    report = evaluate_stock_card(rubric, card)
    assert report["base_rating"] == "S"
    assert report["final_rating"] == "A"
    assert report["high_risk_veto"] is True
    assert report["veto_applied"] is True


def test_veto_cap_a_does_not_lower_c_rating_further() -> None:
    rubric = biotech_rubric()
    card = make_card(
        rubric,
        dimension_scores=full_scores(rubric, 0.5),
        red_flags_triggered=["safety_hold"],
    )
    report = evaluate_stock_card(rubric, card)
    assert report["base_rating"] == "C"
    assert report["final_rating"] == "C"
    assert report["veto_applied"] is True


def test_unknown_red_flag_id_is_reported_but_not_vetoed() -> None:
    rubric = humanoid_rubric()
    report = evaluate_stock_card(
        rubric,
        make_card(rubric, red_flags_triggered=["not_defined"]),
    )
    assert report["unknown_red_flags"] == ["not_defined"]
    assert report["high_risk_veto"] is False


def test_warn_red_flag_does_not_veto() -> None:
    rubric = biotech_rubric()
    report = evaluate_stock_card(
        rubric,
        make_card(rubric, red_flags_triggered=["cash_warning"]),
    )
    assert report["final_rating"] == "S"
    assert report["high_risk_veto"] is False


# ---------------------------------------------------------------------------
# Valuation cushion and SOP buckets
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("market_cap", "profit", "expected_status"),
    [
        (100.0, 5.0, "SAFETY_CUSHION_STRONG"),
        (150.0, 5.0, "SAFETY_CUSHION_STRONG"),
        (200.0, 5.0, "MODERATE_PREMIUM"),
        (225.0, 5.0, "MODERATE_PREMIUM"),
        (250.0, 5.0, "HIGH_PREMIUM_RISK"),
    ],
)
def test_core_business_pe_cushion_boundaries(
    market_cap: float,
    profit: float,
    expected_status: str,
) -> None:
    report = evaluate_stock_card(
        humanoid_rubric(),
        make_card(
            humanoid_rubric(),
            market_cap_yi=market_cap,
            core_business_net_profit_yi=profit,
        ),
    )
    valuation = cast(dict[str, Any], report["valuation_cushion"])
    assert valuation["cushion_status"] == expected_status
    assert valuation["implied_pe"] is not None


def test_core_loss_making_has_no_pe() -> None:
    report = evaluate_stock_card(
        humanoid_rubric(),
        make_card(
            humanoid_rubric(),
            market_cap_yi=100.0,
            core_business_net_profit_yi=-1.0,
        ),
    )
    valuation = cast(dict[str, Any], report["valuation_cushion"])
    assert valuation["implied_pe"] is None
    assert valuation["cushion_status"] == "CORE_LOSS_MAKING"


def test_missing_valuation_inputs_stay_unknown() -> None:
    report = evaluate_stock_card(humanoid_rubric(), make_card(humanoid_rubric()))
    valuation = cast(dict[str, Any], report["valuation_cushion"])
    assert valuation["implied_pe"] is None
    assert valuation["cushion_status"] == "UNKNOWN"


def test_non_pe_mode_returns_custom_or_manual() -> None:
    rubric = biotech_rubric()
    report = evaluate_stock_card(
        rubric,
        make_card(
            rubric,
            market_cap_yi=100.0,
            core_business_net_profit_yi=5.0,
        ),
    )
    valuation = cast(dict[str, Any], report["valuation_cushion"])
    assert valuation["mode"] == "custom"
    assert valuation["implied_pe"] is None
    assert valuation["cushion_status"] == "CUSTOM_OR_MANUAL"


def test_sop_priority_core_requires_high_score_and_coverage() -> None:
    rubric = humanoid_rubric()
    priority = evaluate_stock_card(
        rubric,
        make_card(rubric, dimension_scores=full_scores(rubric, 0.9)),
    )
    assert priority["sop_bucket"] == "PRIORITY_CORE"
    partial_scores = full_scores(rubric, 0.9)
    for dimension_id in list(partial_scores)[2:]:
        partial_scores[dimension_id] = {
            "score": None,
            "status": "UNKNOWN",
            "note": "",
            "evidence_refs": [],
        }
    partial = evaluate_stock_card(
        rubric,
        make_card(rubric, dimension_scores=partial_scores),
    )
    assert partial["coverage_ratio"] < 0.6
    assert partial["sop_bucket"] == "WATCH_VERIFY"


def test_sop_c_rating_goes_to_avoid_bucket() -> None:
    rubric = humanoid_rubric()
    report = evaluate_stock_card(
        rubric,
        make_card(rubric, dimension_scores=full_scores(rubric, 0.5)),
    )
    assert report["sop_bucket"] == "AVOID_HIGH_RISK"


# ---------------------------------------------------------------------------
# Theme board and Markdown export
# ---------------------------------------------------------------------------


def test_theme_board_distribution_and_sort_order() -> None:
    rubric = humanoid_rubric()
    veto_card = make_card(
        rubric,
        code="600001",
        camp_id="tesla_core",
        red_flags_triggered=["high_level_cashout"],
    )
    high_card = make_card(
        rubric,
        code="600009",
        camp_id="tesla_core",
        dimension_scores=full_scores(rubric, 0.9),
    )
    a_card = make_card(
        rubric,
        code="600003",
        camp_id="tesla_expected",
        dimension_scores=full_scores(rubric, 0.75),
    )
    unknown_card = make_card(
        rubric,
        code="600000",
        camp_id="domestic_shipping",
        dimension_scores={
            dimension.id: {
                "score": None,
                "status": "UNKNOWN",
                "note": "",
                "evidence_refs": [],
            }
            for dimension in rubric.dimensions
        },
    )
    board = evaluate_theme_board(rubric, [veto_card, unknown_card, a_card, high_card])
    cards = cast(list[dict[str, Any]], board["cards"])
    assert [item["code"] for item in cards] == ["600009", "600003", "600000", "600001"]
    distribution = cast(dict[str, Any], board["distribution"])
    assert distribution["by_rating"] == {"S": 1, "A": 1, "C": 1, "UNSCORED": 1}
    assert distribution["by_sop_bucket"]["AVOID_HIGH_RISK"] == 1
    assert distribution["by_sop_bucket"]["UNSCORED"] == 1


def test_markdown_export_contains_required_sections_and_unknown_marker() -> None:
    rubric = humanoid_rubric()
    scores = full_scores(rubric, 0.8)
    scores["supply_chain_moat"] = {
        "score": None,
        "status": "UNKNOWN",
        "note": "未找到公告",
        "evidence_refs": [],
    }
    card = make_card(
        rubric,
        code="002050.SZ",
        name="样例公司",
        dimension_scores=scores,
        red_flags_triggered=["wordplay_disclosure"],
    )
    markdown = export_card_markdown(rubric, card)
    assert "PROPOSED / 未校准候选" in markdown
    assert "### 个股诊断卡片：样例公司 / 002050" in markdown
    assert "#### 1. 核心硬指标核查" in markdown
    assert "#### 2. 分维度打分（5 维）" in markdown
    assert "UNKNOWN / 25（未核查，不折算为 0 分）" in markdown
    assert "#### 3. 红旗告警" in markdown
    assert "“文字游戏”式披露" in markdown
    assert "#### 4. 关键催化与风险点" in markdown
    assert "#### 5. 操作结论" in markdown
    assert "authority=false" in markdown


def test_all_six_seed_cards_evaluate_and_export_cleanly() -> None:
    rubric = humanoid_rubric()
    assert [card["code"] for card in rubric.seed_cards] == [
        "002050",
        "603009",
        "002048",
        "603179",
        "603119",
        "605488",
    ]
    for card in rubric.seed_cards:
        report = evaluate_stock_card(rubric, card)
        assert report["status"] == "PROPOSED"
        assert report["authority"] is False
        assert report["investment_value"] == "UNKNOWN"
        assert report["is_seed_example"] is True
        assert report["verification_status"] == "SEED_EXAMPLE_NEEDS_VERIFY"
        markdown = export_card_markdown(rubric, card)
        assert "PROPOSED / 未校准候选" in markdown
        assert "SEED_EXAMPLE_NEEDS_VERIFY" in markdown
    zhejiang = evaluate_stock_card(rubric, rubric.seed_cards[4])
    assert zhejiang["high_risk_veto"] is True
    assert zhejiang["final_rating"] == "C"


# ---------------------------------------------------------------------------
# Announcement scanner
# ---------------------------------------------------------------------------


def test_scan_announcements_matches_tones_categories_and_pdf_alias() -> None:
    rubric = humanoid_rubric()
    announcements = [
        {
            "id": "a1",
            "title": "关于泰国工厂扩产项目的公告",
            "date": "2026-12-01",
            "source": "CNINFO",
            "pdfUrl": "https://example.test/a1.pdf",
        },
        {
            "id": "a2",
            "title": "控股股东拟减持股份计划公告",
            "date": "2026-12-02",
            "source": "CNINFO",
            "pdf_url": "https://example.test/a2.pdf",
        },
        {
            "id": "a3",
            "title": "2026年半年度报告摘要",
            "date": "2026-12-03",
            "source": "CNINFO",
        },
    ]
    result = scan_announcements(rubric, announcements)
    assert result["total_scanned"] == 3
    assert result["matched_count"] == 3
    assert result["counts_by_tone"] == {"green": 1, "red": 1, "blue": 1}
    assert result["counts_by_category"] == {
        "capex_overseas": 1,
        "earnings_validation": 1,
        "shareholder_cashout": 1,
    }
    highlights = cast(list[dict[str, Any]], result["highlights"])
    assert highlights[0]["matched_rules"] == ["capex_overseas"]
    assert highlights[0]["tone"] == "green"
    assert highlights[0]["pdf_url"] == "https://example.test/a1.pdf"
    assert highlights[1]["pdf_url"] == "https://example.test/a2.pdf"


@pytest.mark.parametrize(
    "title",
    [
        "关于控股股东不减持股份的承诺公告",
        "关于股东提前终止减持计划的公告",
    ],
)
def test_scan_exclude_keywords_prevent_false_cashout(title: str) -> None:
    result = scan_announcements(
        humanoid_rubric(),
        [{"id": "x1", "title": title, "date": "2026-12-01"}],
    )
    assert result["matched_count"] == 0
    assert result["counts_by_tone"]["red"] == 0


def test_scan_positive_shareholder_action_is_green() -> None:
    result = scan_announcements(
        humanoid_rubric(),
        [
            {
                "id": "x2",
                "title": "关于控股股东增持股份计划的公告",
                "date": "2026-12-01",
            }
        ],
    )
    highlights = cast(list[dict[str, Any]], result["highlights"])
    assert highlights[0]["tone"] == "green"
    assert "shareholder_positive" in highlights[0]["matched_rules"]


def test_scan_red_flag_hints_never_auto_trigger() -> None:
    result = scan_announcements(
        humanoid_rubric(),
        [
            {
                "id": "r1",
                "title": "关于高溢价收购股权的公告",
                "date": "2026-12-01",
                "pdf_url": "https://example.test/r1.pdf",
            }
        ],
    )
    hints = cast(list[dict[str, Any]], result["red_flag_hints"])
    assert len(hints) == 1
    assert hints[0]["rule_id"] == "wordplay_or_ma"
    assert hints[0]["auto_red_flag"] is False
    assert hints[0]["requires_manual_confirmation"] is True
    assert hints[0]["pdf_url"] == "https://example.test/r1.pdf"
    assert result["governance"]["status"] == "PROPOSED"


# ---------------------------------------------------------------------------
# Industry-agnostic biotech end-to-end
# ---------------------------------------------------------------------------


def test_biotech_four_dimensions_run_without_robot_assumptions() -> None:
    rubric = biotech_rubric()
    assert len(rubric.dimensions) == 4
    assert [dimension.weight for dimension in rubric.dimensions] == [35.0, 30.0, 20.0, 15.0]
    card = make_card(
        rubric,
        code="688001.SH",
        name="创新药样例",
        camp_id="platform_biotech",
        dimension_scores={
            "clinical_validation": {
                "score": 30.0,
                "status": "SCORED",
                "note": "",
                "evidence_refs": [],
            },
            "pipeline_depth": {
                "score": 24.0,
                "status": "SCORED",
                "note": "",
                "evidence_refs": [],
            },
            "commercialization": {
                "score": 12.0,
                "status": "SCORED",
                "note": "",
                "evidence_refs": [],
            },
            "cash_runway": {
                "score": None,
                "status": "UNKNOWN",
                "note": "",
                "evidence_refs": [],
            },
        },
    )
    report = evaluate_stock_card(rubric, card)
    assert report["rubric_id"] == "biotech_pipeline"
    assert report["raw_scored_points"] == 66.0
    assert report["scored_weight"] == 85.0
    assert report["unknown_dimensions"] == ["cash_runway"]
    assert report["normalized_score"] == 77.6
    assert report["valuation_cushion"]["mode"] == "custom"


def test_biotech_red_flags_announcements_markdown_and_audit() -> None:
    rubric = biotech_rubric()
    scores = full_scores(rubric, 1.0)
    for dimension in rubric.dimensions:
        scores[dimension.id]["evidence_refs"] = [evidence_ref(dimension.id)]
    card = make_card(
        rubric,
        code="688001.SH",
        name="创新药样例",
        camp_id="platform_biotech",
        dimension_scores=scores,
        red_flags_triggered=["safety_hold"],
        hard_metrics={"pipeline_phase": "III期（待核验）", "cash_runway_months": 30},
    )
    report = evaluate_stock_card(rubric, card)
    assert report["final_rating"] == "A"
    assert report["sop_bucket"] == "AVOID_HIGH_RISK"
    markdown = export_card_markdown(rubric, card, report)
    assert "临床验证" in markdown
    assert "CUSTOM_OR_MANUAL" in markdown
    audit = audit_diagnosis_card(rubric, card, as_of_date=date(2026, 1, 15))
    assert audit["verdict"] == "RED"
    assert audit["veto_triggered"] is True
    scan = scan_announcements(
        rubric,
        [
            {"id": "b1", "title": "核心管线达到主要终点并获批上市"},
            {"id": "b2", "title": "公司宣布暂停临床入组"},
            {"id": "b3", "title": "公司发布定增预案"},
            {"id": "b4", "title": "核心管线未达到主要终点"},
        ],
    )
    assert scan["counts_by_tone"] == {"green": 1, "red": 1, "blue": 1}
    assert scan["matched_count"] == 3


# ---------------------------------------------------------------------------
# Real thesis-audit integration
# ---------------------------------------------------------------------------


def test_audit_green_when_all_high_dimensions_have_independent_official_evidence() -> None:
    rubric = humanoid_rubric()
    card = audited_card(rubric)
    result = audit_diagnosis_card(rubric, card, as_of_date=date(2026, 1, 15))
    assert result["verdict"] == "GREEN"
    assert result["unsupported_dimensions"] == []
    assert result["pit_warnings"] == []
    assert result["weak_source_warnings"] == []
    assert result["thesis_status"] == "SUPPORTED"
    assert result["graph_metrics"]["unsupported_assertions"] == 0
    assert result["governance"] == {
        "schema": DIAGNOSIS_REPORT_SCHEMA,
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "calibration_status": "V1_CANDIDATE_UNCALIBRATED",
        "formal_proof": False,
    }


def test_audit_amber_with_one_unsupported_high_dimension() -> None:
    rubric = humanoid_rubric()
    card = audited_card(rubric)
    scores = cast(dict[str, dict[str, Any]], card["dimension_scores"])
    scores["capex_capacity"]["evidence_refs"] = []
    result = audit_diagnosis_card(rubric, card, as_of_date=date(2026, 1, 15))
    assert result["verdict"] == "AMBER"
    assert "capex_capacity" in result["unsupported_dimensions"]
    requests = cast(list[dict[str, Any]], result["evidence_requests"])
    assert any(
        request["request_id"] == "evidence_for:capex_capacity" for request in requests
    )
    assert result["graph_metrics"]["unsupported_assertion_count"] >= 1


def test_audit_red_with_two_or_more_unsupported_high_dimensions() -> None:
    rubric = humanoid_rubric()
    card = audited_card(rubric)
    scores = cast(dict[str, dict[str, Any]], card["dimension_scores"])
    scores["capex_capacity"]["evidence_refs"] = []
    scores["commercialization"]["evidence_refs"] = []
    result = audit_diagnosis_card(rubric, card, as_of_date=date(2026, 1, 15))
    assert result["verdict"] == "RED"
    assert result["unsupported_dimensions"] == [
        "capex_capacity",
        "commercialization",
    ]
    assert result["graph_metrics"]["unsupported_assertions"] >= 2


def test_audit_red_on_pit_future_disclosure() -> None:
    rubric = humanoid_rubric()
    card = audited_card(rubric)
    scores = cast(dict[str, dict[str, Any]], card["dimension_scores"])
    scores["capex_capacity"]["evidence_refs"] = [
        evidence_ref("capex_capacity", when="2026-02-01")
    ]
    result = audit_diagnosis_card(rubric, card, as_of_date=date(2026, 1, 15))
    assert result["verdict"] == "RED"
    assert result["graph_metrics"]["pit_violation_count"] == 1
    pit_warnings = cast(list[dict[str, Any]], result["pit_warnings"])
    assert any(item["pit_state"] == "PIT_VIOLATION" for item in pit_warnings)
    assert result["claim_statuses"]["dim:capex_capacity"] == "PIT_VIOLATION"


def test_audit_amber_on_same_day_date_precision() -> None:
    rubric = humanoid_rubric()
    card = audited_card(rubric, when="2026-01-15")
    result = audit_diagnosis_card(rubric, card, as_of_date=date(2026, 1, 15))
    assert result["verdict"] == "AMBER"
    assert result["claim_statuses"]["dim:capex_capacity"] == "PIT_BLOCKED"
    assert result["graph_metrics"]["pit_violation_count"] == 0


def test_audit_red_and_attack_edge_on_triggered_red_flag() -> None:
    rubric = humanoid_rubric()
    card = audited_card(rubric, red_flags_triggered=["high_level_cashout"])
    result = audit_diagnosis_card(rubric, card, as_of_date=date(2026, 1, 15))
    assert result["verdict"] == "RED"
    assert result["veto_triggered"] is True
    assert result["thesis_status"] == "ATTACKED"
    assert result["graph_metrics"]["attack_edge_count"] == 1


def test_audit_amber_on_interactive_qa_only_evidence() -> None:
    rubric = humanoid_rubric()
    card = audited_card(rubric, family="interactive_qa")
    result = audit_diagnosis_card(rubric, card, as_of_date=date(2026, 1, 15))
    assert result["verdict"] == "AMBER"
    warnings = cast(list[dict[str, Any]], result["weak_source_warnings"])
    assert any(item["code"] == "INTERACTIVE_QA_ONLY" for item in warnings)
    assert result["single_or_weak_source_warnings"] == result["weak_source_warnings"]


def test_audit_amber_on_single_non_official_manual_note() -> None:
    rubric = humanoid_rubric()
    card = audited_card(rubric, family="manual_note")
    result = audit_diagnosis_card(rubric, card, as_of_date=date(2026, 1, 15))
    assert result["verdict"] == "AMBER"
    warnings = cast(list[dict[str, Any]], result["weak_source_warnings"])
    assert any(item["code"] == "SINGLE_WEAK_SOURCE" for item in warnings)
    assert result["official_evidence_gaps"] == [
        "capex_capacity",
        "supply_chain_moat",
        "commercialization",
        "chips_shareholder",
        "core_safety_cushion",
    ]


def test_audit_unknown_dimension_generates_prioritized_evidence_request() -> None:
    rubric = humanoid_rubric()
    card = audited_card(rubric)
    scores = cast(dict[str, dict[str, Any]], card["dimension_scores"])
    scores["capex_capacity"] = {
        "score": None,
        "status": "UNKNOWN",
        "note": "",
        "evidence_refs": [],
    }
    scores["core_safety_cushion"] = {
        "score": None,
        "status": "UNKNOWN",
        "note": "",
        "evidence_refs": [],
    }
    result = audit_diagnosis_card(rubric, card, as_of_date=date(2026, 1, 15))
    assert result["verdict"] == "AMBER"
    requests = cast(list[dict[str, Any]], result["evidence_requests"])
    request_ids = [item["request_id"] for item in requests]
    assert "unknown_dimension:capex_capacity" in request_ids
    assert "unknown_dimension:core_safety_cushion" in request_ids
    capex_position = request_ids.index("unknown_dimension:capex_capacity")
    safety_position = request_ids.index("unknown_dimension:core_safety_cushion")
    assert capex_position < safety_position
    assert result["top_voi_questions"] == result["evidence_requests"]


def test_audit_seed_pending_generates_verification_request_and_amber() -> None:
    rubric = humanoid_rubric()
    card = audited_card(
        rubric,
        is_seed_example=True,
        verification_status="SEED_EXAMPLE_NEEDS_VERIFY",
        source_note="示范初稿待核验",
    )
    result = audit_diagnosis_card(rubric, card, as_of_date=date(2026, 1, 15))
    assert result["verdict"] == "AMBER"
    assert result["seed_pending"] is True
    requests = cast(list[dict[str, Any]], result["evidence_requests"])
    assert any(item["request_id"] == "seed_example_verification" for item in requests)


def test_audit_supports_timestamp_evidence_before_cutoff() -> None:
    rubric = humanoid_rubric()
    card = audited_card(rubric, when="2025-12-31T10:30:00+08:00")
    result = audit_diagnosis_card(rubric, card, as_of_date=date(2026, 1, 15))
    assert result["verdict"] == "GREEN"
    assert result["pit_warnings"] == []


def test_audit_without_as_of_date_marks_pit_check_not_applied() -> None:
    rubric = humanoid_rubric()
    card = audited_card(rubric, when="2099-01-01")
    result = audit_diagnosis_card(rubric, card)
    assert result["verdict"] == "GREEN"
    assert result["pit_check"] == "NOT_APPLIED_NO_AS_OF_DATE"
    assert result["as_of_date"] is None


def test_audit_red_flag_request_has_manual_review_hint_and_governance() -> None:
    rubric = humanoid_rubric()
    card = audited_card(rubric, red_flags_triggered=["wordplay_disclosure"])
    result = audit_diagnosis_card(rubric, card, as_of_date=date(2026, 1, 15))
    assert result["status"] == "PROPOSED"
    assert result["authority"] is False
    assert result["investment_value"] == "UNKNOWN"
    assert result["formal_proof"] is False
    assert result["verdict"] == "RED"
    assert "TRIGGERED_RED_FLAG_VETO" in result["verdict_reasons"]


def test_biotech_audit_green_uses_custom_template_rules() -> None:
    rubric = biotech_rubric()
    card = audited_card(rubric, when="2025-12-31")
    result = audit_diagnosis_card(rubric, card, as_of_date=date(2026, 1, 15))
    assert result["verdict"] == "GREEN"
    assert result["rubric_id"] == "biotech_pipeline"
    assert result["graph_metrics"]["facts_total"] == 4

