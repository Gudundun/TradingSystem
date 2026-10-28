"""Decision is an explicit TEST business outcome, never a fallback for failure."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from trading_system.decision.application import check_expiry, evaluate
from trading_system.decision.infrastructure import parse


def inputs() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    ref = {"object_id": "thesis", "version": "1"}
    basis = [{"object_id": "evidence", "version": "3"}]
    policy = {
        "policy_snapshot_ref": {"object_id": "policy", "version": "1"},
        "decision": {"outcome": "PASS"},
    }
    thesis = {
        "owner": "thesis",
        "contract_version": "thesis.version@1",
        "applicability": "SYNTHETIC_TEST_ONLY",
        "thesis_ref": ref,
        "policy": policy,
        "evidence_refs": basis,
        "valuation_requirement": {"necessity": "NOT_REQUIRED"},
        "input_dimensions": {"scope": {"instrument": "TEST:002594.SZ"}},
        "gateway": {"request_id": "fake-request", "call_id": "fake-call"},
        **dict.fromkeys(
            ("validity", "readiness", "consumer_acceptance", "real_strict_pit", "investment_value"),
            "UNKNOWN",
        ),
    }
    command = {
        "provenance": "SYNTHETIC_TEST",
        "decision_id": "decision",
        "thesis_ref": ref,
        "valuation_branch_ref": None,
        "policy_context_ref": policy["policy_snapshot_ref"],
        "portfolio_context": {
            "context_ref": {"object_id": "test-context", "version": "1"},
            "kind": "SYNTHETIC_NON_PORTFOLIO_STATE",
            "description": "No actual portfolio state is provided",
        },
        "declaration": {
            "kind": "SYNTHETIC_OPERATOR_ASSERTION",
            "actor": "TEST:operator",
            "readiness": "READY",
            "support": ["Synthetic opportunity not supported"],
            "counter_evidence": ["Synthetic case lacks catalyst"],
            "challenge_checked": True,
            "basis_refs": basis,
            "business_reason": "Synthetic opportunity lacks a catalyst; wait",
        },
        "outcome": "NO_ACTION",
        "expires_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
        "candidate": None,
    }
    return command, thesis, policy


def test_no_action_preserves_unknown_and_actual_business_reason() -> None:
    command, thesis, policy = inputs()
    original = deepcopy(thesis)
    result = evaluate(parse(command), thesis, None, policy)
    assert result["business_completed"] and result["business_outcome"] == "NO_ACTION"
    assert result["rationale"] == command["declaration"]["business_reason"]
    assert result["upstream_status"]["readiness"] == "UNKNOWN"
    assert result["proposal"] is None and thesis == original


@pytest.mark.parametrize(
    "change",
    [
        {"readiness": "UNKNOWN"},
        {"readiness": "BLOCKED"},
        {"challenge_checked": False},
        {"business_reason": " "},
        {"support": []},
        {"counter_evidence": [" "]},
        {"basis_refs": [{"object_id": "absent", "version": "1"}]},
    ],
)
def test_unknown_or_missing_business_basis_never_becomes_no_action(change: dict[str, Any]) -> None:
    command, thesis, policy = inputs()
    command["declaration"].update(change)
    with pytest.raises(ValueError):
        evaluate(parse(command), thesis, None, policy)


def test_expiry_and_unknown_requirement_fail_closed() -> None:
    command, thesis, policy = inputs()
    parsed = parse(command)
    with pytest.raises(ValueError):
        check_expiry(parsed, parsed.expires_at)
    thesis["valuation_requirement"]["necessity"] = "UNKNOWN_REQUIREMENT"
    with pytest.raises(ValueError):
        evaluate(parsed, thesis, None, policy)


@pytest.mark.parametrize("outcome", ["FAILED", "NOT_RUN", "FORMED", "BUSINESS_NOT_ESTIMABLE"])
def test_required_valuation_is_exact_and_completed(outcome: str) -> None:
    command, thesis, policy = inputs()
    branch_ref = {"object_id": "branch", "version": "1"}
    requirement_ref = {"object_id": "requirement", "version": "1"}
    command["valuation_branch_ref"] = branch_ref
    thesis["valuation_requirement"] = {"necessity": "REQUIRED", "requirement_ref": requirement_ref}
    valuation = {
        "branch_ref": branch_ref,
        "requirement_ref": requirement_ref,
        "business_completed": outcome in {"FORMED", "BUSINESS_NOT_ESTIMABLE"},
        "outcome": outcome,
        "result_ref": {"object_id": "result", "version": "1"} if outcome == "FORMED" else None,
    }
    if valuation["business_completed"]:
        result = evaluate(parse(command), thesis, valuation, policy)
        assert result["valuation_refs"][0] == branch_ref
        valuation["requirement_ref"] = {"object_id": "wrong", "version": "1"}
    with pytest.raises(ValueError):
        evaluate(parse(command), thesis, valuation, policy)


def test_candidate_cannot_be_added_to_no_action_or_omit_proposal() -> None:
    command, _, _ = inputs()
    command["outcome"] = "PROPOSAL"
    with pytest.raises(ValueError):
        parse(command)
