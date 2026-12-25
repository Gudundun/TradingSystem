"""Pure deterministic thematic stock and theme-board diagnosis engine.

The engine is industry-agnostic: dimensions, weights, camps, hard-metric
fields, red flags, valuation mode, and SOP phases all come from a validated
``RubricPack``.  It performs no network, database, filesystem, or clock access.
Unknown dimensions stay ``UNKNOWN`` and are never silently converted to zero.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from typing import Any, cast

from trading_system.thematic_research.rubric import (
    CALIBRATION_V1_CANDIDATE,
    DIAGNOSIS_REPORT_SCHEMA,
    INVESTMENT_VALUE_UNKNOWN,
    STATUS_PROPOSED,
    RubricPack,
    ValuationAnchorSpec,
)

UNKNOWN = "UNKNOWN"
SCORED = "SCORED"

DEFAULT_DIVIDEND_YIELD_SAFE_PCT = 5.0
DEFAULT_DIVIDEND_YIELD_MODERATE_PCT = 3.5
DEFAULT_SPREAD_SAFE_PCT = 2.0
DEFAULT_SPREAD_MODERATE_PCT = 0.5
DEFAULT_PB_ROE_SAFE_PE = 10.0
DEFAULT_PB_ROE_MODERATE_PE = 15.0
DEFAULT_PEG_SAFE_MAX = 1.0
DEFAULT_PEG_MODERATE_MAX = 1.5

_VALUATION_METRIC_KEYS = (
    "dividend_yield_pct",
    "treasury_10y_pct",
    "pb",
    "roe_pct",
    "peg",
    "pe",
    "net_profit_growth_pct",
)

SOP_BUCKET_LABELS: dict[str, str] = {
    "PRIORITY_CORE": "优先深度研究（不等于买入建议）",
    "WATCH_VERIFY": "观察并核验",
    "AVOID_HIGH_RISK": "高风险回避区",
    "UNSCORED": "信息不足，暂不评级",
}

_CODE_PATTERN = re.compile(
    r"^(?:(?:SH|SZ|BJ)\s*)?(\d{6})(?:\.(?:SH|SZ|BJ))?$",
    re.IGNORECASE,
)


def _governance() -> dict[str, Any]:
    return {
        "schema": DIAGNOSIS_REPORT_SCHEMA,
        "status": STATUS_PROPOSED,
        "authority": False,
        "investment_value": INVESTMENT_VALUE_UNKNOWN,
        "calibration_status": CALIBRATION_V1_CANDIDATE,
    }


def _as_mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{path} must be an object")
    return cast(Mapping[str, Any], value)


def _optional_text(raw: Mapping[str, Any], key: str, path: str) -> str:
    value = raw.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{path}.{key} must be a string or null")
    return value.strip()


def _optional_number(raw: Mapping[str, Any], key: str, path: str) -> float | None:
    value = raw.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{path}.{key} must be a finite number or null")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{path}.{key} must be a finite number or null")
    return result


def _string_list(value: Any, path: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ValueError(f"{path} must be an array of strings")
    result: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str):
            raise ValueError(f"{path}[{index}] must be a string")
        result.append(item)
    return result


def _normalise_code(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("card.code must be a 6-digit code string with optional suffix")
    match = _CODE_PATTERN.fullmatch(value.strip())
    if match is None:
        raise ValueError("card.code must be a 6-digit code with optional exchange prefix/suffix")
    return match.group(1)


def _validate_card_metadata(rubric: RubricPack, card: Mapping[str, Any]) -> None:
    card_rubric_id = card.get("rubric_id")
    if card_rubric_id is not None:
        if not isinstance(card_rubric_id, str):
            raise ValueError("card.rubric_id must be a string")
        if card_rubric_id and card_rubric_id != rubric.rubric_id:
            raise ValueError(
                f"card.rubric_id {card_rubric_id!r} does not match rubric {rubric.rubric_id!r}"
            )
    camp_id = _optional_text(card, "camp_id", "card")
    if camp_id:
        known_camps = {camp.id for camp in rubric.camps}
        if camp_id not in known_camps:
            raise ValueError(f"card.camp_id {camp_id!r} is not defined by rubric")


def _score_dimension(
    rubric: RubricPack,
    card: Mapping[str, Any],
    scores_raw: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], list[str], float, float]:
    breakdown: list[dict[str, Any]] = []
    unknown_dimensions: list[str] = []
    scored_points: list[float] = []
    scored_weights: list[float] = []

    for dimension in rubric.dimensions:
        entry_value = scores_raw.get(dimension.id)
        entry: Mapping[str, Any] = {}
        if entry_value is not None:
            entry = _as_mapping(entry_value, f"card.dimension_scores.{dimension.id}")

        raw_status = entry.get("status")
        if raw_status is None:
            status = SCORED if entry.get("score") is not None else UNKNOWN
        elif isinstance(raw_status, str) and raw_status in {SCORED, UNKNOWN}:
            status = raw_status
        else:
            raise ValueError(
                f"card.dimension_scores.{dimension.id}.status must be 'SCORED' or 'UNKNOWN'"
            )

        raw_score = entry.get("score")
        parsed_score: float | None = None
        if raw_score is not None:
            if isinstance(raw_score, bool) or not isinstance(raw_score, (int, float)):
                raise ValueError(
                    f"card.dimension_scores.{dimension.id}.score must be a finite number"
                )
            parsed_score = float(raw_score)
            if not math.isfinite(parsed_score):
                raise ValueError(f"card.dimension_scores.{dimension.id}.score must be finite")
            if parsed_score < 0.0 or parsed_score > dimension.weight:
                raise ValueError(
                    f"card.dimension_scores.{dimension.id}.score must be between "
                    f"0.0 and {dimension.weight:g}"
                )

        if status == UNKNOWN or parsed_score is None:
            status = UNKNOWN
            score: float | None = None
        else:
            score = parsed_score
            scored_points.append(score)
            scored_weights.append(dimension.weight)

        raw_refs = entry.get("evidence_refs", [])
        if raw_refs is None:
            raw_refs = []
        if isinstance(raw_refs, (str, bytes)) or not isinstance(raw_refs, Sequence):
            raise ValueError(f"card.dimension_scores.{dimension.id}.evidence_refs must be an array")
        evidence_refs: list[dict[str, Any]] = []
        for index, ref_value in enumerate(raw_refs):
            ref = _as_mapping(
                ref_value,
                f"card.dimension_scores.{dimension.id}.evidence_refs[{index}]",
            )
            evidence_refs.append(dict(ref))

        note = _optional_text(entry, "note", f"card.dimension_scores.{dimension.id}")
        if status == UNKNOWN:
            unknown_dimensions.append(dimension.id)
            breakdown.append(
                {
                    "dimension_id": dimension.id,
                    "name": dimension.name,
                    "weight": dimension.weight,
                    "score": None,
                    "status": UNKNOWN,
                    "pct_of_weight": None,
                    "contribution_points": None,
                    "evidence_count": len(evidence_refs),
                    "evidence_refs": evidence_refs,
                    "note": note,
                }
            )
        else:
            assert score is not None
            breakdown.append(
                {
                    "dimension_id": dimension.id,
                    "name": dimension.name,
                    "weight": dimension.weight,
                    "score": score,
                    "status": SCORED,
                    "pct_of_weight": round(score / dimension.weight * 100.0, 1),
                    "contribution_points": score,
                    "evidence_count": len(evidence_refs),
                    "evidence_refs": evidence_refs,
                    "note": note,
                }
            )

    raw_scored_points = round(math.fsum(scored_points), 6)
    scored_weight = round(math.fsum(scored_weights), 6)
    return breakdown, unknown_dimensions, raw_scored_points, scored_weight


def _rating_from_score(rubric: RubricPack, normalized_score: float | None) -> str:
    if normalized_score is None:
        return "UNSCORED"
    if normalized_score >= rubric.rating_bands.s_min:
        return "S"
    if normalized_score >= rubric.rating_bands.a_min:
        return "A"
    return "C"


def _confidence_from_coverage(scored_weight: float) -> str:
    if scored_weight <= 0.0:
        return "UNSCORED"
    if abs(scored_weight - 100.0) <= 1e-6:
        return "FULL_COVERAGE"
    if scored_weight >= 60.0 - 1e-9:
        return "MEDIUM_PARTIAL_COVERAGE"
    return "LOW_PARTIAL_COVERAGE"


def _resolve_valuation_metrics(
    card: Mapping[str, Any],
    hard_metrics: Mapping[str, Any],
) -> dict[str, float | None]:
    resolved: dict[str, float | None] = {}
    for key in _VALUATION_METRIC_KEYS:
        value = _optional_number(card, key, "card")
        if value is None:
            raw = hard_metrics.get(key)
            if (
                isinstance(raw, (int, float))
                and not isinstance(raw, bool)
                and math.isfinite(float(raw))
            ):
                value = float(raw)
        resolved[key] = value
    return resolved


def _manual_valuation_fallback(
    anchor: ValuationAnchorSpec,
    result: dict[str, Any],
) -> dict[str, Any]:
    result["cushion_status"] = "CUSTOM_OR_MANUAL"
    result["cushion_label"] = "按模板自定义口径人工核验"
    result["explanation"] = (
        f"估值锚模式为 {anchor.mode!r}，引擎不套用主业 PE 公式，请按模板口径人工核验。"
    )
    return result


def _dividend_yield_cushion(
    anchor: ValuationAnchorSpec,
    metrics: Mapping[str, float | None],
    result: dict[str, Any],
) -> dict[str, Any]:
    yield_pct = metrics.get("dividend_yield_pct")
    if yield_pct is None:
        return _manual_valuation_fallback(anchor, result)
    if yield_pct <= 0.0:
        result["cushion_status"] = "DIVIDEND_YIELD_NON_POSITIVE"
        result["cushion_label"] = "无股息或股息率非正"
        result["explanation"] = "股息率不为正，股息率安全垫不适用；请人工核查分红政策与盈利质量。"
        return result
    safe = anchor.safe_dividend_yield_pct or DEFAULT_DIVIDEND_YIELD_SAFE_PCT
    moderate = anchor.moderate_dividend_yield_pct or DEFAULT_DIVIDEND_YIELD_MODERATE_PCT
    treasury = metrics.get("treasury_10y_pct")
    spread: float | None = None
    if treasury is not None and treasury > 0.0:
        spread = round(yield_pct - treasury, 2)
    if yield_pct >= safe:
        status, label = "SAFETY_CUSHION_STRONG", "股息率安全垫较厚"
    elif yield_pct >= moderate:
        status, label = "MODERATE_CUSHION", "股息率安全垫一般"
    else:
        status, label = "THIN_CUSHION", "股息率安全垫偏薄"
    explanation = f"股息率 {yield_pct:g}% 对照模板阈值（安全线 {safe:g}%、中性线 {moderate:g}%）："
    if status == "SAFETY_CUSHION_STRONG":
        explanation += "股息率安全垫较厚，仍需结合自由现金流分红覆盖率核验可持续性。"
    elif status == "MODERATE_CUSHION":
        explanation += "股息率安全垫一般，需结合自由现金流覆盖率与资本开支压力核验。"
    else:
        explanation += "股息率安全垫偏薄，需警惕周期高点假高股息陷阱。"
    if spread is not None:
        if spread >= DEFAULT_SPREAD_SAFE_PCT:
            spread_assessment = "利差较厚"
        elif spread >= DEFAULT_SPREAD_MODERATE_PCT:
            spread_assessment = "利差一般"
        else:
            spread_assessment = "利差偏薄"
        explanation += f"相对 10Y 国债利差为 {spread:g} 个百分点（{spread_assessment}）。"
        if spread < 0.0:
            status, label = "THIN_CUSHION", "股息率低于 10Y 国债，安全垫不足"
            explanation += "股息率低于 10Y 国债收益率，安全垫下调为偏薄。"
    result["cushion_status"] = status
    result["cushion_label"] = label
    result["explanation"] = explanation
    return result


def _pb_roe_cushion(
    anchor: ValuationAnchorSpec,
    metrics: Mapping[str, float | None],
    result: dict[str, Any],
) -> dict[str, Any]:
    pb = metrics.get("pb")
    roe_pct = metrics.get("roe_pct")
    if pb is None or roe_pct is None:
        return _manual_valuation_fallback(anchor, result)
    if pb <= 0.0:
        result["cushion_status"] = "PB_NON_POSITIVE"
        result["cushion_label"] = "市净率非正"
        result["explanation"] = "市净率不为正，PB-ROE 估值锚不适用；请人工核查净资产与资产质量。"
        return result
    if roe_pct <= 0.0:
        result["cushion_status"] = "ROE_NON_POSITIVE"
        result["cushion_label"] = "ROE 非正，PB-ROE 锚不适用"
        result["explanation"] = "ROE 不为正，PB-ROE 估值锚不适用；请人工核查盈利能力与资产减值。"
        return result
    safe = anchor.safe_pe_max if anchor.safe_pe_max is not None else DEFAULT_PB_ROE_SAFE_PE
    moderate = (
        anchor.moderate_pe_max
        if anchor.moderate_pe_max is not None
        else max(DEFAULT_PB_ROE_MODERATE_PE, safe)
    )
    implied = round(pb / (roe_pct / 100.0), 2)
    if implied <= safe:
        status, label = "SAFETY_CUSHION_STRONG", "PB-ROE 匹配安全垫较厚"
    elif implied <= moderate:
        status, label = "MODERATE_PREMIUM", "PB-ROE 匹配温和溢价"
    else:
        status, label = "HIGH_PREMIUM_RISK", "PB-ROE 匹配高溢价风险"
    explanation = (
        f"市净率 {pb:g} 倍除以 ROE {roe_pct:g}% 推算的匹配 PE 为 {implied:g} 倍，"
        f"对照模板阈值（安全线 {safe:g} 倍、中性线 {moderate:g} 倍）："
    )
    if status == "SAFETY_CUSHION_STRONG":
        explanation += "PB-ROE 匹配安全垫较厚，仍需结合资产质量与盈利可持续性核验。"
    elif status == "MODERATE_PREMIUM":
        explanation += "PB-ROE 匹配存在温和溢价，需结合 ROE 稳定性与风控质量核验。"
    else:
        explanation += "PB-ROE 匹配溢价偏高，需警惕业绩波动下的估值收缩风险。"
    result["cushion_status"] = status
    result["cushion_label"] = label
    result["explanation"] = explanation
    return result


def _peg_cushion(
    anchor: ValuationAnchorSpec,
    metrics: Mapping[str, float | None],
    result: dict[str, Any],
) -> dict[str, Any]:
    peg = metrics.get("peg")
    pe = metrics.get("pe")
    growth_pct = metrics.get("net_profit_growth_pct")
    computed_from_inputs = False
    if peg is None and pe is not None and growth_pct is not None and pe > 0.0 and growth_pct > 0.0:
        peg = round(pe / growth_pct, 2)
        computed_from_inputs = True
    if peg is None:
        return _manual_valuation_fallback(anchor, result)
    if peg <= 0.0:
        result["cushion_status"] = "PEG_NOT_APPLICABLE"
        result["cushion_label"] = "PEG 不适用（盈利为负或负增长）"
        result["explanation"] = "PEG 不为正，通常对应盈利为负或净利负增长，请人工核查盈利质量。"
        return result
    safe = anchor.safe_peg_max if anchor.safe_peg_max is not None else DEFAULT_PEG_SAFE_MAX
    moderate = (
        anchor.moderate_peg_max
        if anchor.moderate_peg_max is not None
        else max(DEFAULT_PEG_MODERATE_MAX, safe)
    )
    if peg <= safe:
        status, label = "SAFETY_CUSHION_STRONG", "PEG 估值安全垫较厚"
    elif peg <= moderate:
        status, label = "MODERATE_PREMIUM", "PEG 估值温和溢价"
    else:
        status, label = "HIGH_PREMIUM_RISK", "PEG 高溢价风险"
    if computed_from_inputs:
        assert pe is not None and growth_pct is not None
        source_text = f"PEG 为 {peg:g}（由 PE {pe:g} 倍除以净利增速 {growth_pct:g}% 推算）"
    else:
        source_text = f"PEG 为 {peg:g}"
    explanation = f"{source_text}，对照模板阈值（安全线 {safe:g}、中性线 {moderate:g}）："
    if status == "SAFETY_CUSHION_STRONG":
        explanation += "PEG 估值安全垫较厚，仍需结合净利增速质量与毛利安全垫核验。"
    elif status == "MODERATE_PREMIUM":
        explanation += "PEG 估值存在温和溢价，需结合净利增速可持续性与毛利安全垫核验。"
    else:
        explanation += "PEG 估值溢价偏高，需警惕增速放缓与估值收缩的双重压力。"
    result["cushion_status"] = status
    result["cushion_label"] = label
    result["explanation"] = explanation
    return result


def _valuation_cushion(
    rubric: RubricPack,
    market_cap_yi: float | None,
    core_business_net_profit_yi: float | None,
    metrics: Mapping[str, float | None] | None = None,
) -> dict[str, Any]:
    anchor = rubric.valuation_anchor
    result: dict[str, Any] = {
        "mode": anchor.mode,
        "implied_pe": None,
        "safe_pe_max": anchor.safe_pe_max,
        "moderate_pe_max": anchor.moderate_pe_max,
        "cushion_status": "UNKNOWN",
        "cushion_label": "未核查",
        "explanation": "",
    }
    resolved_metrics: Mapping[str, float | None] = metrics if metrics is not None else {}
    if anchor.mode == "dividend_yield":
        return _dividend_yield_cushion(anchor, resolved_metrics, result)
    if anchor.mode == "pb_roe":
        return _pb_roe_cushion(anchor, resolved_metrics, result)
    if anchor.mode == "peg":
        return _peg_cushion(anchor, resolved_metrics, result)
    if anchor.mode != "core_business_pe":
        result["cushion_status"] = "CUSTOM_OR_MANUAL"
        result["cushion_label"] = "按模板自定义口径人工核验"
        result["explanation"] = (
            f"估值锚模式为 {anchor.mode!r}，引擎不套用主业 PE 公式，请按模板口径人工核验。"
        )
        return result

    if core_business_net_profit_yi is not None and core_business_net_profit_yi <= 0.0:
        result["cushion_status"] = "CORE_LOSS_MAKING"
        result["cushion_label"] = "主业亏损/失血"
        result["explanation"] = "主业净利润不为正，主业 PE 不适用；存在主业失血风险，需人工核查。"
        return result

    if (
        market_cap_yi is None
        or core_business_net_profit_yi is None
        or market_cap_yi <= 0.0
        or core_business_net_profit_yi <= 0.0
    ):
        result["explanation"] = "缺少有效的总市值或主业净利润，无法计算主业 PE，保持 UNKNOWN。"
        return result

    safe_pe_max = anchor.safe_pe_max
    moderate_pe_max = anchor.moderate_pe_max
    assert safe_pe_max is not None and moderate_pe_max is not None
    implied_pe = round(market_cap_yi / core_business_net_profit_yi, 2)
    result["implied_pe"] = implied_pe
    if implied_pe <= safe_pe_max:
        result["cushion_status"] = "SAFETY_CUSHION_STRONG"
        result["cushion_label"] = "主业安全垫较厚"
        result["explanation"] = (
            f"按主业净利润计算的隐含 PE 为 {implied_pe:g} 倍，不高于 "
            f"{safe_pe_max:g} 倍安全上限，主业估值提供较厚安全垫。"
        )
    elif implied_pe <= moderate_pe_max:
        result["cushion_status"] = "MODERATE_PREMIUM"
        result["cushion_label"] = "温和溢价"
        result["explanation"] = (
            f"按主业净利润计算的隐含 PE 为 {implied_pe:g} 倍，介于 "
            f"{safe_pe_max:g} 倍与 {moderate_pe_max:g} 倍之间，存在温和溢价，"
            "需结合主业盈利可持续性核验。"
        )
    else:
        result["cushion_status"] = "HIGH_PREMIUM_RISK"
        result["cushion_label"] = "高溢价风险"
        result["explanation"] = (
            f"按主业净利润计算的隐含 PE 为 {implied_pe:g} 倍，高于 "
            f"{moderate_pe_max:g} 倍高溢价阈值，主业估值安全垫偏薄。"
        )
    return result


def _sop_bucket(
    *,
    high_risk_veto: bool,
    final_rating: str,
    normalized_score: float | None,
    coverage_ratio: float,
) -> str:
    if high_risk_veto or final_rating == "C":
        return "AVOID_HIGH_RISK"
    if final_rating == "UNSCORED":
        return "UNSCORED"
    if (
        final_rating in {"S", "A"}
        and normalized_score is not None
        and normalized_score >= 75.0
        and coverage_ratio >= 0.6 - 1e-9
    ):
        return "PRIORITY_CORE"
    return "WATCH_VERIFY"


def evaluate_stock_card(rubric: RubricPack, card: Mapping[str, Any]) -> dict[str, Any]:
    """Evaluate one stock diagnosis card against a validated rubric."""

    if not isinstance(card, Mapping):
        raise ValueError("card must be an object")
    card_map = card
    _validate_card_metadata(rubric, card_map)

    code = _normalise_code(card_map.get("code"))
    name = _optional_text(card_map, "name", "card")
    camp_id = _optional_text(card_map, "camp_id", "card")
    camp_names = {camp.id: camp.name for camp in rubric.camps}
    camp_name = camp_names.get(camp_id, "")

    hard_metrics_raw = card_map.get("hard_metrics", {})
    if hard_metrics_raw is None:
        hard_metrics_raw = {}
    hard_metrics = {
        str(key): value for key, value in _as_mapping(hard_metrics_raw, "card.hard_metrics").items()
    }

    dimension_scores_raw = card_map.get("dimension_scores", {})
    if dimension_scores_raw is None:
        dimension_scores_raw = {}
    dimension_scores = _as_mapping(dimension_scores_raw, "card.dimension_scores")

    (
        dimension_breakdown,
        unknown_dimensions,
        raw_scored_points,
        scored_weight,
    ) = _score_dimension(rubric, card_map, dimension_scores)

    coverage_ratio = round(scored_weight / 100.0, 6)
    normalized_score: float | None = None
    if scored_weight > 0.0:
        normalized_score = round(raw_scored_points / scored_weight * 100.0, 1)
    conservative_score = round(raw_scored_points, 1)

    base_rating = _rating_from_score(rubric, normalized_score)
    rating_confidence = _confidence_from_coverage(scored_weight)

    triggered_raw = _string_list(
        card_map.get("red_flags_triggered", []), "card.red_flags_triggered"
    )
    triggered_ids = list(dict.fromkeys(triggered_raw))
    red_flag_map = {flag.id: flag for flag in rubric.red_flags}
    recognized = [flag_id for flag_id in triggered_ids if flag_id in red_flag_map]
    unknown_red_flags = [flag_id for flag_id in triggered_ids if flag_id not in red_flag_map]
    red_flag_details = [
        {
            "id": red_flag_map[flag_id].id,
            "name": red_flag_map[flag_id].name,
            "severity": red_flag_map[flag_id].severity,
            "description": red_flag_map[flag_id].description,
        }
        for flag_id in recognized
    ]
    veto_c_ids = [
        flag_id for flag_id in recognized if red_flag_map[flag_id].severity == "VETO_CAP_C"
    ]
    veto_a_ids = [
        flag_id for flag_id in recognized if red_flag_map[flag_id].severity == "VETO_CAP_A"
    ]

    high_risk_veto = False
    veto_applied = False
    final_rating = base_rating
    if veto_c_ids:
        high_risk_veto = True
        veto_applied = True
        final_rating = "C"
    elif veto_a_ids:
        high_risk_veto = True
        veto_applied = True
        if base_rating == "S":
            final_rating = "A"

    valuation_metrics = _resolve_valuation_metrics(card_map, hard_metrics)
    valuation_cushion = _valuation_cushion(
        rubric,
        _optional_number(card_map, "market_cap_yi", "card"),
        _optional_number(card_map, "core_business_net_profit_yi", "card"),
        valuation_metrics,
    )
    sop_bucket = _sop_bucket(
        high_risk_veto=high_risk_veto,
        final_rating=final_rating,
        normalized_score=normalized_score,
        coverage_ratio=coverage_ratio,
    )

    is_seed_example_raw = card_map.get("is_seed_example", False)
    if not isinstance(is_seed_example_raw, bool):
        raise ValueError("card.is_seed_example must be a boolean")
    action_stance_raw = card_map.get("action_stance")
    if action_stance_raw is not None and not isinstance(action_stance_raw, str):
        raise ValueError("card.action_stance must be a string or null")
    action_stance = action_stance_raw.strip() if isinstance(action_stance_raw, str) else None

    report: dict[str, Any] = {
        "schema": DIAGNOSIS_REPORT_SCHEMA,
        "status": STATUS_PROPOSED,
        "authority": False,
        "investment_value": INVESTMENT_VALUE_UNKNOWN,
        "calibration_status": CALIBRATION_V1_CANDIDATE,
        "governance": _governance(),
        "rubric_id": rubric.rubric_id,
        "rubric_version": rubric.version,
        "rubric_name": rubric.name,
        "code": code,
        "name": name,
        "camp_id": camp_id,
        "camp_name": camp_name,
        "segment": _optional_text(card_map, "segment", "card"),
        "updated_at": _optional_text(card_map, "updated_at", "card"),
        "hard_metrics": hard_metrics,
        "dimension_breakdown": dimension_breakdown,
        "unknown_dimensions": unknown_dimensions,
        "raw_scored_points": raw_scored_points,
        "scored_weight": scored_weight,
        "coverage_ratio": coverage_ratio,
        "normalized_score": normalized_score,
        "conservative_score": conservative_score,
        "conservative_score_is_lower_bound": True,
        "conservative_score_note": (
            "保守下界仅汇总已核查维度实得分，用于下界参考；不代表未核查维度为 0 分。"
        ),
        "base_rating": base_rating,
        "final_rating": final_rating,
        "rating_confidence": rating_confidence,
        "triggered_red_flags": recognized,
        "unknown_red_flags": unknown_red_flags,
        "red_flag_details": red_flag_details,
        "high_risk_veto": high_risk_veto,
        "veto_applied": veto_applied,
        "veto_reasons": [*veto_c_ids, *veto_a_ids],
        "valuation_cushion": valuation_cushion,
        "sop_bucket": sop_bucket,
        "sop_bucket_label": SOP_BUCKET_LABELS[sop_bucket],
        "catalysts": _string_list(card_map.get("catalysts", []), "card.catalysts"),
        "risks": _string_list(card_map.get("risks", []), "card.risks"),
        "action_stance": action_stance,
        "is_seed_example": is_seed_example_raw,
        "verification_status": _optional_text(card_map, "verification_status", "card"),
        "source_note": _optional_text(card_map, "source_note", "card"),
    }
    return report


def _board_sort_key(evaluation: Mapping[str, Any]) -> tuple[int, float, float, str]:
    normalized = evaluation.get("normalized_score")
    normalized_value = float(normalized) if isinstance(normalized, (int, float)) else -1.0
    coverage = evaluation.get("coverage_ratio")
    coverage_value = float(coverage) if isinstance(coverage, (int, float)) else 0.0
    code = evaluation.get("code")
    code_value = code if isinstance(code, str) else ""
    return (
        1 if bool(evaluation.get("high_risk_veto")) else 0,
        -normalized_value,
        -coverage_value,
        code_value,
    )


def evaluate_theme_board(
    rubric: RubricPack,
    cards: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Evaluate and sort all cards, returning camp/rating/SOP distributions."""

    evaluations = [evaluate_stock_card(rubric, card) for card in cards]
    evaluations.sort(key=_board_sort_key)

    by_camp: dict[str, int] = {camp.id: 0 for camp in rubric.camps}
    by_rating: dict[str, int] = {"S": 0, "A": 0, "C": 0, "UNSCORED": 0}
    by_sop_bucket: dict[str, int] = {
        "PRIORITY_CORE": 0,
        "WATCH_VERIFY": 0,
        "AVOID_HIGH_RISK": 0,
        "UNSCORED": 0,
    }
    for evaluation in evaluations:
        camp_id = cast(str, evaluation["camp_id"]) or "UNASSIGNED"
        by_camp[camp_id] = by_camp.get(camp_id, 0) + 1
        rating = cast(str, evaluation["final_rating"])
        by_rating[rating] = by_rating.get(rating, 0) + 1
        sop_bucket = cast(str, evaluation["sop_bucket"])
        by_sop_bucket[sop_bucket] = by_sop_bucket.get(sop_bucket, 0) + 1

    return {
        "schema": DIAGNOSIS_REPORT_SCHEMA,
        "status": STATUS_PROPOSED,
        "authority": False,
        "investment_value": INVESTMENT_VALUE_UNKNOWN,
        "calibration_status": CALIBRATION_V1_CANDIDATE,
        "governance": _governance(),
        "rubric_id": rubric.rubric_id,
        "rubric_name": rubric.name,
        "rubric_version": rubric.version,
        "total_cards": len(evaluations),
        "cards": evaluations,
        "distribution": {
            "by_camp": by_camp,
            "by_rating": by_rating,
            "by_sop_bucket": by_sop_bucket,
        },
    }


