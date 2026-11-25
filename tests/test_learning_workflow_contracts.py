"""Formal command rejection and stable business identities, without database access."""

from copy import deepcopy
from typing import Any
from uuid import uuid4

import pytest

from tests.test_learning_review import vectors
from trading_system.learning.publication.infrastructure import business_key
from trading_system.learning.workflow_contracts import DEFINITION, parse


def review_operation() -> dict[str, Any]:
    _, review, _ = vectors()
    return {
        "contract_version": DEFINITION,
        "applicability": "SYNTHETIC_TEST_ONLY",
        "operation_id": str(uuid4()),
        "kind": "REVIEW",
        "horizon": None,
        "horizon_ref": {"object_id": str(uuid4()), "version": "1"},
        "predecessor_ref": None,
        "review": review.model_dump(mode="json"),
        "source_review_ref": None,
        "change_kind": None,
        "reason": None,
    }


def test_same_business_inputs_cannot_gain_another_identity_by_changing_operation_id() -> None:
    original = review_operation()
    copy = {**original, "operation_id": str(uuid4())}
    assert business_key(parse(copy)) == business_key(parse(original))
    changed = deepcopy(copy)
    changed["review"]["end_market_ref"]["object_id"] = "another-exact-market-snapshot"
    assert business_key(parse(changed)) != business_key(parse(original))


@pytest.mark.parametrize(
    "field,value",
    [
        ("horizon_ref", None),
        ("horizon_ref", {"object_id": "unversioned", "version": "latest"}),
        ("reason", "Unrelated proposal payload"),
        ("kind", "ACTIVATE"),
        ("applicability", "PRODUCTION"),
        ("activate", True),
    ],
)
def test_reject_artifact_only_weak_refs_activation_and_mixed_commands(
    field: str, value: Any
) -> None:
    command = review_operation()
    command[field] = value
    with pytest.raises(ValueError):
        parse(command)


def test_revised_horizon_requires_authoritative_predecessor() -> None:
    horizon, _, _ = vectors()
    command = review_operation()
    command.update(
        kind="DECLARE", horizon_ref=None, review=None, horizon=horizon.model_dump(mode="json")
    )
    assert parse(command).kind == "DECLARE"
    command["horizon"].update(version=2, supersedes_key="sha256/aa/" + "a" * 64)
    with pytest.raises(ValueError, match="Exact fields"):
        parse(command)
    command["predecessor_ref"] = {"object_id": str(uuid4()), "version": "1"}
    assert parse(command).kind == "DECLARE"
