"""Inspect the actual exact Assessment consumed, without publishing business authority."""

from copy import deepcopy
from datetime import datetime
from typing import Any

from trading_system.thesis.contracts import AssessmentReader, AssessmentRef, ThesisCommand


def aware(value: str) -> datetime:
    result = datetime.fromisoformat(value)
    if result.utcoffset() is None:
        raise ValueError("Aware time required")
    return result


def inspect_assessment(
    reader: AssessmentReader,
    transaction: object,
    ref: AssessmentRef,
    *,
    environment: str,
    instrument: str,
    period: str,
    as_of: str,
    cutoff_at: str,
) -> dict[str, Any]:
    """Read-only TEST diagnostic, never input acceptance for a new publication.

    No freshness threshold, investment hypothesis, mapping or permission is inferred.
    This slice only inspects the original frozen time boundary; a newer decision
    time needs its own policy and input qualification, outside this interface.
    """
    if environment != "TEST":
        raise ValueError("Synthetic TEST required")
    if not instrument or not period or aware(cutoff_at) > aware(as_of):
        raise ValueError("Explicit scope and valid time boundary required")
    actual = deepcopy(reader.thesis_assessment(transaction, ref.model_dump()))
    if (
        actual["assessment_ref"] != ref.model_dump()
        or actual["owner"] != "research"
        or actual["contract_version"] not in {"research.assessment@1", "research.assessment@2"}
        or actual["applicability"] != "SYNTHETIC_TEST_ONLY"
        or actual["scope"] != {"instrument": instrument, "period": period}
        or aware(actual["as_of"]) != aware(as_of)
        or aware(actual["cutoff_at"]) != aware(cutoff_at)
        or aware(actual["generated_at"]) < aware(as_of)
    ):
        raise ValueError("Exact synthetic Assessment scope/time required")
    return {
        "diagnostic_version": "thesis.input-inspection@1",
        "authority": False,
        "environment": "TEST",
        "assessment_ref": ref.model_dump(),
        # A copy of this invocation's actual port return, not a committed Snapshot.
        "actual_consumption": actual,
        "dimensions": {
            "scope": actual["scope"],
            "validity": {
                "research_validity": actual["validity"],
                "scope": actual["validity_scope"],
                "thesis_validity": "UNKNOWN",
                "reason": "Research validity does not establish Thesis validity",
            },
            "applicability": {
                "research_applicability": actual["applicability"],
                "real_applicability": "UNKNOWN",
                "reason": "Synthetic scope is not real research qualification",
            },
            "subject_mapping": {
                "state": "UNKNOWN",
                "reason": "T08 provides no exact Subject mapping authority",
            },
            "instrument_mapping": {
                "observed_instrument": actual["scope"]["instrument"],
                "state": "UNKNOWN",
                "reason": "Scope identifier does not prove Subject to Instrument mapping",
            },
            "pit": {
                "as_of": actual["as_of"],
                "cutoff_at": actual["cutoff_at"],
                "real_strict_pit": actual["real_strict_pit"],
                "reason": "Owner replays frozen inputs; real Strict PIT is unproven",
            },
            "missing": actual["unknowns"],
            "stale": {
                "state": "UNKNOWN",
                "reason": "No adopted freshness policy or expiry threshold",
            },
            "conflict": actual["contradictions"],
        },
        "consumer_acceptance": "UNKNOWN",
        "consumer_acceptance_reason": "Inspection grants no downstream publication eligibility",
    }


def record_declarations(command: ThesisCommand, inspection: dict[str, Any]) -> dict[str, Any]:
    """Record explicit TEST declarations; evidence linkage does not prove entailment."""
    assessment = inspection["actual_consumption"]
    refs = [ref.model_dump() for ref in command.basis_refs]
    if (
        command.assessment_ref.model_dump() != assessment["assessment_ref"]
        or len({(ref["object_id"], ref["version"]) for ref in refs}) != len(refs)
        or any(ref not in assessment["evidence_refs"] for ref in refs)
    ):
        raise ValueError("Unique exact basis refs from consumed Assessment required")
    requirement = {
        "owner": "valuation",
        "contract_version": "valuation.requirement@1",
        "requirement_ref": {"object_id": command.thesis_id + ":requirement", "version": "1"},
        "thesis_ref": {"object_id": command.thesis_id, "version": "1"},
        "necessity": command.requirement,
        "reason": command.requirement_reason,
        "basis_refs": refs,
        "basis_kind": "EXPLICIT_SYNTHETIC_DECLARATION",
        "actor": command.actor,
        "basis_truth": "UNVERIFIED",
        "applicability": "SYNTHETIC_TEST_ONLY",
    }
    return {
        "owner": "thesis",
        "contract_version": "thesis.version@1",
        "thesis_ref": {"object_id": command.thesis_id, "version": "1"},
        "applicability": "SYNTHETIC_TEST_ONLY",
        "assessment_ref": assessment["assessment_ref"],
        "evidence_refs": assessment["evidence_refs"],
        "context_ref": assessment["context_ref"],
        "policy": assessment["policy"],
        "gateway": {
            "request_id": assessment["model_request_id"],
            "call_id": assessment["model_call_id"],
        },
        "as_of": assessment["as_of"],
        "cutoff_at": assessment["cutoff_at"],
        "trace_id": assessment["trace_id"],
        "hypothesis": {
            "text": command.hypothesis,
            "actor": command.actor,
            "kind": "EXPLICIT_SYNTHETIC_DECLARATION",
            "truth": "UNVERIFIED",
            "basis_refs": refs,
        },
        "validity": "UNKNOWN",
        "readiness": "UNKNOWN",
        "conclusion": "UNKNOWN",
        "consumer_acceptance": "UNKNOWN",
        "input_dimensions": inspection["dimensions"],
        "valuation_requirement": requirement,
        "valuation_execution": "NOT_RUN",
        "valuation_business_completed": False,
        "valuation_branch_ref": None,
        "valuation_result_ref": None,
        "valuation_model_run_ref": None,
        "real_byd": "UNKNOWN",
        "real_strict_pit": "UNKNOWN",
        "investment_value": "UNKNOWN",
    }
