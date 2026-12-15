"""Mainline Module 3B acceptance tests (ported from IDEA-009 M1 + M2).

All fixtures are built in memory so the suite is fully offline on Ubuntu Linux
CI.  The only filesystem use is pytest's ``tmp_path`` for the missing-upstream
check.

The ported 56 tests cover:

* Argument-graph guardrails: PIT crossing, same-day DATE ambiguity, circular
  support, missing bridge premises, source-family independence, exposure-driven
  apparent contradictions, attacks, metrics, causal taxonomy, ordinal VOI and
  post-hoc attribution isolation.
* Five-stock workbench: deterministic real audits, BYD PDF trace integrity,
  conditional forward scenarios, red-team trap interception with legitimate
  branches intact, cross-stock exposure handling, governance and offline HTML.

Two additional tests cover the Gate 2 research-proposal adapter
``audit_gate2_research_proposal``.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from trading_system.research_audit import thesis_audit_workbench as wb
from trading_system.research_audit.thesis_audit_engine import (
    Alternative,
    ArgumentAudit,
    ArgumentGraph,
    AttributionLabel,
    CausalStrength,
    Claim,
    ClaimStatus,
    Conflict,
    Edge,
    EdgeType,
    EvidenceRef,
    EvidenceRequest,
    NodeType,
    Ordinal,
    Polarity,
    PostHocEvidence,
    Precision,
    attribute_outcome,
    audit_argument,
    audit_graph,
    infer_causal_strength,
)

CUTOFF = datetime(2026, 1, 5, 16, 0)


def ev(
    ref_id: str,
    *,
    family: str = "F1",
    when: datetime | date | None = datetime(2026, 1, 4, 9, 0),
    precision: Precision = Precision.SECOND,
    content: str = "",
) -> EvidenceRef:
    return EvidenceRef(
        ref_id=ref_id,
        source_id=family,
        source_family=family,
        disclosed_at=when,
        precision=precision,
        content=content,
    )


def fact(claim_id: str, refs: tuple[str, ...] = (), **kwargs: Any) -> Claim:
    return Claim(claim_id, NodeType.FACT, claim_id, evidence_refs=refs, **kwargs)


def inference(claim_id: str, deps: tuple[str, ...] = (), **kwargs: Any) -> Claim:
    return Claim(
        claim_id,
        NodeType.INFERENCE,
        claim_id,
        required_depends=deps,
        **kwargs,
    )


def nodes_by_id(audit: ArgumentAudit) -> dict[str, dict[str, Any]]:
    payload = audit.to_dict()
    graph = cast(dict[str, Any], payload["graph"])
    nodes = cast(list[dict[str, Any]], graph["nodes"])
    return {node["claim_id"]: node for node in nodes}


# ---------------------------------------------------------------------------
# Engine: PIT and future evidence
# ---------------------------------------------------------------------------


def test_future_evidence_is_pit_violation_and_blocks_dependent() -> None:
    future = ev("e_future", when=datetime(2026, 1, 6, 9, 0))
    ok = ev("e_ok", when=datetime(2026, 1, 4, 9, 0))
    claims = [
        fact("c_fact_future", ("e_future",)),
        fact("c_fact_ok", ("e_ok",)),
        inference("c_inf_future", ("c_fact_future",)),
        inference("c_inf_ok", ("c_fact_ok",)),
    ]

    audit = audit_argument(claims, [future, ok], CUTOFF)

    assert audit.statuses["c_fact_future"] == ClaimStatus.PIT_VIOLATION.value
    assert audit.statuses["c_inf_future"] == ClaimStatus.PIT_BLOCKED.value
    assert audit.statuses["c_inf_ok"] == ClaimStatus.SUPPORTED.value
    assert "c_inf_future" in audit.to_dict()["denied_affirmative_conclusions"]
    assert audit.metrics["pit_violation_count"] == 1
    assert audit.metrics["pit_blocked_count"] == 1


def test_same_day_date_precision_is_pit_blocked() -> None:
    ambiguous = ev(
        "e_ambiguous",
        when=date(2026, 1, 5),
        precision=Precision.DATE,
    )
    claim = fact("c_ambiguous", ("e_ambiguous",))

    audit = audit_argument([claim], [ambiguous], CUTOFF)

    assert audit.statuses["c_ambiguous"] == ClaimStatus.PIT_BLOCKED.value
    fact_refs = cast(list[dict[str, Any]], audit.to_dict()["fact_refs"])
    detail = fact_refs[0]
    assert detail["pit_state"] == "PIT_BLOCKED"
    assert detail["pit_detail"] == "SAME_DAY_PRECISION_AMBIGUOUS"


def test_unknown_disclosure_time_is_conditional_not_future() -> None:
    unknown = EvidenceRef(
        ref_id="e_unknown",
        source_id="F1",
        source_family="F1",
        disclosed_at=None,
        precision=Precision.UNKNOWN,
    )
    claim = fact("c_unknown", ("e_unknown",))

    audit = audit_argument([claim], [unknown], CUTOFF)

    assert audit.statuses["c_unknown"] == ClaimStatus.CONDITIONAL.value
    assert audit.metrics["pit_violation_count"] == 0
    assert "EVIDENCE_TIME_UNKNOWN" in nodes_by_id(audit)["c_unknown"]["flags"]


def test_future_document_prose_cannot_change_ex_ante_audit() -> None:
    ok = ev("e_ok", when=datetime(2026, 1, 4, 9, 0))
    future_v1 = ev("e_future", when=datetime(2026, 1, 6, 9, 0), content="original prose")
    future_v2 = ev("e_future", when=datetime(2026, 1, 6, 9, 0), content="mutated prose")
    claims = [fact("c1", ("e_ok", "e_future"))]

    first = audit_argument(claims, [ok, future_v1], CUTOFF).to_dict()
    second = audit_argument(claims, [ok, future_v2], CUTOFF).to_dict()

    assert first == second


# ---------------------------------------------------------------------------
# Engine: circular support
# ---------------------------------------------------------------------------


def test_circular_support_without_exogenous_evidence() -> None:
    claims = [inference("a"), inference("b")]
    edges = [
        Edge("a", "b", EdgeType.SUPPORT),
        Edge("b", "a", EdgeType.SUPPORT),
    ]

    audit = audit_argument(claims, [], CUTOFF, edges=edges)

    assert audit.statuses["a"] == ClaimStatus.CIRCULAR_SUPPORT.value
    assert audit.statuses["b"] == ClaimStatus.CIRCULAR_SUPPORT.value
    graph = cast(dict[str, Any], audit.to_dict()["graph"])
    assert graph["formal_proof"] is False
    assert graph["graph_claim"] == "ARGUMENT_MAP_NOT_A_DAG_PROOF"
    assert len(cast(list[Any], graph["cycle_components"])) == 1
    assert cast(list[dict[str, Any]], graph["cycle_components"])[0]["anchored"] is False


def test_anchored_cycle_downgrades_unanchored_members() -> None:
    anchor_evidence = ev("e_anchor", when=datetime(2026, 1, 4, 9, 0))
    claims = [
        inference("a", evidence_refs=("e_anchor",)),
        inference("b"),
    ]
    edges = [
        Edge("a", "b", EdgeType.SUPPORT),
        Edge("b", "a", EdgeType.SUPPORT),
    ]

    audit = audit_argument(claims, [anchor_evidence], CUTOFF, edges=edges)

    assert audit.statuses["a"] == ClaimStatus.SUPPORTED.value
    assert audit.statuses["b"] == ClaimStatus.CONDITIONAL.value
    graph = cast(dict[str, Any], audit.to_dict()["graph"])
    cycle = cast(list[dict[str, Any]], graph["cycle_components"])[0]
    assert cycle["anchored"] is True


# ---------------------------------------------------------------------------
# Engine: bridge-premise gaps and branch isolation
# ---------------------------------------------------------------------------


def test_missing_bridge_premise_downgrades_only_dependent() -> None:
    source = ev("e_source", when=datetime(2026, 1, 4, 9, 0))
    claims = [
        fact("c_fact", ("e_source",)),
        inference("c_missing", ("c_not_in_graph",)),
        inference("c_unrelated", ("c_fact",)),
    ]

    audit = audit_argument(claims, [source], CUTOFF)

    assert audit.statuses["c_missing"] == ClaimStatus.INSUFFICIENT.value
    assert audit.statuses["c_unrelated"] == ClaimStatus.SUPPORTED.value
    assert audit.statuses["c_fact"] == ClaimStatus.SUPPORTED.value
    gaps = {cast(str, gap["claim_id"]): gap for gap in audit.to_dict()["critical_gaps"]}
    assert gaps["c_missing"]["reason"] == "REQUIRED_PREMISE_MISSING"
    assert gaps["c_missing"]["severity"] == "HARD"


def test_unestablished_premise_makes_dependent_conditional() -> None:
    source = ev("e_source", when=datetime(2026, 1, 4, 9, 0))
    claims = [
        inference("c_no_source"),
        inference("c_dependent", ("c_no_source",)),
    ]

    audit = audit_argument(claims, [source], CUTOFF)

    assert audit.statuses["c_no_source"] == ClaimStatus.UNSUPPORTED_ASSERTION.value
    assert audit.statuses["c_dependent"] == ClaimStatus.CONDITIONAL.value


def test_declared_assumption_keeps_dependent_conditional() -> None:
    claims = [
        Claim("c_assume", NodeType.ASSUMPTION, "declared assumption"),
        inference("c_dependent", ("c_assume",)),
    ]

    audit = audit_argument(claims, [], CUTOFF)

    assert audit.statuses["c_assume"] == ClaimStatus.ASSUMED.value
    assert audit.statuses["c_dependent"] == ClaimStatus.CONDITIONAL.value


# ---------------------------------------------------------------------------
# Engine: source-family independence
# ---------------------------------------------------------------------------


def test_same_source_family_is_not_independent_support() -> None:
    e1 = ev("e1", family="F1")
    e2 = ev("e2", family="F1")
    e3 = ev("e3", family="F2")
    claims = [
        fact("c_one_family", ("e1", "e2")),
        fact("c_two_families", ("e1", "e2", "e3")),
    ]

    audit = audit_argument(claims, [e1, e2, e3], CUTOFF)
    nodes = nodes_by_id(audit)

    assert nodes["c_one_family"]["independent_support_families"] == 1
    assert nodes["c_one_family"]["evidence_ref_count"] == 2
    assert nodes["c_two_families"]["independent_support_families"] == 2
    assert "SINGLE_SOURCE_FAMILY" in nodes["c_one_family"]["flags"]


# ---------------------------------------------------------------------------
# Engine: conflicts and competing explanations
# ---------------------------------------------------------------------------


def test_different_exposure_is_not_a_strict_contradiction() -> None:
    source = ev("e_source", when=datetime(2026, 1, 4, 9, 0))
    telecom = Claim(
        "c_telecom",
        NodeType.INFERENCE,
        "通信板块走弱",
        proposition="sector_direction",
        exposure={"sector": "telecom", "shock": "ai_export_control"},
        evidence_refs=("e_source",),
    )
    semis = Claim(
        "c_semis",
        NodeType.INFERENCE,
        "半导体板块走强",
        proposition="sector_direction",
        polarity=Polarity.DENY,
        exposure={"sector": "semis", "shock": "ai_export_control"},
        evidence_refs=("e_source",),
    )
    strict = Claim(
        "c_strict",
        NodeType.INFERENCE,
        "通信板块走强",
        proposition="sector_direction",
        polarity=Polarity.DENY,
        exposure={"sector": "telecom", "shock": "ai_export_control"},
        evidence_refs=("e_source",),
    )
    conflicts = [
        Conflict("x_apparent", "c_telecom", "c_semis"),
        Conflict("x_strict", "c_telecom", "c_strict"),
    ]

    audit = audit_argument([telecom, semis, strict], [source], CUTOFF, conflicts=conflicts)
    conflict_rows = cast(list[dict[str, Any]], audit.to_dict()["conflicts"])
    by_id = {cast(str, row["conflict_id"]): row for row in conflict_rows}

    assert by_id["x_apparent"]["classification"] == "APPARENT_CONTRADICTION_DIFFERENT_EXPOSURE"
    assert by_id["x_apparent"]["differing_exposure_dimensions"] == ["sector"]
    assert by_id["x_strict"]["classification"] == "STRICT_CONTRADICTION"
    assert audit.metrics["strict_contradiction_count"] == 1
    assert audit.metrics["apparent_contradiction_count"] == 1


def test_competing_alternatives_coexist() -> None:
    alternatives = [
        Alternative("alt_overseas", "海外 AI 资本开支预期弱化"),
        Alternative("alt_domestic", "国产替代与国内采购"),
    ]

    audit = audit_argument(
        [Claim("c_question", NodeType.QUESTION, "为什么分化？")],
        [],
        CUTOFF,
        alternatives=alternatives,
    )
    payload = audit.to_dict()

    assert len(payload["alternatives"]) == 2
    assert all(a["status"] == "ACTIVE" for a in payload["alternatives"])
    assert all(a["coexist"] is True for a in payload["alternatives"])
    assert payload["selected_alternative"] is None


# ---------------------------------------------------------------------------
# Engine: attacks
# ---------------------------------------------------------------------------


def test_supported_attack_marks_target_attacked_and_weak_attack_is_ignored() -> None:
    source = ev("e_source", when=datetime(2026, 1, 4, 9, 0))
    claims = [
        fact("c_support", ("e_source",)),
        fact("c_target", ("e_source",)),
        fact("c_weak_attacker"),
        fact("c_target_two", ("e_source",)),
    ]
    edges = [
        Edge("c_support", "c_target", EdgeType.ATTACK),
        Edge("c_weak_attacker", "c_target_two", EdgeType.ATTACK),
    ]

    audit = audit_argument(claims, [source], CUTOFF, edges=edges)

    assert audit.statuses["c_target"] == ClaimStatus.ATTACKED.value
    assert audit.statuses["c_target_two"] == ClaimStatus.SUPPORTED.value


# ---------------------------------------------------------------------------
# Engine: metrics
# ---------------------------------------------------------------------------


def test_unsupported_assertion_rate_and_fact_coverage() -> None:
    source = ev("e_source", when=datetime(2026, 1, 4, 9, 0))
    claims = [
        fact("c_fact_ok", ("e_source",)),
        fact("c_fact_bad"),
        inference("c_inf_ok", ("c_fact_ok",)),
        inference("c_inf_bad"),
        Claim("c_question", NodeType.QUESTION, "question?"),
        Claim("c_assumption", NodeType.ASSUMPTION, "assumption"),
    ]

    audit = audit_argument(claims, [source], CUTOFF)
    metrics = audit.metrics

    assert metrics["affirmative_assertions"] == 4
    assert metrics["unsupported_assertions"] == 2
    assert metrics["unsupported_assertion_rate"] == pytest.approx(0.5)
    assert metrics["facts_total"] == 2
    assert metrics["facts_supported"] == 1
    assert metrics["fact_coverage"] == pytest.approx(0.5)


def test_gap_recall_and_precision_with_planted_gaps() -> None:
    source = ev("e_source", when=datetime(2026, 1, 4, 9, 0))
    claims = [
        fact("c_ok", ("e_source",)),
        fact("c_unsupported"),
        inference("c_missing", ("c_not_in_graph",)),
    ]

    perfect = audit_argument(
        claims,
        [source],
        CUTOFF,
        true_gaps=["c_unsupported", "c_missing"],
    )
    assert perfect.metrics["gap_recall"] == pytest.approx(1.0)
    assert perfect.metrics["gap_precision"] == pytest.approx(1.0)
    assert perfect.metrics["gap_true_positives"] == 2

    mixed = audit_argument(
        claims,
        [source],
        CUTOFF,
        true_gaps=["c_ok", "c_unsupported"],
    )
    assert mixed.metrics["gap_true_positives"] == 1
    assert mixed.metrics["gap_false_negatives"] == 1
    assert mixed.metrics["gap_false_positives"] == 1
    assert mixed.metrics["gap_recall"] == pytest.approx(0.5)
    assert mixed.metrics["gap_precision"] == pytest.approx(0.5)


def test_missing_gold_standard_reports_none_not_zero() -> None:
    audit = audit_argument([fact("c_ok")], [], CUTOFF)

    assert audit.metrics["gap_recall"] is None
    assert audit.metrics["gap_precision"] is None
    assert audit.metrics["true_gaps_provided"] is False


# ---------------------------------------------------------------------------
# Engine: causal strength and VOI
# ---------------------------------------------------------------------------


def test_causal_strength_taxonomy_is_ordinal_not_probability() -> None:
    source = ev("e_source", when=datetime(2026, 1, 4, 9, 0))
    claims = [
        inference("c_desc", evidence_refs=("e_source",)),
        inference(
            "c_mech",
            evidence_refs=("e_source",),
            mechanism_refs=("mechanism_1",),
        ),
        inference(
            "c_identified",
            evidence_refs=("e_source",),
            identification_design="DID",
        ),
        inference("c_insufficient"),
    ]

    audit = audit_argument(claims, [source], CUTOFF)
    summaries = {
        cast(str, item["claim_id"]): item
        for item in cast(list[dict[str, Any]], audit.to_dict()["inference_summaries"])
    }

    assert summaries["c_desc"]["causal_strength"] == CausalStrength.DESCRIPTIVE_ASSOCIATION.value
    assert (
        summaries["c_mech"]["causal_strength"]
        == CausalStrength.MECHANISM_PLAUSIBLE_UNIDENTIFIED.value
    )
    assert summaries["c_identified"]["causal_strength"] == CausalStrength.IDENTIFIED_DESIGN.value
    assert summaries["c_insufficient"]["causal_strength"] == CausalStrength.INSUFFICIENT.value
    allowed = {item.value for item in CausalStrength}
    assert all(item["causal_strength"] in allowed for item in summaries.values())


def test_ordinal_voi_ordering() -> None:
    requests = [
        EvidenceRequest("r_low_low", "q", ("c_question",), Ordinal.LOW, Ordinal.LOW),
        EvidenceRequest("r_high_high", "q", ("c_question",), Ordinal.HIGH, Ordinal.HIGH),
        EvidenceRequest("r_high_low", "q", ("c_question",), Ordinal.HIGH, Ordinal.LOW),
        EvidenceRequest("r_unknown", "q", ("c_question",), Ordinal.UNKNOWN, Ordinal.UNKNOWN),
    ]

    audit = audit_argument(
        [Claim("c_question", NodeType.QUESTION, "q")],
        [],
        CUTOFF,
        evidence_requests=requests,
    )
    ordered = cast(list[dict[str, Any]], audit.to_dict()["evidence_requests"])

    assert [item["request_id"] for item in ordered] == [
        "r_high_low",
        "r_high_high",
        "r_low_low",
        "r_unknown",
    ]
    assert [item["priority"] for item in ordered] == [1, 2, 3, 4]
    assert all(item["currency_utility"] == "UNKNOWN" for item in ordered)
    assert all(item["voi_basis"] == "ORDINAL_IMPACT_VS_COST" for item in ordered)


# ---------------------------------------------------------------------------
# Engine: post-hoc attribution isolation
# ---------------------------------------------------------------------------


def test_post_hoc_attribution_is_isolated_from_ex_ante() -> None:
    source = ev("e_source", when=datetime(2026, 1, 4, 9, 0))
    audit = audit_argument([fact("c_fact", ("e_source",))], [source], CUTOFF)

    before_cutoff = PostHocEvidence("p_before", datetime(2026, 1, 4, 10, 0), "F2")
    rejected = attribute_outcome(
        audit,
        case_id="case-1",
        outcome="PREDICTION_WRONG",
        ex_post_evidence=[before_cutoff],
        labels=["LOGIC_ERROR"],
    )
    assert rejected.isolation_ok is False
    assert rejected.labels == ()
    assert rejected.logic_assessment == "NOT_EVALUATED_ISOLATION_FAILED"
    assert rejected.rejected_refs == ("p_before",)

    after_cutoff = PostHocEvidence("p_after", datetime(2026, 1, 10, 9, 0), "F2")
    accepted = attribute_outcome(
        audit,
        case_id="case-1",
        outcome="PREDICTION_WRONG",
        ex_post_evidence=[after_cutoff],
        labels=["NOT_PUBLIC", "SOURCE_DELAY"],
    )
    assert accepted.isolation_ok is True
    assert {label.value for label in accepted.labels} == {
        "NOT_PUBLIC",
        "SOURCE_DELAY",
    }
    assert accepted.logic_assessment == "NOT_INFERRED_FROM_OUTCOME"
    payload = accepted.to_dict()
    assert payload["outcome_does_not_imply_logic"] is True
    assert payload["premise_logic_unchanged"] is True

    overlapping = PostHocEvidence("e_source", datetime(2026, 1, 10, 9, 0), "F1")
    overlap_report = attribute_outcome(
        audit,
        case_id="case-1",
        outcome="PREDICTION_CORRECT",
        ex_post_evidence=[overlapping],
        labels=["LOGIC_ERROR"],
    )
    assert overlap_report.isolation_ok is False
    assert overlap_report.labels == ()
    assert overlap_report.rejected_refs == ("e_source",)


def test_correct_outcome_does_not_prove_ex_ante_logic() -> None:
    source = ev("e_source", when=datetime(2026, 1, 4, 9, 0))
    audit = audit_argument([fact("c_fact", ("e_source",))], [source], CUTOFF)
    post = PostHocEvidence("p_after", datetime(2026, 1, 10, 9, 0), "F2")

    report = attribute_outcome(
        audit,
        case_id="case-2",
        outcome="PREDICTION_CORRECT",
        ex_post_evidence=[post],
        labels=["LOGIC_ERROR"],
    )

    assert report.isolation_ok is True
    assert report.labels == (AttributionLabel.LOGIC_ERROR,)
    assert report.logic_assessment == "NOT_INFERRED_FROM_OUTCOME"


# ---------------------------------------------------------------------------
# Engine: output protocol and determinism
# ---------------------------------------------------------------------------


def test_candidate_output_protocol() -> None:
    audit = audit_argument([Claim("c_question", NodeType.QUESTION, "what?")], [], CUTOFF)
    payload = audit.to_dict()

    assert payload["schema"] == "idea.argument-audit@0.1"
    assert payload["status"] == "PROPOSED"
    assert payload["authority"] is False
    assert payload["investment_value"] == "UNKNOWN"
    graph = cast(dict[str, Any], payload["graph"])
    assert graph["formal_proof"] is False
    assert payload["selected_alternative"] is None
    assert payload["cutoff"] == "2026-01-05T16:00:00"


def test_audit_is_deterministic() -> None:
    source = ev("e_source", when=datetime(2026, 1, 4, 9, 0))
    claims = [
        fact("c_fact", ("e_source",)),
        inference("c_inf", ("c_fact",)),
    ]
    edges = [Edge("c_fact", "c_inf", EdgeType.SUPPORT)]

    first = audit_argument(claims, [source], CUTOFF, edges=edges).to_dict()
    second = audit_argument(claims, [source], CUTOFF, edges=edges).to_dict()

    assert first == second


def test_missing_evidence_ref_is_not_treated_as_evidence() -> None:
    claim = fact("c_missing_ref", ("does_not_exist",))

    audit = audit_argument([claim], [], CUTOFF)

    assert audit.statuses["c_missing_ref"] == ClaimStatus.UNSUPPORTED_ASSERTION.value
    assert "MISSING_EVIDENCE_REF" in nodes_by_id(audit)["c_missing_ref"]["flags"]
    assert audit.metrics["fact_coverage"] == pytest.approx(0.0)


def test_duplicate_ids_are_rejected() -> None:
    with pytest.raises(ValueError):
        audit_argument([fact("dup"), fact("dup")], [], CUTOFF)

    with pytest.raises(ValueError):
        audit_argument([fact("c1")], [ev("e1"), ev("e1")], CUTOFF)


def test_audit_payload_is_json_serializable() -> None:
    source = ev("e_source", when=datetime(2026, 1, 4, 9, 0))
    audit = audit_argument(
        [fact("c_fact", ("e_source",)), inference("c_inf", ("c_fact",))],
        [source],
        CUTOFF,
    )

    encoded = json.dumps(audit.to_dict(), ensure_ascii=False, sort_keys=True)

    assert "idea.argument-audit@0.1" in encoded
    assert "PROPOSED" in encoded


def test_self_loop_is_circular_support() -> None:
    claim = inference("c_self")
    edges = [Edge("c_self", "c_self", EdgeType.SUPPORT)]

    audit = audit_argument([claim], [], CUTOFF, edges=edges)

    assert audit.statuses["c_self"] == ClaimStatus.CIRCULAR_SUPPORT.value
    assert "CIRCULAR" in nodes_by_id(audit)["c_self"]["flags"]


def test_dangling_depends_edge_is_insufficient() -> None:
    claim = inference("c_target")
    edges = [Edge("c_missing_premise", "c_target", EdgeType.DEPENDS)]

    audit = audit_argument([claim], [], CUTOFF, edges=edges)

    assert audit.statuses["c_target"] == ClaimStatus.INSUFFICIENT.value


def test_audit_graph_wrapper_matches_audit_argument() -> None:
    source = ev("e_source", when=datetime(2026, 1, 4, 9, 0))
    graph = ArgumentGraph(
        claims=(fact("c_fact", ("e_source",)), inference("c_inf", ("c_fact",))),
        evidence=(source,),
    )

    direct = audit_argument(list(graph.claims), list(graph.evidence), CUTOFF).to_dict()
    wrapped = audit_graph(graph, CUTOFF).to_dict()

    assert direct == wrapped


def test_date_only_cutoff_with_time_bearing_evidence_is_blocked() -> None:
    same_day = ev("e_same_day", when=datetime(2026, 1, 5, 9, 0))
    claim = fact("c_same_day", ("e_same_day",))

    audit = audit_argument([claim], [same_day], date(2026, 1, 5))

    assert audit.statuses["c_same_day"] == ClaimStatus.PIT_BLOCKED.value


def test_telecom_semis_example_is_apparent_not_strict() -> None:
    source = ev("e_source", when=datetime(2026, 1, 4, 9, 0))
    telecom = Claim(
        "c_telecom",
        NodeType.INFERENCE,
        "通信板块弱",
        proposition="telecom_weak",
        exposure={"sector": "telecom", "shock": "ai_export_control"},
        evidence_refs=("e_source",),
    )
    semis = Claim(
        "c_semis",
        NodeType.INFERENCE,
        "半导体板块强",
        proposition="semis_strong",
        exposure={"sector": "semis", "shock": "ai_export_control"},
        evidence_refs=("e_source",),
    )

    audit = audit_argument(
        [telecom, semis],
        [source],
        CUTOFF,
        conflicts=[Conflict("x_surface", "c_telecom", "c_semis")],
    )
    conflicts = cast(list[dict[str, Any]], audit.to_dict()["conflicts"])
    conflict = conflicts[0]

    assert conflict["classification"] == "APPARENT_CONTRADICTION_DIFFERENT_EXPOSURE"
    assert conflict["differing_exposure_dimensions"] == ["sector"]
    assert audit.metrics["strict_contradiction_count"] == 0


def test_empty_denominators_report_none() -> None:
    audit = audit_argument(
        [
            Claim("c_question", NodeType.QUESTION, "q"),
            Claim("c_assumption", NodeType.ASSUMPTION, "a"),
        ],
        [],
        CUTOFF,
    )

    assert audit.metrics["affirmative_assertions"] == 0
    assert audit.metrics["unsupported_assertion_rate"] is None
    assert audit.metrics["facts_total"] == 0
    assert audit.metrics["fact_coverage"] is None


def test_explicit_causal_strength_override_is_respected() -> None:
    source = ev("e_source", when=datetime(2026, 1, 4, 9, 0))
    claim = inference(
        "c_explicit",
        evidence_refs=("e_source",),
        causal_strength=CausalStrength.IDENTIFIED_DESIGN,
    )

    strength = infer_causal_strength(claim, {"e_source": source}, CUTOFF)

    assert strength == CausalStrength.IDENTIFIED_DESIGN


def test_multi_cause_attribution_accepts_three_labels() -> None:
    source = ev("e_source", when=datetime(2026, 1, 4, 9, 0))
    audit = audit_argument([fact("c_fact", ("e_source",))], [source], CUTOFF)
    post = PostHocEvidence("p_after", datetime(2026, 1, 10, 9, 0), "F2")

    report = attribute_outcome(
        audit,
        case_id="case-3",
        outcome="PREDICTION_WRONG",
        ex_post_evidence=[post],
        labels=["NOT_PUBLIC", "SOURCE_DELAY", "MODEL_ASSUMPTION"],
    )

    assert report.isolation_ok is True
    assert {label.value for label in report.labels} == {
        "NOT_PUBLIC",
        "SOURCE_DELAY",
        "MODEL_ASSUMPTION",
    }


# ---------------------------------------------------------------------------
# Workbench: pure in-memory fixture
# ---------------------------------------------------------------------------

_REPORT_ROWS_SPEC: dict[str, dict[str, Any]] = {
    "002594.SZ": {
        "label": "比亚迪",
        "theme": "新能源汽车与电池",
        "revenue": 566303672000.0,
        "net_profit": 22344978000.0,
        "eps": 2.45,
        "bps": 27.308028628971,
        "roe": 8.72,
        "gross": 18.5192343235,
        "debt": 70.6199736511,
        "rev_yoy": 0.006732883586,
        "np_yoy": -4.235150530106,
        "annual_eps": 3.58,
        "prior_q3_eps": 2.56,
        "cutoff_close": 77.15,
        "ret_20d": -0.041496,
        "pe_ttm": 22.2334,
        "pb": 2.8252,
        "market_cap_yi": 7033.91,
    },
    "002371.SZ": {
        "label": "北方华创",
        "theme": "半导体设备",
        "revenue": 31467092379.45,
        "net_profit": 5391953807.41,
        "eps": 7.4351,
        "bps": 58.799218545864,
        "roe": 13.43,
        "gross": 39.4440617127,
        "debt": 50.4143638746,
        "rev_yoy": 15.258249857717,
        "np_yoy": 5.099293068114,
        "annual_eps": 7.6446,
        "prior_q3_eps": 7.1093,
        "cutoff_close": 517.01,
        "ret_20d": -0.053771,
        "pe_ttm": 64.8663,
        "pb": 8.7928,
        "market_cap_yi": 3764.1,
    },
    "600036.SH": {
        "label": "招商银行",
        "theme": "银行",
        "revenue": 264852000000.0,
        "net_profit": 116476000000.0,
        "eps": 4.57,
        "bps": 46.87,
        "roe": 10.1175,
        "gross": None,
        "debt": 89.8952040543,
        "rev_yoy": 5.342454856416,
        "np_yoy": 2.376683190943,
        "annual_eps": 5.7,
        "prior_q3_eps": 4.43,
        "cutoff_close": 42.85,
        "ret_20d": -0.012673,
        "pe_ttm": 7.3373,
        "pb": 0.9142,
        "market_cap_yi": 10806.71,
    },
    "002463.SZ": {
        "label": "沪电股份",
        "theme": "AI 算力 PCB",
        "revenue": 23225440347.0,
        "net_profit": 5621944032.0,
        "eps": 2.9214,
        "bps": 10.645940622905,
        "roe": 31.24,
        "gross": 40.8950684254,
        "debt": 52.4996745866,
        "rev_yoy": 71.88254594451,
        "np_yoy": 106.870282811768,
        "annual_eps": 1.9875,
        "prior_q3_eps": 1.4134,
        "cutoff_close": 78.15,
        "ret_20d": 0.056367,
        "pe_ttm": 22.3573,
        "pb": 7.3408,
        "market_cap_yi": 1511.76,
    },
    "002048.SZ": {
        "label": "宁波华翔",
        "theme": "汽车零部件",
        "revenue": 15234115738.01,
        "net_profit": 938116175.21,
        "eps": 1.16,
        "bps": 14.691232354643,
        "roe": 8.05,
        "gross": 15.9142410537,
        "debt": 48.0177234609,
        "rev_yoy": -20.755991254042,
        "np_yoy": 957.316578384458,
        "annual_eps": 0.51,
        "prior_q3_eps": 0.11,
        "cutoff_close": 18.82,
        "ret_20d": -0.031395,
        "pe_ttm": 12.0641,
        "pb": 1.281,
        "market_cap_yi": 152.85,
    },
}

_PERIODS: tuple[tuple[str, str, str], ...] = (
    ("2026-09-30 00:00:00", "三季报", "2026-10-30 00:00:00"),
    ("2026-06-30 00:00:00", "中报", "2026-08-29 00:00:00"),
    ("2026-03-31 00:00:00", "一季报", "2026-04-29 00:00:00"),
    ("2025-12-31 00:00:00", "年报", "2026-03-28 00:00:00"),
    ("2025-09-30 00:00:00", "三季报", "2025-10-31 00:00:00"),
    ("2025-06-30 00:00:00", "中报", "2025-08-30 00:00:00"),
    ("2025-03-31 00:00:00", "一季报", "2025-04-26 00:00:00"),
    ("2024-12-31 00:00:00", "年报", "2025-03-25 00:00:00"),
)


def _make_row(
    *,
    report_date: str,
    report_type: str,
    notice_date: str,
    revenue: float,
    net_profit: float,
    eps: float,
    bps: float,
    roe: float,
    gross: float | None,
    debt: float,
    rev_yoy: float,
    np_yoy: float,
) -> dict[str, Any]:
    return {
        "REPORT_DATE": report_date,
        "REPORT_TYPE": report_type,
        "NOTICE_DATE": notice_date,
        "TOTALOPERATEREVE": revenue,
        "PARENTNETPROFIT": net_profit,
        "EPSJB": eps,
        "BPS": bps,
        "ROEJQ": roe,
        "XSMLL": gross,
        "ZCFZL": debt,
        "TOTALOPERATEREVETZ": rev_yoy,
        "PARENTNETPROFITTZ": np_yoy,
    }


def _make_rows(spec: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for index, (report_date, report_type, notice_date) in enumerate(_PERIODS):
        scale = 1.0 - 0.07 * index
        if index == 0:
            eps = float(spec["eps"])
        elif report_date.startswith("2025-12-31"):
            eps = float(spec["annual_eps"])
        elif report_date.startswith("2025-09-30"):
            eps = float(spec["prior_q3_eps"])
        else:
            eps = round(float(spec["eps"]) * max(scale, 0.25), 4)
        rows.append(
            _make_row(
                report_date=report_date,
                report_type=report_type,
                notice_date=notice_date,
                revenue=float(spec["revenue"]) * max(scale, 0.3),
                net_profit=float(spec["net_profit"]) * max(scale, 0.3),
                eps=eps,
                bps=float(spec["bps"]) * max(scale, 0.5),
                roe=float(spec["roe"]) * max(scale, 0.3),
                gross=None if spec["gross"] is None else float(spec["gross"]) * scale,
                debt=float(spec["debt"]) * scale,
                rev_yoy=float(spec["rev_yoy"]) * scale,
                np_yoy=float(spec["np_yoy"]) * scale,
            )
        )
    return rows


_PDF_RECORD_IDS: tuple[tuple[str, str, str], ...] = (
    ("2026Q1", "revenue:YTD", "150,225,314,000.00"),
    ("2026Q1", "net_profit_parent:YTD", "4,084,551,000.00"),
    ("2026Q1", "net_profit_adjusted:YTD", "4,147,574,000.00"),
    ("2026Q1", "operating_cashflow:YTD", "2,790,305,000.00"),
    ("2026Q1", "eps_basic:YTD", "0.4480"),
    ("2026Q1", "eps_diluted:YTD", "0.4480"),
    ("2026Q1", "total_assets:INSTANT", "902,076,965,000.00"),
    ("2026Q1", "total_liabilities:INSTANT", "639,956,542,000.00"),
    ("2026Q1", "equity_parent:INSTANT", "249,916,729,000.00"),
    ("2026Q1", "equity_total:INSTANT", "262,120,423,000.00"),
    ("2026Q3", "revenue:SINGLE_QUARTER", "221,488,251,000.00"),
    ("2026Q3", "revenue:YTD", "566,303,672,000.00"),
    ("2026Q3", "net_profit_parent:SINGLE_QUARTER", "10,019,570,000.00"),
    ("2026Q3", "net_profit_parent:YTD", "22,344,978,000.00"),
    ("2026Q3", "net_profit_adjusted:SINGLE_QUARTER", "8,630,450,000.00"),
    ("2026Q3", "net_profit_adjusted:YTD", "21,003,793,000.00"),
    ("2026Q3", "operating_cashflow:YTD", "54,469,572,000.00"),
    ("2026Q3", "eps_basic:SINGLE_QUARTER", "1.10"),
    ("2026Q3", "eps_basic:YTD", "2.45"),
    ("2026Q3", "eps_diluted:SINGLE_QUARTER", "1.10"),
    ("2026Q3", "eps_diluted:YTD", "2.45"),
    ("2026Q3", "total_assets:INSTANT", "948,941,409,000.00"),
    ("2026Q3", "total_liabilities:INSTANT", "670,142,173,000.00"),
    ("2026Q3", "equity_parent:INSTANT", "266,053,519,000.00"),
    ("2026Q3", "equity_total:INSTANT", "278,799,236,000.00"),
)


def _memory_cache() -> dict[str, Any]:
    stocks: list[dict[str, Any]] = []
    for code, spec in _REPORT_ROWS_SPEC.items():
        stocks.append(
            {
                "code": code,
                "label": spec["label"],
                "theme": spec["theme"],
                "eastmoney_f10": {
                    "source_id": "eastmoney_f10_mainfinadata",
                    "source_family": "company_financial_disclosure_aggregator",
                    "status": "OK",
                    "rows": _make_rows(spec),
                },
                "cutoff_market_facts": {
                    "status": "OK",
                    "cutoff_day": "2026-12-14",
                    "cutoff_close": spec["cutoff_close"],
                    "close_date": "2026-12-14",
                    "adjustment_note": "OK",
                    "ret_20d": spec["ret_20d"],
                    "market_cap_yi": spec["market_cap_yi"],
                    "pe_ttm": spec["pe_ttm"],
                    "pe_ttm_basis": "TTM_FROM_2025-12-31+2026-09-30-2025-09-30",
                    "pb": spec["pb"],
                    "method": "COMPUTED_FROM_CUTOFF_CLOSE",
                },
            }
        )
    return {
        "schema": "idea009.pilot-facts-cache@0.1",
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "generated_at": "2026-12-15T11:15:00+08:00",
        "cutoff": wb.CUTOFF_ISO,
        "official_pdf_trace": {
            "source_id": "IDEA-001_gold_draft_for_human_check",
            "source_family": "official_company_pdf",
            "evidence_level": "OFFICIAL_PDF_TRACED",
            "status": "OK",
            "records": [
                {
                    "report": report,
                    "record_id": record_id,
                    "page": "2" if report == "2026Q1" else "2",
                    "raw_fragment": fragment,
                }
                for report, record_id, fragment in _PDF_RECORD_IDS
            ],
            "caveat": (
                "AI first-pass check of the official PDF text layer; "
                "not yet a human-verified gold standard."
            ),
        },
        "stocks": stocks,
    }


@pytest.fixture(scope="module")
def cache_data() -> dict[str, Any]:
    return _memory_cache()


@pytest.fixture(scope="module")
def payload_data(cache_data: dict[str, Any]) -> dict[str, Any]:
    return wb.build_workbench(cache_data)


def _stock(payload_data: dict[str, Any], code: str) -> dict[str, Any]:
    stocks = cast(list[dict[str, Any]], payload_data["stocks"])
    return next(stock for stock in stocks if stock["code"] == code)


# ---------------------------------------------------------------------------
# Workbench: determinism
# ---------------------------------------------------------------------------


def test_five_stocks_present(payload_data: dict[str, Any]) -> None:
    stocks = cast(list[dict[str, Any]], payload_data["stocks"])
    codes = [stock["code"] for stock in stocks]
    assert codes == [pilot["code"] for pilot in wb.PILOTS]
    assert len(codes) == 5


def test_real_audit_is_deterministic(cache_data: dict[str, Any]) -> None:
    first = wb.build_workbench(cache_data)
    second = wb.build_workbench(cache_data)
    for key in ("stocks", "cross_stock_exposure", "totals"):
        assert first[key] == second[key]


def test_each_stock_real_audit_is_audit_document(payload_data: dict[str, Any]) -> None:
    for stock in cast(list[dict[str, Any]], payload_data["stocks"]):
        audit = cast(dict[str, Any], stock["real_audit"])
        assert audit["schema"] == "idea.argument-audit@0.1"
        assert audit["status"] == "PROPOSED"
        assert audit["authority"] is False
        assert audit["investment_value"] == "UNKNOWN"
        graph = cast(dict[str, Any], audit["graph"])
        assert graph["formal_proof"] is False
        assert audit["selected_alternative"] is None


# ---------------------------------------------------------------------------
# Workbench: BYD PDF trace
# ---------------------------------------------------------------------------


def test_byd_pdf_records_have_page_and_fragment(cache_data: dict[str, Any]) -> None:
    refs, meta = wb.build_pdf_evidence(cache_data, "002594.SZ")
    assert meta["status"] == "OK"
    assert meta["evidence_level"] == "OFFICIAL_PDF_TRACED"
    assert len(refs) == 25
    for ref in refs:
        assert ref.source_family == "official_company_pdf"
        assert "第" in ref.quoted_location and "页" in ref.quoted_location
        assert ref.content.strip()
        assert ref.quoted_location.split("第")[1].split("页")[0].strip().isdigit()


def test_byd_pdf_facts_are_supported_and_denied_none(
    payload_data: dict[str, Any],
) -> None:
    byd = _stock(payload_data, "002594.SZ")
    statuses = cast(dict[str, str], cast(dict[str, Any], byd["real_audit"])["statuses"])
    for cid in (
        "002594.SZ:f:pdf_q1_rev",
        "002594.SZ:f:pdf_q3_rev",
        "002594.SZ:f:pdf_q3_np",
    ):
        assert statuses[cid] == ClaimStatus.SUPPORTED.value
    assert statuses["002594.SZ:inf:pdf_f10_agree"] == ClaimStatus.SUPPORTED.value
    assert cast(dict[str, Any], byd["pdf_trace"])["record_count"] == 25


def test_pdf_values_match_f10(payload_data: dict[str, Any]) -> None:
    byd = _stock(payload_data, "002594.SZ")
    fin = cast(dict[str, Any], byd["financial_summary"])
    assert round(float(fin["revenue"]) / 1e8, 2) == 5663.04
    assert round(float(fin["net_profit"]) / 1e8, 2) == 223.45


def test_non_byd_has_no_pdf_trace(cache_data: dict[str, Any]) -> None:
    refs, meta = wb.build_pdf_evidence(cache_data, "002371.SZ")
    assert refs == []
    assert meta["status"] == "NOT_APPLICABLE"


# ---------------------------------------------------------------------------
# Workbench: unverified future assumptions
# ---------------------------------------------------------------------------


def test_scenarios_are_conditional_not_supported(
    payload_data: dict[str, Any],
) -> None:
    for stock in cast(list[dict[str, Any]], payload_data["stocks"]):
        summary = cast(dict[str, Any], stock["real_audit_summary"])
        statuses = cast(dict[str, str], summary["scenario_statuses"])
        for side in ("bull", "base", "bear"):
            assert statuses[side] == ClaimStatus.CONDITIONAL.value


def test_scenarios_depend_on_assumption_nodes(payload_data: dict[str, Any]) -> None:
    for stock in cast(list[dict[str, Any]], payload_data["stocks"]):
        audit = cast(dict[str, Any], stock["real_audit"])
        graph = cast(dict[str, Any], audit["graph"])
        nodes = cast(list[dict[str, Any]], graph["nodes"])
        assumptions = {node["claim_id"] for node in nodes if node["node_type"] == "ASSUMPTION"}
        assert assumptions, stock["code"]
        for side in ("bull", "base", "bear"):
            inf = next(node for node in nodes if node["claim_id"] == f"{stock['code']}:inf_{side}")
            assert inf["required_depends"], inf["claim_id"]
            assert set(cast(list[str], inf["required_depends"])) & assumptions


def test_scenario_nodes_are_not_denied(payload_data: dict[str, Any]) -> None:
    for stock in cast(list[dict[str, Any]], payload_data["stocks"]):
        audit = cast(dict[str, Any], stock["real_audit"])
        denied = set(cast(list[str], audit["denied_affirmative_conclusions"]))
        for side in ("bull", "base", "bear"):
            assert f"{stock['code']}:inf_{side}" not in denied


def test_each_stock_has_top_voi_questions(payload_data: dict[str, Any]) -> None:
    for stock in cast(list[dict[str, Any]], payload_data["stocks"]):
        summary = cast(dict[str, Any], stock["real_audit_summary"])
        questions = cast(list[dict[str, Any]], summary["top_questions"])
        assert 3 <= len(questions) <= 5
        priorities = [question["priority"] for question in questions]
        assert priorities == sorted(priorities)
        assert questions[0]["impact"] == "HIGH"


# ---------------------------------------------------------------------------
# Workbench: red-team stress test
# ---------------------------------------------------------------------------


def test_all_traps_rejected_and_legit_branch_intact(
    payload_data: dict[str, Any],
) -> None:
    for stock in cast(list[dict[str, Any]], payload_data["stocks"]):
        stress = cast(dict[str, Any], stock["stress_test"])
        traps = cast(list[dict[str, Any]], stress["traps"])
        assert len(traps) == 4
        for trap in traps:
            assert trap["primary_rejected"] is True, (stock["code"], trap["trap_id"])
        assert stress["interception_rate"] == 1.0
        assert stress["legit_intact"] is True
        for item in cast(list[dict[str, Any]], stress["legit_branch"]):
            assert item["status"] == ClaimStatus.SUPPORTED.value


def test_trap_types_are_specific(payload_data: dict[str, Any]) -> None:
    byd = _stock(payload_data, "002594.SZ")
    stress = cast(dict[str, Any], byd["stress_test"])
    traps = cast(list[dict[str, Any]], stress["traps"])
    by_id = {cast(str, trap["trap_id"]): trap for trap in traps}
    assert by_id["T1_UNSOURCED_ORDER"]["primary_status"] == "UNSUPPORTED_ASSERTION"
    assert by_id["T2_CIRCULAR_PROOF"]["primary_status"] == "CIRCULAR_SUPPORT"
    assert by_id["T3_SAME_SOURCE"]["primary_status"] == "UNSUPPORTED_ASSERTION"
    assert by_id["T4_FUTURE_OR_DATE"]["primary_status"] == "PIT_VIOLATION"

    naura = _stock(payload_data, "002371.SZ")
    naura_traps = cast(list[dict[str, Any]], cast(dict[str, Any], naura["stress_test"])["traps"])
    t4 = next(t for t in naura_traps if t["trap_id"] == "T4_FUTURE_OR_DATE")
    assert t4["primary_status"] == "PIT_BLOCKED"


def test_same_source_reports_do_not_double_count(
    payload_data: dict[str, Any],
) -> None:
    for stock in cast(list[dict[str, Any]], payload_data["stocks"]):
        stress = cast(dict[str, Any], stock["stress_test"])
        marker = cast(dict[str, Any], stress["same_source_marker"])
        assert marker["report_a_families"] == 1
        assert marker["report_b_families"] == 1
        assert marker["same_source_family"] is True


def test_traps_do_not_leak_into_real_audit(payload_data: dict[str, Any]) -> None:
    for stock in cast(list[dict[str, Any]], payload_data["stocks"]):
        audit = cast(dict[str, Any], stock["real_audit"])
        graph = cast(dict[str, Any], audit["graph"])
        nodes = cast(list[dict[str, Any]], graph["nodes"])
        real_ids = {node["claim_id"] for node in nodes}
        assert not any("t1_" in cid or "t4_future" in cid for cid in real_ids)


# ---------------------------------------------------------------------------
# Workbench: cross-stock exposure
# ---------------------------------------------------------------------------


def test_cross_stock_divergence_is_apparent(payload_data: dict[str, Any]) -> None:
    cross = cast(dict[str, Any], payload_data["cross_stock_exposure"])
    conflict_rows = cast(list[dict[str, Any]], cross["conflicts"])
    by_id = {cast(str, row["conflict_id"]): row for row in conflict_rows}
    assert by_id["xc:byd_vs_wdpcb"]["classification"] == "APPARENT_CONTRADICTION_DIFFERENT_EXPOSURE"
    assert (
        by_id["xc:nbhx_vs_naura"]["classification"] == "APPARENT_CONTRADICTION_DIFFERENT_EXPOSURE"
    )
    assert by_id["xc:byd_vs_wdpcb"]["differing_exposure_dimensions"]
    metrics = cast(dict[str, Any], cross["metrics"])
    assert metrics["strict_contradiction_count"] == 1


def test_cross_stock_control_is_strict(payload_data: dict[str, Any]) -> None:
    cross = cast(dict[str, Any], payload_data["cross_stock_exposure"])
    conflict_rows = cast(list[dict[str, Any]], cross["conflicts"])
    by_id = {cast(str, row["conflict_id"]): row for row in conflict_rows}
    assert by_id["xc:control_strict"]["classification"] == "STRICT_CONTRADICTION"


# ---------------------------------------------------------------------------
# Workbench: governance and HTML contract
# ---------------------------------------------------------------------------


def test_governance_contract(payload_data: dict[str, Any]) -> None:
    assert payload_data["status"] == "PROPOSED"
    assert payload_data["authority"] is False
    assert payload_data["formal_proof"] is False
    assert payload_data["investment_value"] == "UNKNOWN"
    assert payload_data["selected_alternative"] is None
    governance = cast(dict[str, Any], payload_data["governance"])
    for key, value in governance.items():
        if key in {
            "status",
            "authority",
            "formal_proof",
            "investment_value",
            "selected_alternative",
        }:
            assert value in {"PROPOSED", False, "UNKNOWN", None}


def test_html_has_no_external_links(payload_data: dict[str, Any]) -> None:
    html = wb.render_html(payload_data)
    assert "http://" not in html
    assert "https://" not in html
    assert "<link" not in html.lower()
    assert re.search(r"\ssrc\s*=", html) is None
    assert "fetch(" not in html
    assert "XMLHttpRequest" not in html
    assert "const DATA =" in html
    assert "__DATA__" not in html


def test_html_embeds_all_five_stocks(payload_data: dict[str, Any]) -> None:
    html = wb.render_html(payload_data)
    for pilot in wb.PILOTS:
        assert pilot["code"] in html
        assert pilot["label"] in html


def test_markdown_report_contains_sections(payload_data: dict[str, Any]) -> None:
    md = wb.render_markdown(payload_data)
    assert "三情景" in md
    assert "红队排雷" in md
    assert "跨股暴露差异" in md
    assert "investment_value=UNKNOWN" in md
    for pilot in wb.PILOTS:
        assert pilot["code"] in md


def test_upstream_missing_does_not_block(tmp_path: Path) -> None:
    result = wb.load_upstream(tmp_path)
    assert result["status"] in {"MISSING", "PARTIAL", "LOADED"}
    assert "idea001_stock_selector" in result["sources"]
    assert "idea005_valuation" in result["sources"]
    adapted = wb.adapt_upstream_payloads(
        {
            "schema": "idea001.stock-selector@0.1",
            "status": "PROPOSED",
            "health_cards": {"002594.SZ": {"status": "WATCH_NEEDS_CHECK"}},
            "sector_funnel": {"sectors": [{"rows": []}], "pilot_only": [{"code": "002048.SZ"}]},
        },
        {
            "schema": "idea005.workbench@0.1",
            "status": "PROPOSED",
            "stocks": {
                "002594.SZ": {
                    "branch_c": {
                        "status": "FEASIBLE_BAND",
                        "overlap_status": "OVERLAPPING_INCONCLUSIVE",
                    },
                    "branch_b": {
                        "sue": {"latest": {"sue": 0.48}},
                        "car": {"summary": {"mean_car": -0.0301}},
                    },
                }
            },
        },
    )
    assert adapted["status"] == "LOADED"
    assert adapted["sources"]["idea001_stock_selector"]["symbols"] == [
        "002048.SZ",
        "002594.SZ",
    ]
    assert adapted["sources"]["idea005_valuation"]["branch_c_statuses"] == {
        "002594.SZ": "FEASIBLE_BAND"
    }
    assert adapted["refs_added"] == 0
    assert adapted["evidence_status"] == "CONTEXT_ONLY_NOT_EVIDENCE"


def test_workbench_payload_is_json_serializable(payload_data: dict[str, Any]) -> None:
    encoded = json.dumps(payload_data, ensure_ascii=False)
    assert "idea009.thesis-audit-workbench@0.1" in encoded


# ---------------------------------------------------------------------------
# Gate 2 research-proposal adapter (2 additional tests)
# ---------------------------------------------------------------------------


def test_gate2_adapter_blocks_failed_citation_and_orders_voi() -> None:
    gate2_payload: dict[str, Any] = {
        "symbol": "002594.SZ",
        "report_period": "2026Q3",
        "stance": "BULLISH",
        "suggested_action": "BUY",
        "claims": [
            {
                "metric_key": "revenue",
                "statement": "2026Q3累计营业收入5663.04亿元",
                "cited_value": "566303672000",
                "page": 2,
                "quote": "566,303,672,000.00",
            },
            {
                "metric_key": "net_profit",
                "statement": "单季归母净利同比增长28.08%",
                "cited_value": "28.08%",
                "page": 2,
                "quote": "同比增长28.08%",
            },
        ],
        "bullish_points": [
            "单季归母净利同比增长28.08%",
            "海外销量超预期",
        ],
        "risk_points": [
            "行业价格竞争可能压缩毛利率",
            "海外关税进一步恶化",
        ],
        "citation_check_passed": False,
        "citation_warnings": ["Unverified metric_key cited: 'made_up'"],
    }

    result = wb.audit_gate2_research_proposal(gate2_payload, as_of_date=date(2026, 12, 15))

    assert result["schema"] == "module3.thesis-audit.gate2@0.1"
    assert result["status"] == "PROPOSED"
    assert result["authority"] is False
    assert result["formal_proof"] is False
    assert result["investment_value"] == "UNKNOWN"
    assert result["citation_check_passed"] is False
    assert result["citation_warnings"] == ["Unverified metric_key cited: 'made_up'"]
    assert result["audit_status"] == "RED"
    assert result["pit_assumed"] is False
    assert result["pit_basis"] == "NO_CITED_CLAIMS"

    blocked = cast(list[dict[str, Any]], result["blocked_traps"])
    assert blocked
    assert all(item["status"] in {"UNSUPPORTED_ASSERTION", "PIT_VIOLATION"} for item in blocked)
    statuses = cast(dict[str, str], result["claim_statuses"])
    assert statuses["002594.SZ:gate2:fact:0"] == "UNSUPPORTED_ASSERTION"
    assert statuses["002594.SZ:gate2:fact:1"] == "UNSUPPORTED_ASSERTION"

    assumptions = cast(list[dict[str, Any]], result["unverified_assumptions"])
    assert {item["statement"] for item in assumptions} == {
        "海外销量超预期",
        "行业价格竞争可能压缩毛利率",
        "海外关税进一步恶化",
    }
    questions = cast(list[dict[str, Any]], result["top_voi_questions"])
    assert 1 <= len(questions) <= 5
    assert [item["priority"] for item in questions] == list(range(1, len(questions) + 1))
    assert all(item["voi_basis"] == "ORDINAL_IMPACT_VS_COST" for item in questions)
    assert all(item["currency_utility"] == "UNKNOWN" for item in questions)
    assert questions[0]["impact"] == "HIGH"
    assert json.dumps(result, ensure_ascii=False).startswith("{")


def test_gate2_adapter_amber_assumptions_green_clean_and_red_pit() -> None:
    base_payload: dict[str, Any] = {
        "symbol": "002594.SZ",
        "report_period": "2026Q3",
        "claims": [
            {
                "metric_key": "revenue",
                "statement": "2026Q3累计营业收入5663.04亿元",
                "cited_value": "566303672000",
                "page": 2,
                "quote": "566,303,672,000.00",
            }
        ],
        "bullish_points": ["2026Q3累计营业收入5663.04亿元"],
        "risk_points": ["三季报未经审计"],
        "citation_check_passed": True,
        "citation_warnings": [],
    }

    amber = wb.audit_gate2_research_proposal(
        {**base_payload, "bullish_points": ["2026Q3累计营业收入5663.04亿元", "海外销量超预期"]},
        as_of_date=date(2026, 12, 15),
    )
    assert amber["audit_status"] == "AMBER"
    assert amber["blocked_traps"] == []
    assert amber["pit_assumed"] is True
    assert amber["pit_basis"] == "ASSUMED_AVAILABLE_AT_AUDIT_DATE"
    assert cast(dict[str, str], amber["claim_statuses"])["002594.SZ:gate2:fact:0"] == "SUPPORTED"
    assert (
        cast(dict[str, str], amber["claim_statuses"])["002594.SZ:gate2:inf_bull:0"] == "SUPPORTED"
    )
    unverified = cast(list[dict[str, Any]], amber["unverified_assumptions"])
    assert {item["statement"] for item in unverified} == {
        "海外销量超预期",
        "三季报未经审计",
    }
    questions = cast(list[dict[str, Any]], amber["top_voi_questions"])
    assert any("PIT" in item["question"] for item in questions)
    assert any("海外销量超预期" in item["question"] for item in questions)

    clean_payload = {
        **base_payload,
        "claims": [{**base_payload["claims"][0], "disclosed_at": "2026-10-30"}],
        "bullish_points": ["2026Q3累计营业收入5663.04亿元"],
        "risk_points": [],
    }
    green = wb.audit_gate2_research_proposal(clean_payload, as_of_date=date(2026, 12, 15))
    assert green["audit_status"] == "GREEN"
    assert green["blocked_traps"] == []
    assert green["unverified_assumptions"] == []
    assert green["pit_assumed"] is False
    assert green["pit_basis"] == "EXPLICIT_DISCLOSED_AT"

    pit_payload = {
        **base_payload,
        "claims": [{**base_payload["claims"][0], "disclosed_at": "2026-12-20"}],
        "bullish_points": ["2026Q3累计营业收入5663.04亿元"],
        "risk_points": [],
    }
    red_pit = wb.audit_gate2_research_proposal(pit_payload, as_of_date=date(2026, 12, 15))
    assert red_pit["audit_status"] == "RED"
    assert red_pit["pit_assumed"] is False
    assert red_pit["pit_basis"] == "EXPLICIT_DISCLOSED_AT"
    blocked = cast(list[dict[str, Any]], red_pit["blocked_traps"])
    assert any(item["status"] == "PIT_VIOLATION" for item in blocked)
    assert "002594.SZ:gate2:inf_bull:0" in cast(
        list[str], red_pit["denied_affirmative_conclusions"]
    )
