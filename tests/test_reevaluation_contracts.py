"""T15 pure Reevaluation contract tests: synthetic values, no PostgreSQL or storage."""

from copy import deepcopy
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from trading_system.workflow.reevaluation_contracts import (
    DEFINITION,
    FILL_RESULT_CONTRACT,
    OPERATION,
    STALE_REASON,
    ReevaluationCommand,
    validate_replacement,
)

REEVALUATION_ID = "0f0e0d0c-0b0a-4a49-8b8c-8d8e8f909192"
EXECUTION_ID = "1a1b1c1d-1e1f-4a2b-9c3d-4e5f60718293"
OTHER_EXECUTION_ID = "6f607182-93a4-4b5c-8d6e-7f8091a2b3c4"
OLD_PLAN_ID = "2b2c2d2e-2f30-4b3c-8d4e-5f60718293a4"
NEW_PLAN_ID = "3c3d3e3f-4051-4c5d-9e6f-708192a3b4c5"
OLD_DECISION_ID = "4d4e4f50-5162-4d6e-8f70-8192a3b4c5d6"
NEW_DECISION_ID = "5e5f6071-6273-4e7f-9071-8293a4b5c6d7"
STATE_ID = "SYNTHETIC-PORTFOLIO-RUN"
INSTRUMENT = "002594.SZ"
NOW = datetime(2026, 10, 30, 1, 0, tzinfo=UTC)
EXPIRY = datetime(2026, 12, 31, 7, 0, tzinfo=UTC)
COMMAND_FIELDS = {
    "contract_version",
    "applicability",
    "reevaluation_id",
    "execution_ref",
    "decision",
    "construction",
}


def candidate_payload(**changes: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "contract_version": "decision.candidate@1",
        "applicability": "SYNTHETIC_TEST_ONLY",
        "instrument": INSTRUMENT,
        "direction": "BUY",
        "thesis_ref": {"object_id": "thesis-1", "version": "1"},
        "valuation_refs": [],
        "conviction": "MEDIUM",
        "confidence": "LOW",
        "expires_at": EXPIRY,
        "key_unknowns": [],
        "invalidation_conditions": ["SYNTHETIC invalidation"],
        "rationale": "SYNTHETIC reevaluation candidate",
        "portfolio_context_ref": {"object_id": "portfolio-context", "version": "1"},
        "policy_context_ref": {"object_id": "policy-context", "version": "1"},
    }
    return {**payload, **changes}


def decision_payload(**changes: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "provenance": "SYNTHETIC_TEST",
        "decision_id": NEW_DECISION_ID,
        "thesis_ref": {"object_id": "thesis-1", "version": "1"},
        "valuation_branch_ref": None,
        "policy_context_ref": {"object_id": "policy-context", "version": "1"},
        "portfolio_context": {
            "context_ref": {"object_id": "portfolio-context", "version": "1"},
            "kind": "SYNTHETIC_NON_PORTFOLIO_STATE",
            "description": "SYNTHETIC non-portfolio TEST state",
        },
        "declaration": {
            "kind": "SYNTHETIC_OPERATOR_ASSERTION",
            "actor": "SYNTHETIC-OPERATOR",
            "readiness": "READY",
            "support": ["SYNTHETIC support"],
            "counter_evidence": [],
            "challenge_checked": True,
            "basis_refs": [{"object_id": "thesis-1", "version": "1"}],
            "business_reason": "SYNTHETIC stale price requires explicit reevaluation",
        },
        "outcome": "PROPOSAL",
        "expires_at": EXPIRY,
        "candidate": candidate_payload(),
    }
    return {**payload, **changes}


def construction_payload(**changes: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "contract_version": "pcr.construct@1",
        "applicability": "SYNTHETIC_TEST_ONLY",
        "plan_id": NEW_PLAN_ID,
        "candidate_ref": {"object_id": NEW_DECISION_ID + ":proposal", "version": "1"},
        "market_ref": {"object_id": "market-snapshot", "version": "1"},
        "state_ref": {"object_id": STATE_ID, "version": 0},
        "policy_snapshot_ref": {"object_id": "portfolio-policy", "version": "1"},
        "expected_base_version": {"portfolio_state_version": 0, "plan_version": 0},
        "declaration": {
            "kind": "SYNTHETIC_OPERATOR_ASSERTION",
            "actor": "SYNTHETIC-OPERATOR",
            "input_acceptance": "SYNTHETIC_ENGINEERING_ONLY",
            "operational_exposure": "NONE_CONFIRMED",
        },
        "method": "pcr.single-buy-genesis@1",
        "as_of": NOW,
    }
    return {**payload, **changes}


