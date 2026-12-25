"""Offline acceptance tests for all built-in theme rubrics and valuation anchors."""

from __future__ import annotations

import json
from typing import Any, cast

import pytest

from trading_system.thematic_research import (
    RubricPack,
    evaluate_stock_card,
    evaluate_theme_board,
    export_card_markdown,
    list_rubrics,
    load_rubric,
    scan_announcements,
)

BANNED_TERMS = (
    "主力",
    "庄家",
    "机构建仓",
    "机构吸筹",
    "散户恐慌",
    "主力痕迹",
    "主力出货",
    "庄家出货",
)

EXPECTED_THEME_MAPPING: dict[str, str] = {
    "humanoid_robotics": "robotics",
    "dividend_lowvol": "dividend-lowvol",
    "broker_fintech": "broker-fintech",
    "ev_battery": "ev-battery",
    "semiconductor": "semiconductor",
    "ai_compute": "ai-compute",
    "ai_software": "ai-software",
}

EXPECTED_VALUATION_MODES: dict[str, str] = {
    "humanoid_robotics": "core_business_pe",
    "dividend_lowvol": "dividend_yield",
    "broker_fintech": "pb_roe",
    "ev_battery": "peg",
    "semiconductor": "core_business_pe",
    "ai_compute": "peg",
    "ai_software": "core_business_pe",
}

NEW_SIX_RUBRICS: tuple[str, ...] = (
    "dividend_lowvol",
    "broker_fintech",
    "ev_battery",
    "semiconductor",
    "ai_compute",
    "ai_software",
)

EXPECTED_SEED_CODES: dict[str, list[str]] = {
    "dividend_lowvol": ["601088", "600900", "600036", "601288", "600941"],
    "broker_fintech": ["600030", "300059", "601211", "601688", "300033"],
    "ev_battery": ["002594", "300750", "603659", "601127", "002920"],
    "semiconductor": ["002371", "688981", "688012", "688041", "603501"],
    "ai_compute": ["300308", "300502", "002463", "601138", "002384"],
    "ai_software": ["002230", "688111", "601360", "300496", "000977"],
}

ALL_RUBRIC_IDS: tuple[str, ...] = tuple(EXPECTED_THEME_MAPPING)


def _full_scores(rubric: RubricPack, ratio: float) -> dict[str, dict[str, Any]]:
    return {
        dimension.id: {
            "score": dimension.weight * ratio,
            "status": "SCORED",
            "note": "offline test fixture",
            "evidence_refs": [],
        }
        for dimension in rubric.dimensions
    }


