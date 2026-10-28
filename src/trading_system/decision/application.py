"""Finite explicit TEST process; no thresholds, plan economics or execution authority."""

from datetime import datetime
from typing import Any

from trading_system.decision.contracts import DecisionCommand


def evaluate(
    command: DecisionCommand,
    thesis: dict[str, Any],
    valuation: dict[str, Any] | None,
    policy: dict[str, Any],
) -> dict[str, Any]:
    declaration = command.declaration
    if (
        thesis["owner"] != "thesis"
        or thesis["contract_version"] != "thesis.version@1"
        or thesis["applicability"] != "SYNTHETIC_TEST_ONLY"
        or thesis["thesis_ref"] != command.thesis_ref.model_dump()
        or policy != thesis["policy"]
        or policy["policy_snapshot_ref"] != command.policy_context_ref.model_dump()
        or policy["decision"]["outcome"] != "PASS"
    ):
        raise ValueError("Exact synthetic Thesis and allowed frozen Policy required")
    refs = [r.model_dump() for r in declaration.basis_refs]
    if (
        len({(r["object_id"], r["version"]) for r in refs}) != len(refs)
        or any(r not in thesis["evidence_refs"] for r in refs)
        or declaration.readiness != "READY"
        or not declaration.challenge_checked
    ):
        raise ValueError("Unknown/blocked/unchecked declarations cannot complete Decision")
    necessity = thesis["valuation_requirement"]["necessity"]
    valuation_refs: list[dict[str, str]] = []
    if necessity == "REQUIRED":
        if (
            valuation is None
            or command.valuation_branch_ref is None
            or valuation["branch_ref"] != command.valuation_branch_ref.model_dump()
            or valuation["requirement_ref"] != thesis["valuation_requirement"]["requirement_ref"]
            or not valuation["business_completed"]
            or valuation["outcome"] not in {"FORMED", "BUSINESS_NOT_ESTIMABLE"}
            or (valuation["outcome"] == "FORMED") != (valuation["result_ref"] is not None)
        ):
            raise ValueError("Exact completed Valuation Branch required")
        valuation_refs = [valuation["branch_ref"]]
        if valuation["result_ref"] is not None:
            valuation_refs.append(valuation["result_ref"])
    elif necessity != "NOT_REQUIRED" or valuation is not None or command.valuation_branch_ref:
        raise ValueError("Unknown necessity or unrelated valuation refused")
    candidate = command.candidate
    if candidate is not None and (
        candidate.thesis_ref.model_dump() != thesis["thesis_ref"]
        or [r.model_dump() for r in candidate.valuation_refs] != valuation_refs
        or candidate.instrument != thesis["input_dimensions"]["scope"]["instrument"]
        or candidate.policy_context_ref.model_dump() != command.policy_context_ref.model_dump()
        or candidate.portfolio_context_ref != command.portfolio_context.context_ref
        or candidate.expires_at != command.expires_at
    ):
        raise ValueError("Candidate must preserve exact consumed scope/refs/expiry")
    return {
        "owner": "decision",
        "contract_version": "decision.result@1",
        "decision_ref": {"object_id": command.decision_id, "version": "1"},
        "applicability": "SYNTHETIC_TEST_ONLY",
        "business_outcome": command.outcome,
        "business_completed": True,
        "thesis_ref": thesis["thesis_ref"],
        "valuation_refs": valuation_refs,
        "policy_context_ref": command.policy_context_ref.model_dump(),
        "portfolio_context": command.portfolio_context.model_dump(),
        "declaration": declaration.model_dump(),
        "rationale": declaration.business_reason,
        "expires_at": command.expires_at.isoformat(),
        "upstream_status": {
            key: thesis[key]
            for key in (
                "validity",
                "readiness",
                "consumer_acceptance",
                "real_strict_pit",
                "investment_value",
            )
        },
        "gateway": thesis["gateway"],
        "proposal": None
        if candidate is None
        else {
            "owner": "decision",
            "contract_version": "decision.proposal@1",
            "proposal_ref": {"object_id": command.decision_id + ":proposal", "version": "1"},
            "executable": False,
            "candidate": candidate.model_dump(mode="json"),
        },
        "real_investment_eligibility": "UNKNOWN",
        "investment_value": "UNKNOWN",
    }


def check_expiry(command: DecisionCommand, now: datetime) -> None:
    if command.expires_at <= now:
        raise ValueError("Expired TEST Decision declaration")