def reevaluation_payload(**changes: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "contract_version": DEFINITION,
        "applicability": "SYNTHETIC_TEST_ONLY",
        "reevaluation_id": REEVALUATION_ID,
        "execution_ref": {"object_id": EXECUTION_ID, "version": "1"},
        "decision": decision_payload(),
        "construction": construction_payload(),
    }
    return {**payload, **changes}


def command(**changes: Any) -> ReevaluationCommand:
    return ReevaluationCommand.model_validate(reevaluation_payload(**changes))


def execution_payload(**changes: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "contract_version": FILL_RESULT_CONTRACT,
        "owner": "execution",
        "applicability": "SYNTHETIC_TEST_ONLY",
        "reasons": [STALE_REASON],
        "outcome": "REJECTED",
        "execution_success": False,
        "fill_count": 0,
        "authorization_consumed": False,
        "published_at": "2026-10-30T00:00:00+00:00",
        "fill": None,
        "already_filled_ref": None,
        "real_execution_eligibility": "UNKNOWN",
        "execution_ref": {"object_id": EXECUTION_ID, "version": "1"},
    }
    return {**payload, **changes}


def authorization_payload(**changes: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "contract_version": "approval.target-opening-authorization@2",
        "owner": "approval",
        "authorization_ref": {"object_id": OLD_DECISION_ID + ":authorization", "version": "2"},
        "decision_ref": {"object_id": OLD_DECISION_ID, "version": "1"},
        "operator": "SYNTHETIC-OPERATOR",
        "approval_path": "AUTO",
        "plan_ref": {"object_id": OLD_PLAN_ID, "version": "1"},
        "action_ref": {"object_id": OLD_PLAN_ID + ":action", "version": "1"},
        "state_ref": {"object_id": STATE_ID, "version": 0},
        "action_scope": {"instrument": INSTRUMENT, "direction": "BUY", "shares": 26},
        "mode": {"environment": "TEST", "portfolio_mode": "SHADOW", "approval_path": "AUTO"},
        "applicability": "SYNTHETIC_TEST_ONLY",
    }
    return {**payload, **changes}


def source(**changes: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "execution": execution_payload(),
        "authorization": authorization_payload(),
        "old_decision_id": OLD_DECISION_ID,
    }
    return {**payload, **changes}


def test_constants_are_the_frozen_main_contract() -> None:
    assert DEFINITION == "main.reevaluation@1"
    assert OPERATION == "main.reevaluation"
    assert STALE_REASON == "STALE_REQUIRES_REEVALUATION"


def test_valid_replacement_is_accepted_and_immutable() -> None:
    value = command()
    assert value.contract_version == "main.reevaluation@1"
    assert value.applicability == "SYNTHETIC_TEST_ONLY"
    assert set(value.model_dump()) == COMMAND_FIELDS
    validate_replacement(value, source())
    with pytest.raises(ValidationError):
        value.__setattr__("applicability", "REAL")


def test_validation_is_pure_and_does_not_mutate_inputs() -> None:
    value = command()
    supplied = source()
    before = deepcopy(supplied)
    validate_replacement(value, supplied)
    assert supplied == before
    assert value == command()


def test_repeated_pure_stale_reason_is_accepted() -> None:
    validate_replacement(
        command(),
        source(execution=execution_payload(reasons=[STALE_REASON, STALE_REASON])),
    )


@pytest.mark.parametrize(
    "reason",
    [
        "AUTHORIZATION_OUTSIDE_EXCLUSIVE_WINDOW",
        "AUTHORIZATION_CURRENT_CHECK_REJECTED",
        "NO_LEGAL_PRICE",
        "PRICE_NOT_ACTUALLY_AVAILABLE",
        "TARGET_OPENING_CONFLICT",
        "ACTION_APPLICABILITY_CONFLICT",
    ],
)
def test_any_second_reason_is_not_routed_to_reevaluation(reason: str) -> None:
    with pytest.raises(ValueError, match="pure stale"):
        validate_replacement(
            command(),
            source(execution=execution_payload(reasons=[STALE_REASON, reason])),
        )


@pytest.mark.parametrize("reasons", [[], None, STALE_REASON, [STALE_REASON, ""]])
def test_reasons_must_be_a_nonempty_list(reasons: object) -> None:
    with pytest.raises(ValueError, match="pure stale"):
        validate_replacement(command(), source(execution=execution_payload(reasons=reasons)))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("owner", "main"),
        ("contract_version", "execution.fill-result@2"),
        ("applicability", "REAL"),
        ("outcome", "FILLED"),
        ("execution_success", True),
        ("execution_success", 0),
        ("fill_count", 1),
        ("fill_count", False),
        ("authorization_consumed", True),
        ("authorization_consumed", 0),
        ("fill", {"contract_version": "execution.fill-fact@1"}),
    ],
)
def test_execution_fact_must_be_an_exact_rejected_zero_fill(field: str, value: Any) -> None:
    with pytest.raises(ValueError, match="rejected Fill fact"):
        validate_replacement(command(), source(execution=execution_payload(**{field: value})))