def _make_card(
    rubric: RubricPack,
    *,
    code: str = "600000.SH",
    dimension_scores: dict[str, dict[str, Any]] | None = None,
    **overrides: Any,
) -> dict[str, Any]:
    camp_id = rubric.camps[0].id if rubric.camps else ""
    card: dict[str, Any] = {
        "code": code,
        "name": "测试公司",
        "rubric_id": rubric.rubric_id,
        "updated_at": "2026-12-25",
        "camp_id": camp_id,
        "segment": "测试环节",
        "hard_metrics": {},
        "dimension_scores": (
            dimension_scores if dimension_scores is not None else _full_scores(rubric, 0.8)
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


def _assert_no_banned_terms(payload: str, label: str) -> None:
    for term in BANNED_TERMS:
        assert term not in payload, f"banned term {term!r} found in {label}"


def _announcement_titles(rubric: RubricPack) -> list[dict[str, str]]:
    return [
        {
            "id": f"ann-{rule.id}",
            "title": f"关于{rule.keywords[0]}的公告",
            "date": "2026-12-25",
            "source": "CNINFO",
        }
        for rule in rubric.announcement_rules
    ]


# ---------------------------------------------------------------------------
# Built-in registry
# ---------------------------------------------------------------------------


def test_list_rubrics_contains_all_seven_mainline_themes() -> None:
    summaries = list_rubrics()
    by_id = {str(item["rubric_id"]): item for item in summaries}
    assert set(by_id) == set(EXPECTED_THEME_MAPPING)
    for rubric_id, ui_theme_id in EXPECTED_THEME_MAPPING.items():
        summary = by_id[rubric_id]
        assert summary["ui_theme_id"] == ui_theme_id
        assert summary["status"] == "PROPOSED"
        assert summary["calibration_status"] == "V1_CANDIDATE_UNCALIBRATED"
        assert summary["dimension_count"] == 5
        assert summary["red_flag_count"] == 4
    assert len({str(item["ui_theme_id"]) for item in summaries}) == 7


@pytest.mark.parametrize("rubric_id", ALL_RUBRIC_IDS)
def test_each_rubric_loads_with_unified_governance(rubric_id: str) -> None:
    rubric = load_rubric(rubric_id)
    assert rubric.schema == "thematic.rubric@1"
    assert rubric.status == "PROPOSED"
    assert rubric.authority is False
    assert rubric.investment_value == "UNKNOWN"
    assert rubric.calibration_status == "V1_CANDIDATE_UNCALIBRATED"
    assert rubric.rubric_id == rubric_id
    assert rubric.ui_theme_id == EXPECTED_THEME_MAPPING[rubric_id]
    assert rubric.valuation_anchor.mode == EXPECTED_VALUATION_MODES[rubric_id]


@pytest.mark.parametrize("rubric_id", ALL_RUBRIC_IDS)
def test_each_rubric_has_complete_structure(rubric_id: str) -> None:
    rubric = load_rubric(rubric_id)
    assert len(rubric.pricing_anchors) == 3
    assert len(rubric.anti_cocoon_metrics) == 3
    assert 4 <= len(rubric.global_benchmarks) <= 6
    assert 4 <= len(rubric.camps) <= 5
    assert len(rubric.hard_metric_fields) == 3
    assert len(rubric.dimensions) == 5
    assert sum(dimension.weight for dimension in rubric.dimensions) == pytest.approx(100.0)
    assert len(rubric.red_flags) == 4
    assert all(flag.severity == "VETO_CAP_C" for flag in rubric.red_flags)
    assert len(rubric.announcement_rules) == 5
    assert {rule.tone for rule in rubric.announcement_rules} == {"green", "red", "blue"}
    assert len(rubric.sop_phases) == 3
    expected_card_count = 6 if rubric_id == "humanoid_robotics" else 5
    assert len(rubric.seed_cards) == expected_card_count


@pytest.mark.parametrize("rubric_id", NEW_SIX_RUBRICS)
def test_new_rubric_seed_codes_match_spec(rubric_id: str) -> None:
    rubric = load_rubric(rubric_id)
    assert [str(card["code"]) for card in rubric.seed_cards] == EXPECTED_SEED_CODES[rubric_id]


@pytest.mark.parametrize("rubric_id", NEW_SIX_RUBRICS)
def test_new_rubric_seed_cards_are_unverified_examples(rubric_id: str) -> None:
    rubric = load_rubric(rubric_id)
    for card in rubric.seed_cards:
        assert card["rubric_id"] == rubric_id
        assert card["is_seed_example"] is True
        assert card["verification_status"] == "SEED_EXAMPLE_NEEDS_VERIFY"
        assert card["market_cap_yi"] is None
        assert card["core_business_net_profit_yi"] is None
        assert card["camp_id"] in {camp.id for camp in rubric.camps}
        scores = cast(dict[str, dict[str, Any]], card["dimension_scores"])
        assert set(scores) == {dimension.id for dimension in rubric.dimensions}
        for entry in scores.values():
            assert entry["evidence_refs"] == []
            assert entry["status"] == "SCORED"


# ---------------------------------------------------------------------------
# End-to-end smoke for all seven templates
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("rubric_id", ALL_RUBRIC_IDS)
def test_evaluate_theme_board_smoke_for_every_rubric(rubric_id: str) -> None:
    rubric = load_rubric(rubric_id)
    board = evaluate_theme_board(rubric, rubric.seed_cards)
    assert board["rubric_id"] == rubric_id
    assert board["status"] == "PROPOSED"
    assert board["authority"] is False
    assert board["investment_value"] == "UNKNOWN"
    assert board["total_cards"] == len(rubric.seed_cards)
    cards = cast(list[dict[str, Any]], board["cards"])
    assert len(cards) == len(rubric.seed_cards)
    for card_report in cards:
        assert card_report["is_seed_example"] is True
        assert card_report["verification_status"] == "SEED_EXAMPLE_NEEDS_VERIFY"
        assert card_report["coverage_ratio"] == 1.0
        assert card_report["valuation_cushion"]["mode"] == rubric.valuation_anchor.mode


@pytest.mark.parametrize("rubric_id", ALL_RUBRIC_IDS)
def test_scan_announcements_smoke_for_every_rubric(rubric_id: str) -> None:
    rubric = load_rubric(rubric_id)
    announcements = _announcement_titles(rubric)
    result = scan_announcements(rubric, announcements)
    assert result["total_scanned"] == len(rubric.announcement_rules)
    assert result["matched_count"] == len(rubric.announcement_rules)
    highlights = cast(list[dict[str, Any]], result["highlights"])
    matched_rules = {
        str(rule_id)
        for highlight in highlights
        for rule_id in cast(list[str], highlight["matched_rules"])
    }
    assert matched_rules == {rule.id for rule in rubric.announcement_rules}
    assert result["counts_by_tone"]["red"] == 2
    assert result["counts_by_tone"]["green"] == 2
    assert result["counts_by_tone"]["blue"] == 1


@pytest.mark.parametrize("rubric_id", ALL_RUBRIC_IDS)
def test_no_banned_terms_in_rubric_text_or_outputs(rubric_id: str) -> None:
    rubric = load_rubric(rubric_id)
    _assert_no_banned_terms(
        json.dumps(rubric.to_dict(), ensure_ascii=False),
        f"{rubric_id} rubric",
    )
    board = evaluate_theme_board(rubric, rubric.seed_cards)
    _assert_no_banned_terms(
        json.dumps(board, ensure_ascii=False),
        f"{rubric_id} board",
    )
    cards = cast(list[dict[str, Any]], board["cards"])
    for card, card_report in zip(rubric.seed_cards, cards, strict=True):
        markdown = export_card_markdown(rubric, card, card_report)
        _assert_no_banned_terms(markdown, f"{rubric_id} markdown {card_report['code']}")
    scan_result = scan_announcements(rubric, _announcement_titles(rubric))
    _assert_no_banned_terms(
        json.dumps(scan_result, ensure_ascii=False),
        f"{rubric_id} scan",
    )


# ---------------------------------------------------------------------------
# Multi-mode valuation anchors
# ---------------------------------------------------------------------------


def _cushion(rubric: RubricPack, **card_fields: Any) -> dict[str, Any]:
    report = evaluate_stock_card(rubric, _make_card(rubric, **card_fields))
    return cast(dict[str, Any], report["valuation_cushion"])


def test_dividend_yield_anchor_missing_input_falls_back() -> None:
    rubric = load_rubric("dividend_lowvol")
    cushion = _cushion(rubric)
    assert cushion["mode"] == "dividend_yield"
    assert cushion["implied_pe"] is None
    assert cushion["cushion_status"] == "CUSTOM_OR_MANUAL"


@pytest.mark.parametrize(
    ("yield_pct", "expected_status"),
    [
        (5.5, "SAFETY_CUSHION_STRONG"),
        (5.0, "SAFETY_CUSHION_STRONG"),
        (4.2, "MODERATE_CUSHION"),
        (3.5, "MODERATE_CUSHION"),
        (2.8, "THIN_CUSHION"),
    ],
)
def test_dividend_yield_anchor_bands(yield_pct: float, expected_status: str) -> None:
    rubric = load_rubric("dividend_lowvol")
    cushion = _cushion(rubric, dividend_yield_pct=yield_pct)
    assert cushion["cushion_status"] == expected_status
    assert "股息率" in str(cushion["explanation"])


def test_dividend_yield_anchor_reads_hard_metrics_and_spread() -> None:
    rubric = load_rubric("dividend_lowvol")
    from_hard_metrics = _cushion(
        rubric,
        hard_metrics={"dividend_yield_pct": 5.2, "treasury_10y_pct": 2.0},
    )
    assert from_hard_metrics["cushion_status"] == "SAFETY_CUSHION_STRONG"
    assert "利差" in str(from_hard_metrics["explanation"])
    below_treasury = _cushion(
        rubric,
        dividend_yield_pct=4.0,
        treasury_10y_pct=4.5,
    )
    assert below_treasury["cushion_status"] == "THIN_CUSHION"
    non_positive = _cushion(rubric, dividend_yield_pct=0.0)
    assert non_positive["cushion_status"] == "DIVIDEND_YIELD_NON_POSITIVE"


def test_pb_roe_anchor_missing_inputs_fall_back() -> None:
    rubric = load_rubric("broker_fintech")
    assert _cushion(rubric)["cushion_status"] == "CUSTOM_OR_MANUAL"
    assert _cushion(rubric, pb=1.2)["cushion_status"] == "CUSTOM_OR_MANUAL"
    assert _cushion(rubric, roe_pct=10.0)["cushion_status"] == "CUSTOM_OR_MANUAL"


@pytest.mark.parametrize(
    ("pb", "roe_pct", "expected_status"),
    [
        (1.0, 12.0, "SAFETY_CUSHION_STRONG"),
        (1.5, 10.0, "MODERATE_PREMIUM"),
        (2.0, 8.0, "HIGH_PREMIUM_RISK"),
    ],
)
def test_pb_roe_anchor_bands(pb: float, roe_pct: float, expected_status: str) -> None:
    rubric = load_rubric("broker_fintech")
    cushion = _cushion(rubric, pb=pb, roe_pct=roe_pct)
    assert cushion["cushion_status"] == expected_status
    assert "PB-ROE" in str(cushion["explanation"])


def test_pb_roe_anchor_rejects_non_positive_inputs() -> None:
    rubric = load_rubric("broker_fintech")
    assert _cushion(rubric, pb=1.2, roe_pct=0.0)["cushion_status"] == "ROE_NON_POSITIVE"
    assert _cushion(rubric, pb=-0.5, roe_pct=10.0)["cushion_status"] == "PB_NON_POSITIVE"


def test_peg_anchor_missing_input_falls_back() -> None:
    rubric = load_rubric("ev_battery")
    cushion = _cushion(rubric)
    assert cushion["mode"] == "peg"
    assert cushion["implied_pe"] is None
    assert cushion["cushion_status"] == "CUSTOM_OR_MANUAL"


@pytest.mark.parametrize(
    ("peg", "expected_status"),
    [
        (0.8, "SAFETY_CUSHION_STRONG"),
        (1.2, "MODERATE_PREMIUM"),
        (2.0, "HIGH_PREMIUM_RISK"),
    ],
)
def test_peg_anchor_bands(peg: float, expected_status: str) -> None:
    rubric = load_rubric("ev_battery")
    cushion = _cushion(rubric, peg=peg)
    assert cushion["cushion_status"] == expected_status
    assert "PEG" in str(cushion["explanation"])


def test_peg_anchor_reads_hard_metrics_and_derives_from_pe_growth() -> None:
    rubric = load_rubric("ai_compute")
    from_hard_metrics = _cushion(rubric, hard_metrics={"peg": 0.9})
    assert from_hard_metrics["cushion_status"] == "SAFETY_CUSHION_STRONG"
    derived = _cushion(rubric, pe=30.0, net_profit_growth_pct=40.0)
    assert derived["cushion_status"] == "SAFETY_CUSHION_STRONG"
    assert "推算" in str(derived["explanation"])
    not_applicable = _cushion(rubric, peg=-0.5)
    assert not_applicable["cushion_status"] == "PEG_NOT_APPLICABLE"


def test_core_business_pe_anchor_remains_unchanged() -> None:
    rubric = load_rubric("semiconductor")
    missing = _cushion(rubric)
    assert missing["cushion_status"] == "UNKNOWN"
    assert missing["implied_pe"] is None
    strong = _cushion(rubric, market_cap_yi=100.0, core_business_net_profit_yi=3.0)
    assert strong["cushion_status"] == "SAFETY_CUSHION_STRONG"
    assert strong["implied_pe"] == 33.33
