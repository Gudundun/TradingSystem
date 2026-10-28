"""Declared TEST hypothesis and necessity do not become investment truth or valuation runs."""

from typing import Any

import pytest

from tests.test_thesis_input import REF, Reader, inspect
from trading_system.thesis.application import record_declarations
from trading_system.thesis.contracts import ThesisCommand


def command(**changes: Any) -> ThesisCommand:
    return ThesisCommand.model_validate(
        {
            "provenance": "SYNTHETIC_TEST",
            "thesis_id": "test-thesis",
            "actor": "TEST_OPERATOR",
            "assessment_ref": REF.model_dump(),
            "hypothesis": "SYNTHETIC unverified hypothesis",
            "requirement": "UNKNOWN_REQUIREMENT",
            "requirement_reason": "Explicit TEST unknown",
            "basis_refs": [{"object_id": "evidence", "version": "2"}],
            **changes,
        }
    )


@pytest.mark.parametrize("necessity", ["REQUIRED", "NOT_REQUIRED", "UNKNOWN_REQUIREMENT"])
def test_necessity_is_explicit_and_never_infers_execution_or_completion(necessity: str) -> None:
    reader = Reader()
    reader.actual.update(context_ref={"object_id": "context", "version": "1"}, model_call_id="call")
    result = record_declarations(command(requirement=necessity), inspect(reader))
    assert result["valuation_requirement"]["necessity"] == necessity
    assert result["valuation_requirement"]["basis_truth"] == "UNVERIFIED"
    assert result["valuation_requirement"]["reason"] == "Explicit TEST unknown"
    assert result["valuation_execution"] == "NOT_RUN"
    assert result["valuation_business_completed"] is False
    assert result["valuation_branch_ref"] is None
    assert result["valuation_result_ref"] is None
    assert result["valuation_model_run_ref"] is None
    assert result["hypothesis"]["truth"] == "UNVERIFIED"
    assert result["validity"] == result["readiness"] == result["conclusion"] == "UNKNOWN"
    assert result["consumer_acceptance"] == "UNKNOWN"


@pytest.mark.parametrize(
    "changes",
    [
        {"requirement": "BUSINESS_NOT_ESTIMABLE"},
        {"requirement": "FORMED"},
        {"requirement": "FAILED"},
        {"requirement": "NOT_RUN"},
        {"requirement_reason": " "},
        {"actor": " "},
        {"hypothesis": " "},
        {"basis_refs": []},
        {"method": "PE"},
        {"result": 0},
        {"provenance": "REAL"},
    ],
)
def test_unsupported_or_missing_declarations_rejected(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        command(**changes)


@pytest.mark.parametrize(
    "refs",
    [
        [{"object_id": "outside", "version": "2"}],
        [{"object_id": "evidence", "version": "1"}],
        [{"object_id": "evidence", "version": "2"}] * 2,
    ],
)
def test_basis_must_be_exact_consumed_members(refs: list[dict[str, str]]) -> None:
    with pytest.raises(ValueError):
        record_declarations(command(basis_refs=refs), inspect(Reader()))