def _format_number(value: Any) -> str:
    if value is None:
        return UNKNOWN
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return f"{float(value):g}"
    return str(value)


def _format_metric_value(value: Any) -> str:
    if value is None:
        return "UNKNOWN（未核查）"
    if isinstance(value, (Mapping, list, tuple)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def export_card_markdown(
    rubric: RubricPack,
    card: Mapping[str, Any],
    evaluation: Mapping[str, Any] | None = None,
) -> str:
    """Render a governance-marked Markdown diagnosis card."""

    report = evaluate_stock_card(rubric, card) if evaluation is None else evaluation
    code = cast(str, report["code"])
    name = cast(str, report["name"]) or "UNKNOWN"
    camp_id = cast(str, report["camp_id"])
    segment = cast(str, report["segment"]) or "UNKNOWN"
    updated_at = cast(str, report["updated_at"]) or UNKNOWN
    hard_metrics = cast(Mapping[str, Any], report["hard_metrics"])
    valuation = cast(Mapping[str, Any], report["valuation_cushion"])
    breakdown = cast(list[Mapping[str, Any]], report["dimension_breakdown"])
    red_flag_details = cast(list[Mapping[str, Any]], report["red_flag_details"])
    unknown_red_flags = cast(list[str], report["unknown_red_flags"])
    catalysts = cast(list[str], report["catalysts"])
    risks = cast(list[str], report["risks"])

    lines: list[str] = [
        "> **PROPOSED / 未校准候选**｜status=PROPOSED｜authority=false｜"
        "investment_value=UNKNOWN｜calibration_status=V1_CANDIDATE_UNCALIBRATED",
        "> 本卡片仅用于研究核验，不构成投资建议或交易指令。",
        "",
        f"### 个股诊断卡片：{name} / {code}",
        "",
        f"- **更新日期**：{updated_at}",
    ]

    camp_boxes = [
        f"{'[x]' if camp.id == camp_id else '[ ]'} {camp.name}（{camp.id}）"
        for camp in rubric.camps
    ]
    camp_text = "  ".join(camp_boxes) if camp_boxes else "UNKNOWN（模板未定义阵营）"
    lines.extend(
        [
            f"- **所属阵营**：{camp_text}",
            f"- **核心环节**：{segment}",
            f"- **模板版本**：{rubric.rubric_id} v{rubric.version}",
            "",
            "#### 1. 核心硬指标核查",
        ]
    )

    defined_keys: set[str] = set()
    for field in rubric.hard_metric_fields:
        defined_keys.add(field.key)
        value = hard_metrics.get(field.key)
        rendered = _format_metric_value(value)
        suffix = f"（{field.unit}）" if field.unit else ""
        hint = f"；核验提示：{field.verification_hint}" if field.verification_hint else ""
        lines.append(f"- **{field.label}**（`{field.key}`）{suffix}：{rendered}{hint}")
    extra_keys = sorted(key for key in hard_metrics if key not in defined_keys)
    for key in extra_keys:
        lines.append(f"- **{key}**：{_format_metric_value(hard_metrics[key])}")
    if not rubric.hard_metric_fields and not extra_keys:
        lines.append("- **硬指标**：UNKNOWN（模板未定义硬指标字段）")

    if valuation.get("implied_pe") is not None:
        safety_line = (
            f"- **主业安全垫**：总市值 {_format_number(card.get('market_cap_yi'))} 亿元 ÷ "
            f"主业净利润 {_format_number(card.get('core_business_net_profit_yi'))} 亿元 = "
            f"{_format_number(valuation.get('implied_pe'))} 倍；"
            f"{valuation.get('cushion_label')}（{valuation.get('cushion_status')}）。"
            f"{valuation.get('explanation')}"
        )
    else:
        safety_line = (
            f"- **主业安全垫**：{valuation.get('cushion_label')}"
            f"（{valuation.get('cushion_status')}）。{valuation.get('explanation')}"
        )
    lines.extend([safety_line, "", f"#### 2. 分维度打分（{len(breakdown)} 维）"])
    for item in breakdown:
        weight = float(item["weight"])
        if item["status"] == UNKNOWN:
            dimension_line = (
                f"- {item['name']}（{weight:g}%）：UNKNOWN / {weight:g}（未核查，不折算为 0 分）"
            )
        else:
            score = float(item["score"])
            dimension_line = (
                f"- {item['name']}（{weight:g}%）：{score:g} / {weight:g}"
                f"（权重达成 {item['pct_of_weight']:g}%，已核查，"
                f"证据 {item['evidence_count']} 条）"
            )
        note = cast(str, item.get("note", ""))
        if note:
            dimension_line = f"{dimension_line}；备注：{note}"
        lines.append(dimension_line)

    normalized = report.get("normalized_score")
    lines.extend(
        [
            (
                f"- **原始实得分**：{_format_number(report.get('raw_scored_points'))} / "
                f"{_format_number(report.get('scored_weight'))}"
                f"（覆盖率 {float(report.get('coverage_ratio', 0.0)) * 100.0:.1f}%）"
            ),
            (
                f"- **归一化得分**：{_format_number(normalized)} / 100"
                f"（基础评级：{report.get('base_rating')}；"
                f"最终评级：{report.get('final_rating')}；"
                f"置信度：{report.get('rating_confidence')}）"
            ),
            (
                f"- **保守下界**：{_format_number(report.get('conservative_score'))} / 100"
                "（仅汇总已核查项，为下界参考；不代表未知项为 0 分）"
            ),
            "",
            "#### 3. 红旗告警",
        ]
    )
    if report.get("high_risk_veto"):
        veto_reasons = report.get("veto_reasons")
        veto_reason_text = (
            ", ".join(str(item) for item in veto_reasons) if isinstance(veto_reasons, list) else ""
        )
        lines.append(
            f"- **否决状态**：已触发高危否决，最终评级为 "
            f"{report.get('final_rating')}（原因：{veto_reason_text}）。"
        )
    else:
        lines.append("- **否决状态**：未触发模板否决项（不代表无风险）。")
    for detail in red_flag_details:
        lines.append(
            f"- **触发**：{detail['name']}（`{detail['id']}`，{detail['severity']}）"
            f"——{detail['description']}"
        )
    for unknown_id in unknown_red_flags:
        lines.append(f"- **未识别红旗**：`{unknown_id}`（模板未定义，需人工确认）")
    if not red_flag_details and not unknown_red_flags:
        lines.append("- 未触发模板红旗。")

    catalyst_text = "；".join(catalysts) if catalysts else "未提供（UNKNOWN）"
    risk_text = "；".join(risks) if risks else "未提供（UNKNOWN）"
    action_stance = report.get("action_stance")
    action_text = (
        action_stance
        if isinstance(action_stance, str) and action_stance
        else ("待人工确认（引擎不生成投资指令）")
    )
    lines.extend(
        [
            "",
            "#### 4. 关键催化与风险点",
            f"- **核心催化**：{catalyst_text}",
            f"- **最大风险**：{risk_text}",
            "",
            "#### 5. 操作结论",
            (f"- **SOP 分组**：{report.get('sop_bucket')}（{report.get('sop_bucket_label')}）"),
            f"- **当前操作结论**：{action_text}",
        ]
    )
    if report.get("is_seed_example"):
        lines.append(
            f"- **示范初稿状态**：{report.get('verification_status') or UNKNOWN}；"
            f"{report.get('source_note') or '请以官方来源逐条核验'}"
        )
    lines.extend(
        [
            "- **治理边界**：PROPOSED / 未校准候选；authority=false；"
            "investment_value=UNKNOWN；formal_proof=false。",
            "",
        ]
    )
    return "\n".join(lines)


__all__ = [
    "SOP_BUCKET_LABELS",
    "evaluate_stock_card",
    "evaluate_theme_board",
    "export_card_markdown",
]
