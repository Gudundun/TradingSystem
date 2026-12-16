"""Adapter from thematic diagnosis cards to the real thesis-audit engine.

All evidence, claim, edge, and evidence-request objects come from
``trading_system.research_audit.thesis_audit_engine``.  The adapter performs no
network or database access and never reads the wall clock: when ``as_of_date``
is omitted, PIT checking is explicitly marked as not applied.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime
from typing import Any, cast

from trading_system.research_audit.thesis_audit_engine import (
    ArgumentGraph,
    Claim,
    Edge,
    EdgeType,
    EvidenceRef,
    EvidenceRequest,
    NodeType,
    Ordinal,
    Polarity,
    Precision,
    audit_graph,
)
from trading_system.thematic_research.engine import UNKNOWN, evaluate_stock_card
from trading_system.thematic_research.rubric import (
    CALIBRATION_V1_CANDIDATE,
    DIAGNOSIS_REPORT_SCHEMA,
    INVESTMENT_VALUE_UNKNOWN,
    STATUS_PROPOSED,
    RedFlagDef,
    RubricPack,
)

_OFFICIAL_SOURCE_FAMILIES = frozenset(
    {
        "cninfo_announcement",
        "company_announcement",
        "exchange_announcement",
        "regulatory_filing",
        "official_filing",
        "financial_report",
        "annual_report",
        "semiannual_report",
        "quarterly_report",
        "prospectus",
        "sec_filing",
    }
)
_KNOWN_SOURCE_FAMILIES = _OFFICIAL_SOURCE_FAMILIES | frozenset(
    {"interactive_qa", "manual_note", "research_note", "media", "unknown"}
)
_DATE_ONLY_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _governance() -> dict[str, Any]:
    return {
        "schema": DIAGNOSIS_REPORT_SCHEMA,
        "status": STATUS_PROPOSED,
        "authority": False,
        "investment_value": INVESTMENT_VALUE_UNKNOWN,
        "calibration_status": CALIBRATION_V1_CANDIDATE,
        "formal_proof": False,
    }


def _governance_top_level() -> dict[str, Any]:
    return {
        "schema": DIAGNOSIS_REPORT_SCHEMA,
        "status": STATUS_PROPOSED,
        "authority": False,
        "investment_value": INVESTMENT_VALUE_UNKNOWN,
        "calibration_status": CALIBRATION_V1_CANDIDATE,
        "formal_proof": False,
    }


def _optional_text(raw: Mapping[str, Any], key: str, path: str) -> str:
    value = raw.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{path}.{key} must be a string or null")
    return value.strip()


def _first_text(
    raw: Mapping[str, Any],
    keys: Sequence[str],
    path: str,
    *,
    allow_non_string_scalar: bool = False,
) -> str:
    for key in keys:
        value = raw.get(key)
        if value is None:
            continue
        if isinstance(value, str):
            stripped = value.strip()
            if stripped:
                return stripped
            continue
        if allow_non_string_scalar and not isinstance(value, (Mapping, list, tuple)):
            return str(value)
        raise ValueError(f"{path}.{key} must be a string")
    return ""


def _parse_precision(value: Any, default: Precision, path: str) -> Precision:
    if value is None:
        return default
    if isinstance(value, Precision):
        return value
    if not isinstance(value, str):
        raise ValueError(f"{path}.precision must be a string")
    normalized = value.strip().upper()
    if normalized in {"TIMESTAMP", "DATETIME"}:
        return Precision.SECOND
    try:
        return Precision(normalized)
    except ValueError as exc:
        raise ValueError(f"{path}.precision has unsupported value {value!r}") from exc


def _parse_disclosed_at(
    value: Any,
    path: str,
) -> tuple[datetime | date | None, Precision]:
    if value is None:
        return None, Precision.UNKNOWN
    if isinstance(value, datetime):
        return value, Precision.SECOND
    if isinstance(value, date):
        return value, Precision.DATE
    if not isinstance(value, str):
        raise ValueError(f"{path}.disclosed_at must be a date/timestamp string or null")
    text = value.strip()
    if not text:
        return None, Precision.UNKNOWN
    if _DATE_ONLY_PATTERN.fullmatch(text):
        try:
            return date.fromisoformat(text), Precision.DATE
        except ValueError as exc:
            raise ValueError(f"{path}.disclosed_at is not a valid date: {value!r}") from exc
    timestamp_text = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(timestamp_text)
    except ValueError as exc:
        raise ValueError(
            f"{path}.disclosed_at must be an ISO date or timestamp: {value!r}"
        ) from exc
    return parsed, Precision.SECOND


def _build_evidence_ref(
    raw_value: Any,
    *,
    dimension_id: str,
    index: int,
) -> EvidenceRef:
    path = f"card.dimension_scores.{dimension_id}.evidence_refs[{index}]"
    if not isinstance(raw_value, Mapping):
        raise ValueError(f"{path} must be an object")
    raw = cast(Mapping[str, Any], raw_value)
    ref_id = _first_text(
        raw,
        ("ref_id", "id"),
        path,
        allow_non_string_scalar=True,
    )
    if not ref_id:
        ref_id = f"{dimension_id}:ev:{index + 1}"

    source_id = _first_text(
        raw,
        ("source_id", "source", "url"),
        path,
        allow_non_string_scalar=False,
    ) or ref_id
    raw_family = _first_text(raw, ("source_family", "family", "source_type"), path)
    source_family = raw_family
    if not source_family:
        source_hint = _first_text(raw, ("source",), path)
        if source_hint.casefold() in _KNOWN_SOURCE_FAMILIES:
            source_family = source_hint
        else:
            source_family = "unknown"

    disclosed_value = raw.get("disclosed_at")
    if disclosed_value is None:
        disclosed_value = raw.get("date")
    disclosed_at, default_precision = _parse_disclosed_at(disclosed_value, path)
    precision = _parse_precision(raw.get("precision"), default_precision, path)
    fact_kind = _optional_text(raw, "fact_kind", path) or "UNKNOWN"
    quoted_location = (
        _optional_text(raw, "quoted_location", path)
        or _optional_text(raw, "location", path)
    )
    content = (
        _optional_text(raw, "content", path)
        or _optional_text(raw, "summary", path)
        or _optional_text(raw, "note", path)
    )

    return EvidenceRef(
        ref_id=ref_id,
        source_id=source_id,
        source_family=source_family,
        disclosed_at=disclosed_at,
        precision=precision,
        fact_kind=fact_kind,
        quoted_location=quoted_location,
        content=content,
    )


def _is_official_family(source_family: str) -> bool:
    return source_family.casefold() in _OFFICIAL_SOURCE_FAMILIES


def _weak_source_warning(
    dimension_id: str,
    refs: Sequence[EvidenceRef],
) -> dict[str, Any] | None:
    if not refs:
        return None
    families = [ref.source_family.casefold() for ref in refs]
    unique_families = list(dict.fromkeys(ref.source_family for ref in refs))
    if all(family == "interactive_qa" for family in families):
        return {
            "dimension_id": dimension_id,
            "code": "INTERACTIVE_QA_ONLY",
            "source_families": unique_families,
            "message": (
                "该维度证据全部来自互动易（interactive_qa），属于单一弱来源；"
                "需补充 CNINFO 公告或定期报告等独立官方证据。"
            ),
        }
    if len(refs) == 1 and families[0] not in _OFFICIAL_SOURCE_FAMILIES:
        return {
            "dimension_id": dimension_id,
            "code": "SINGLE_WEAK_SOURCE",
            "source_families": unique_families,
            "message": (
                "该维度仅有 1 条非官方/口头来源"
                f"（{refs[0].source_family}），不足以单独支撑高分断言。"
            ),
        }
    if all(family not in _OFFICIAL_SOURCE_FAMILIES for family in families):
        return {
            "dimension_id": dimension_id,
            "code": "NO_OFFICIAL_SOURCE",
            "source_families": unique_families,
            "message": "该维度尚无可核验的 CNINFO 公告、定期报告或其他官方文件。",
        }
    return None


def audit_diagnosis_card(
    rubric: RubricPack,
    card: Mapping[str, Any],
    *,
    as_of_date: date | None = None,
) -> dict[str, Any]:
    """Audit a diagnosis card through the real argument-graph audit engine."""

    evaluation = evaluate_stock_card(rubric, card)
    code = cast(str, evaluation["code"])
    name = cast(str, evaluation["name"]) or code
    dimension_map = {dimension.id: dimension for dimension in rubric.dimensions}
    mean_weight = math.fsum(dimension.weight for dimension in rubric.dimensions) / len(
        rubric.dimensions
    )

    evidence_by_id: dict[str, EvidenceRef] = {}
    claims: list[Claim] = []
    evidence_requests: list[EvidenceRequest] = []
    dim_evidence_ids: dict[str, list[str]] = {}
    dim_evidence_objects: dict[str, list[EvidenceRef]] = {}
    high_claims: dict[str, str] = {}
    high_dimension_ids: list[str] = []
    weak_source_warnings: list[dict[str, Any]] = []
    disambiguator = 0

    def register_evidence(ref: EvidenceRef) -> str:
        nonlocal disambiguator
        existing = evidence_by_id.get(ref.ref_id)
        if existing is None:
            evidence_by_id[ref.ref_id] = ref
            return ref.ref_id
        if existing == ref:
            return ref.ref_id
        while True:
            disambiguator += 1
            candidate_id = f"{ref.ref_id}#{disambiguator}"
            if candidate_id not in evidence_by_id:
                disambiguated = replace(ref, ref_id=candidate_id)
                evidence_by_id[candidate_id] = disambiguated
                return candidate_id

    breakdown = cast(list[Mapping[str, Any]], evaluation["dimension_breakdown"])
    for item in breakdown:
        dimension_id = cast(str, item["dimension_id"])
        dimension = dimension_map[dimension_id]
        raw_refs = item.get("evidence_refs", [])
        ref_ids: list[str] = []
        ref_objects: list[EvidenceRef] = []
        if isinstance(raw_refs, Sequence) and not isinstance(raw_refs, (str, bytes)):
            for index, raw_ref in enumerate(raw_refs):
                ref = _build_evidence_ref(
                    raw_ref,
                    dimension_id=dimension_id,
                    index=index,
                )
                registered_id = register_evidence(ref)
                ref_ids.append(registered_id)
                ref_objects.append(evidence_by_id[registered_id])
        dim_evidence_ids[dimension_id] = list(dict.fromkeys(ref_ids))
        dim_evidence_objects[dimension_id] = ref_objects

        warning = _weak_source_warning(dimension_id, ref_objects)
        if warning is not None:
            weak_source_warnings.append(warning)

        if item["status"] == UNKNOWN:
            impact = (
                Ordinal.HIGH if dimension.weight >= mean_weight - 1e-9 else Ordinal.MEDIUM
            )
            evidence_requests.append(
                EvidenceRequest(
                    request_id=f"unknown_dimension:{dimension_id}",
                    question=(
                        f"请核验维度「{dimension.name}」并补充可时点定位的官方证据："
                        f"{dimension.description or dimension.name}？"
                    ),
                    target_claim_ids=("thesis_affirmative",),
                    impact=impact,
                    cost=Ordinal.MEDIUM,
                    rationale=(
                        f"该维度权重 {dimension.weight:g}%，当前状态为 UNKNOWN，"
                        "未计入评分。"
                    ),
                )
            )
            continue

        score_rate = float(item["pct_of_weight"])
        if score_rate < 70.0:
            continue

        claim_id = f"dim:{dimension_id}"
        high_claims[dimension_id] = claim_id
        high_dimension_ids.append(dimension_id)
        claims.append(
            Claim(
                claim_id=claim_id,
                node_type=NodeType.FACT,
                statement=(
                    f"{dimension.name} 维度得分 {float(item['score']):g}/"
                    f"{dimension.weight:g}（得分率 {score_rate:g}%）。"
                ),
                polarity=Polarity.AFFIRM,
                evidence_refs=tuple(dim_evidence_ids[dimension_id]),
                note=cast(str, item.get("note", "")),
            )
        )
        if not ref_ids:
            impact = (
                Ordinal.HIGH if dimension.weight >= mean_weight - 1e-9 else Ordinal.MEDIUM
            )
            evidence_requests.append(
                EvidenceRequest(
                    request_id=f"evidence_for:{dimension_id}",
                    question=(
                        f"请为高分维度「{dimension.name}」补充可时点定位的官方证据"
                        f"（当前得分率 {score_rate:g}%）。"
                    ),
                    target_claim_ids=(claim_id,),
                    impact=impact,
                    cost=Ordinal.LOW,
                    rationale=(
                        "高分断言缺少 EvidenceRef，需避免 UNSUPPORTED_ASSERTION。"
                    ),
                )
            )
        elif warning is not None:
            impact = (
                Ordinal.HIGH if dimension.weight >= mean_weight - 1e-9 else Ordinal.MEDIUM
            )
            evidence_requests.append(
                EvidenceRequest(
                    request_id=f"official_corroboration:{dimension_id}",
                    question=(
                        f"请为维度「{dimension.name}」补充独立官方来源"
                        "（CNINFO 公告、定期报告或其他监管文件）。"
                    ),
                    target_claim_ids=(claim_id,),
                    impact=impact,
                    cost=Ordinal.MEDIUM,
                    rationale="现有证据属于单一弱来源，需官方文件交叉核验。",
                )
            )

    high_weight_dependencies = tuple(
        high_claims[dimension_id]
        for dimension_id in high_dimension_ids
        if dimension_map[dimension_id].weight >= mean_weight - 1e-9
    )
    thesis_claim = Claim(
        claim_id="thesis_affirmative",
        node_type=NodeType.INFERENCE,
        statement=(
            f"个股诊断卡片 {name}（{code}）的肯定论点仅由模板高分维度支撑，"
            "不构成正式证明或投资建议。"
        ),
        polarity=Polarity.AFFIRM,
        required_depends=high_weight_dependencies,
    )
    claims.append(thesis_claim)

    edges: list[Edge] = [
        Edge(
            src=claim_id,
            dst="thesis_affirmative",
            kind=EdgeType.DEPENDS,
            required=True,
            note="顶层论点依赖高权重高分维度",
        )
        for claim_id in high_weight_dependencies
    ]

    red_flag_map: dict[str, RedFlagDef] = {flag.id: flag for flag in rubric.red_flags}
    triggered_red_flags = cast(list[str], evaluation["triggered_red_flags"])
    for flag_id in triggered_red_flags:
        flag = red_flag_map[flag_id]
        flag_claim_id = f"red_flag:{flag.id}"
        claims.append(
            Claim(
                claim_id=flag_claim_id,
                node_type=NodeType.ASSUMPTION,
                statement=(
                    f"已触发红旗「{flag.name}」（{flag.severity}）："
                    f"{flag.description}；仍需人工复核。"
                ),
                polarity=Polarity.AFFIRM,
                note=(
                    "Card-declared red flag is treated as an active risk premise "
                    "for the audit, not as proven fact."
                ),
            )
        )
        edges.append(
            Edge(
                src=flag_claim_id,
                dst="thesis_affirmative",
                kind=EdgeType.ATTACK,
                required=True,
                note=f"红旗攻击顶层肯定论点：{flag.id}",
            )
        )

    seed_pending = bool(
        evaluation["is_seed_example"]
        and evaluation["verification_status"] == "SEED_EXAMPLE_NEEDS_VERIFY"
    )
    if seed_pending:
        evidence_requests.append(
            EvidenceRequest(
                request_id="seed_example_verification",
                question=(
                    "该卡片仍为示范初稿，请结合 CNINFO 官方公告逐条核验硬指标、"
                    "维度评分与红旗状态，并更新 verification_status。"
                ),
                target_claim_ids=("thesis_affirmative",),
                impact=Ordinal.HIGH,
                cost=Ordinal.MEDIUM,
                rationale=cast(str, evaluation["source_note"])
                or "示范卡片尚未核验。",
            )
        )

    cutoff: date = as_of_date if as_of_date is not None else date.max
    graph = ArgumentGraph(
        claims=tuple(claims),
        evidence=tuple(
            evidence_by_id[ref_id] for ref_id in sorted(evidence_by_id)
        ),
        edges=tuple(edges),
        evidence_requests=tuple(evidence_requests),
    )
    audit = audit_graph(graph, cutoff=cutoff)
    payload = audit.to_dict()
    statuses = cast(Mapping[str, str], payload["statuses"])
    metrics = cast(Mapping[str, Any], payload["metrics"])
    fact_refs = cast(list[Mapping[str, Any]], payload["fact_refs"])

    pit_state_by_ref: dict[str, str] = {}
    pit_warnings: list[dict[str, Any]] = []
    for fact_ref in fact_refs:
        ref_id = cast(str, fact_ref["ref_id"])
        state = cast(str, fact_ref["pit_state"])
        pit_state_by_ref[ref_id] = state
        if state != "OK":
            pit_warnings.append(
                {
                    "ref_id": ref_id,
                    "source_family": fact_ref.get("source_family"),
                    "disclosed_at": fact_ref.get("disclosed_at"),
                    "pit_state": state,
                    "pit_detail": fact_ref.get("pit_detail"),
                }
            )

    unsupported_dimensions: list[str] = []
    official_evidence_gaps: list[str] = []
    for dimension_id in high_dimension_ids:
        claim_id = high_claims[dimension_id]
        if statuses.get(claim_id) == "UNSUPPORTED_ASSERTION":
            unsupported_dimensions.append(dimension_id)
        valid_official = False
        for ref_id in dim_evidence_ids.get(dimension_id, []):
            ref_obj = evidence_by_id.get(ref_id)
            if (
                ref_obj is not None
                and _is_official_family(ref_obj.source_family)
                and pit_state_by_ref.get(ref_id) == "OK"
            ):
                valid_official = True
                break
        if not valid_official:
            official_evidence_gaps.append(dimension_id)

    pit_violation_count = int(metrics.get("pit_violation_count") or 0)
    veto_triggered = any(
        red_flag_map[flag_id].severity in {"VETO_CAP_C", "VETO_CAP_A"}
        for flag_id in triggered_red_flags
    )
    unknown_dimensions = cast(list[str], evaluation["unknown_dimensions"])
    thesis_status = statuses.get("thesis_affirmative", "UNKNOWN")

    red_reasons: list[str] = []
    if veto_triggered:
        red_reasons.append("TRIGGERED_RED_FLAG_VETO")
    if pit_violation_count > 0:
        red_reasons.append("PIT_VIOLATION")
    if len(unsupported_dimensions) >= 2:
        red_reasons.append("MULTIPLE_UNSUPPORTED_HIGH_SCORE_DIMENSIONS")

    amber_reasons: list[str] = []
    if len(unsupported_dimensions) == 1:
        amber_reasons.append("ONE_UNSUPPORTED_HIGH_SCORE_DIMENSION")
    if seed_pending:
        amber_reasons.append("SEED_EXAMPLE_NEEDS_VERIFY")
    if unknown_dimensions:
        amber_reasons.append("KEY_DIMENSIONS_UNKNOWN")
    if weak_source_warnings:
        amber_reasons.append("SINGLE_OR_WEAK_SOURCE")
    if pit_warnings:
        amber_reasons.append("PIT_WARNING")
    if official_evidence_gaps:
        amber_reasons.append("OFFICIAL_EVIDENCE_GAP")
    if not high_dimension_ids:
        amber_reasons.append("NO_HIGH_SCORE_DIMENSION")
    if thesis_status != "SUPPORTED":
        amber_reasons.append(f"THESIS_{thesis_status}")

    if red_reasons:
        verdict = "RED"
        verdict_reasons = red_reasons
    elif amber_reasons:
        verdict = "AMBER"
        verdict_reasons = amber_reasons
    else:
        verdict = "GREEN"
        verdict_reasons = ["ALL_HIGH_SCORE_DIMENSIONS_OFFICIALLY_SUPPORTED"]

    verdict_labels = {
        "RED": "红色预警：存在否决项、PIT 违例或多项无证据高分断言",
        "AMBER": "黄色待核验：证据链、覆盖率或来源独立性仍不完整",
        "GREEN": "绿色限定通过：高分维度均有有效官方证据且无 PIT 违例",
    }

    graph_payload = cast(Mapping[str, Any], payload["graph"])
    status_counts: dict[str, int] = {}
    for status_value in statuses.values():
        status_counts[status_value] = status_counts.get(status_value, 0) + 1
    graph_metrics: dict[str, Any] = dict(metrics)
    graph_metrics.update(
        {
            "node_count": graph_payload.get("node_count", 0),
            "edge_count": graph_payload.get("edge_count", 0),
            "attack_edge_count": sum(
                1 for edge in graph.edges if edge.kind == EdgeType.ATTACK
            ),
            "status_counts": status_counts,
        }
    )

    evidence_request_payload = cast(
        list[dict[str, Any]], payload["evidence_requests"]
    )
    single_or_weak_source_warnings = [
        dict(warning) for warning in weak_source_warnings
    ]
    report: dict[str, Any] = {
        **_governance_top_level(),
        "governance": _governance(),
        "rubric_id": rubric.rubric_id,
        "rubric_version": rubric.version,
        "code": code,
        "name": name,
        "as_of_date": as_of_date.isoformat() if as_of_date is not None else None,
        "pit_check": (
            "APPLIED_EXPLICIT_AS_OF_DATE"
            if as_of_date is not None
            else "NOT_APPLIED_NO_AS_OF_DATE"
        ),
        "verdict": verdict,
        "verdict_label": verdict_labels[verdict],
        "verdict_reasons": verdict_reasons,
        "veto_triggered": veto_triggered,
        "seed_pending": seed_pending,
        "unknown_dimensions": unknown_dimensions,
        "unsupported_dimensions": unsupported_dimensions,
        "weak_source_warnings": weak_source_warnings,
        "single_or_weak_source_warnings": single_or_weak_source_warnings,
        "pit_warnings": pit_warnings,
        "official_evidence_gaps": official_evidence_gaps,
        "evidence_requests": evidence_request_payload,
        "top_voi_questions": evidence_request_payload,
        "thesis_dependencies": list(high_weight_dependencies),
        "thesis_status": thesis_status,
        "claim_statuses": dict(statuses),
        "graph_metrics": graph_metrics,
    }
    return report


__all__ = ["audit_diagnosis_card"]