@pytest.mark.parametrize(
    "ref",
    [
        {"object_id": OTHER_EXECUTION_ID, "version": "1"},
        {"object_id": EXECUTION_ID, "version": "2"},
    ],
)
def test_execution_ref_must_be_the_exact_fill_result(ref: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="exactly the verified Fill"):
        validate_replacement(command(), source(execution=execution_payload(execution_ref=ref)))


def test_command_requires_exact_fill_result_version() -> None:
    with pytest.raises(ValidationError, match="Fill result version 1"):
        command(execution_ref={"object_id": EXECUTION_ID, "version": "2"})


@pytest.mark.parametrize(
    "mode",
    [
        {"environment": "DEV", "portfolio_mode": "SHADOW"},
        {"environment": "PROD", "portfolio_mode": "SHADOW"},
        {"environment": "TEST", "portfolio_mode": "REAL"},
        {"environment": "TEST"},
        {},
        None,
        "TEST",
    ],
)
def test_only_test_shadow_authorization_is_replaced(mode: object) -> None:
    with pytest.raises(ValueError):
        validate_replacement(command(), source(authorization=authorization_payload(mode=mode)))


def test_explicit_execution_mode_cannot_widen_shadow() -> None:
    mode = {**authorization_payload()["mode"], "execution_mode": "LIVE_MANUAL"}
    with pytest.raises(ValueError, match="SHADOW execution"):
        validate_replacement(command(), source(authorization=authorization_payload(mode=mode)))
    shadow = {**authorization_payload()["mode"], "execution_mode": "SHADOW"}
    validate_replacement(command(), source(authorization=authorization_payload(mode=shadow)))


def test_plan_identity_must_be_new() -> None:
    data = reevaluation_payload()
    data["construction"]["plan_id"] = OLD_PLAN_ID
    with pytest.raises(ValueError, match="new Plan identity"):
        validate_replacement(ReevaluationCommand.model_validate(data), source())


def test_decision_identity_must_be_new_when_old_identity_is_supplied() -> None:
    data = reevaluation_payload()
    data["decision"]["decision_id"] = OLD_DECISION_ID
    data["construction"]["candidate_ref"] = {
        "object_id": OLD_DECISION_ID + ":proposal",
        "version": "1",
    }
    with pytest.raises(ValueError, match="new Decision identity"):
        validate_replacement(ReevaluationCommand.model_validate(data), source())


def test_old_identity_is_not_guessed_without_an_explicit_source_value() -> None:
    data = reevaluation_payload()
    data["decision"]["decision_id"] = OLD_DECISION_ID
    data["construction"]["candidate_ref"] = {
        "object_id": OLD_DECISION_ID + ":proposal",
        "version": "1",
    }
    supplied = source()
    del supplied["old_decision_id"]
    validate_replacement(ReevaluationCommand.model_validate(data), supplied)


@pytest.mark.parametrize("old", ["", " ", 123])
def test_supplied_old_identity_must_be_exact(old: object) -> None:
    with pytest.raises(ValueError, match="old candidate Decision"):
        validate_replacement(command(), source(old_decision_id=old))


@pytest.mark.parametrize(
    "ref",
    [
        {"object_id": OLD_DECISION_ID + ":proposal", "version": "1"},
        {"object_id": NEW_DECISION_ID, "version": "1"},
        {"object_id": NEW_DECISION_ID + ":proposal", "version": "2"},
    ],
)
def test_construction_consumes_exactly_the_new_proposal(ref: dict[str, str]) -> None:
    data = reevaluation_payload()
    data["construction"]["candidate_ref"] = ref
    with pytest.raises(ValidationError):
        ReevaluationCommand.model_validate(data)


def test_instrument_must_match_the_original_scope() -> None:
    data = reevaluation_payload()
    data["decision"]["candidate"]["instrument"] = "000001.SZ"
    with pytest.raises(ValueError, match="original instrument"):
        validate_replacement(ReevaluationCommand.model_validate(data), source())


def test_authorization_direction_cannot_reverse() -> None:
    auth = authorization_payload()
    auth["action_scope"] = {**auth["action_scope"], "direction": "SELL"}
    with pytest.raises(ValueError, match="original instrument"):
        validate_replacement(command(), source(authorization=auth))


