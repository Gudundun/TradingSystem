"""Inspect the actual exact Assessment consumed, without publishing business authority."""

from copy import deepcopy
from datetime import datetime
from typing import Any

from trading_system.thesis.contracts import AssessmentReader, AssessmentRef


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
        or actual["contract_version"] != "research.assessment@1"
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