@pytest.mark.parametrize("direction", ["SELL", "HOLD"])
def test_candidate_direction_is_only_buy(direction: str) -> None:
    data = reevaluation_payload()
    data["decision"]["candidate"]["direction"] = direction
    with pytest.raises(ValidationError, match="Genesis BUY"):
        ReevaluationCommand.model_validate(data)


def test_state_must_be_the_exact_original() -> None:
    auth = authorization_payload()
    auth["state_ref"] = {"object_id": "ANOTHER-PORTFOLIO-RUN", "version": 0}
    with pytest.raises(ValueError, match="exact original PortfolioState"):
        validate_replacement(command(), source(authorization=auth))


@pytest.mark.parametrize("version", [1, "0", False])
def test_construction_state_version_must_be_integer_zero(version: object) -> None:
    data = reevaluation_payload()
    data["construction"]["state_ref"] = {"object_id": STATE_ID, "version": version}
    with pytest.raises(ValidationError):
        ReevaluationCommand.model_validate(data)


@pytest.mark.parametrize("field", ["plan_ref", "action_ref", "state_ref"])
def test_authorization_must_carry_exact_refs(field: str) -> None:
    auth = authorization_payload()
    del auth[field]
    with pytest.raises(ValueError):
        validate_replacement(command(), source(authorization=auth))


def test_authorization_must_carry_the_action_scope() -> None:
    auth = authorization_payload()
    del auth["action_scope"]
    with pytest.raises(ValueError, match="action scope"):
        validate_replacement(command(), source(authorization=auth))


@pytest.mark.parametrize("field", sorted(COMMAND_FIELDS))
def test_every_frozen_field_is_required(field: str) -> None:
    data = reevaluation_payload()
    del data[field]
    with pytest.raises(ValidationError):
        ReevaluationCommand.model_validate(data)


@pytest.mark.parametrize(
    "change",
    [
        {"contract_version": "main.reevaluation@2"},
        {"applicability": "REAL"},
        {"applicability": "synthetic_test_only"},
        {"reevaluation_id": "not-a-uuid"},
        {"reevaluation_id": REEVALUATION_ID.upper()},
        {"reevaluation_id": "reevaluation-1"},
        {"extra": "value"},
    ],
)
def test_contract_literals_identity_and_extra_fields_are_frozen(
    change: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        command(**change)


def test_extra_nested_fields_are_refused() -> None:
    data = reevaluation_payload()
    data["decision"]["declaration"]["audit_note"] = "extra"
    with pytest.raises(ValidationError):
        ReevaluationCommand.model_validate(data)
    other = reevaluation_payload()
    other["construction"]["declaration"]["audit_note"] = "extra"
    with pytest.raises(ValidationError):
        ReevaluationCommand.model_validate(other)


def test_extra_source_keys_are_refused() -> None:
    with pytest.raises(ValueError, match="source"):
        validate_replacement(command(), source(fresh_price="12.001"))


def test_no_action_is_a_formal_reevaluation_without_construction() -> None:
    data = reevaluation_payload()
    data["decision"]["outcome"] = "NO_ACTION"
    data["decision"]["candidate"] = None
    data["construction"] = None
    value = ReevaluationCommand.model_validate(data)
    validate_replacement(value, source())
    assert value.construction is None


def test_no_action_cannot_carry_a_construction_request() -> None:
    data = reevaluation_payload()
    data["decision"].update(outcome="NO_ACTION", candidate=None)
    with pytest.raises(ValidationError, match="NO_ACTION"):
        ReevaluationCommand.model_validate(data)


def test_proposal_still_requires_exact_construction() -> None:
    with pytest.raises(ValidationError):
        command(construction=None)


def test_no_action_cannot_smuggle_a_candidate() -> None:
    data = reevaluation_payload()
    data["decision"]["outcome"] = "NO_ACTION"
    with pytest.raises(ValidationError, match="Only PROPOSAL carries a candidate"):
        ReevaluationCommand.model_validate(data)


def test_naive_decision_expiry_is_refused() -> None:
    data = reevaluation_payload()
    data["decision"]["expires_at"] = datetime(2026, 12, 31)
    with pytest.raises(ValidationError, match="aware expiry"):
        ReevaluationCommand.model_validate(data)


def test_naive_construction_cutoff_is_refused() -> None:
    data = reevaluation_payload()
    data["construction"]["as_of"] = datetime(2026, 10, 30)
    with pytest.raises(ValidationError, match="Timezone-aware construction"):
        ReevaluationCommand.model_validate(data)


def test_naive_candidate_expiry_is_refused() -> None:
    data = reevaluation_payload()
    data["decision"]["candidate"]["expires_at"] = datetime(2026, 12, 31)
    with pytest.raises(ValidationError, match="Timezone-aware expires_at"):
        ReevaluationCommand.model_validate(data)
