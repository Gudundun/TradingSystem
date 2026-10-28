"""T10-B candidate handoff: real negative checks, no plan or authority leakage."""

from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from pydantic import ValidationError

from trading_system.decision.candidate import PortfolioCandidateHandoff

FIELDS = (
    "contract_version",
    "applicability",
    "instrument",
    "direction",
    "thesis_ref",
    "valuation_refs",
    "conviction",
    "confidence",
    "expires_at",
    "key_unknowns",
    "invalidation_conditions",
    "rationale",
    "portfolio_context_ref",
    "policy_context_ref",
)


def payload() -> dict[str, Any]:
    return {
        "contract_version": "decision.candidate@1",
        "applicability": "SYNTHETIC_TEST_ONLY",
        "instrument": "SYNTHETIC-AAPL",
        "direction": "BUY",
        "thesis_ref": {"object_id": "thesis", "version": "1"},
        "valuation_refs": [{"object_id": "valuation", "version": "1"}],
        "conviction": "MEDIUM",
        "confidence": "LOW",
        "expires_at": datetime(2026, 12, 31, tzinfo=UTC),
        "key_unknowns": ["SYNTHETIC unknown"],
        "invalidation_conditions": ["SYNTHETIC invalidation"],
        "rationale": "SYNTHETIC rationale",
        "portfolio_context_ref": {"object_id": "portfolio-context", "version": "1"},
        "policy_context_ref": {"object_id": "policy-context", "version": "1"},
    }


def handoff(**changes: Any) -> PortfolioCandidateHandoff:
    return PortfolioCandidateHandoff.model_validate({**payload(), **changes})


def test_valid_handoff_carries_candidate_semantics_only() -> None:
    candidate = handoff(valuation_refs=[], key_unknowns=[])
    assert candidate.contract_version == "decision.candidate@1"
    assert candidate.applicability == "SYNTHETIC_TEST_ONLY"
    assert candidate.instrument == "SYNTHETIC-AAPL"
    assert candidate.thesis_ref.object_id == "thesis"
    assert candidate.valuation_refs == []
    assert candidate.invalidation_conditions == ["SYNTHETIC invalidation"]
    assert set(candidate.model_dump()) == set(FIELDS)
    for forbidden in ("target_weight", "quantity", "amount", "portfolio_plan", "authority"):
        assert forbidden not in candidate.model_dump()
    with pytest.raises(ValidationError):
        candidate.__setattr__("instrument", "MUTATED")


@pytest.mark.parametrize("field", FIELDS)
def test_each_frozen_field_is_required(field: str) -> None:
    values = payload()
    del values[field]
    with pytest.raises(ValidationError):
        PortfolioCandidateHandoff.model_validate(values)


@pytest.mark.parametrize(
    "change",
    [
        {"contract_version": "decision.candidate@2"},
        {"applicability": "REAL"},
        {"direction": "SHORT"},
        {"direction": "buy"},
        {"conviction": "CERTAIN"},
        {"confidence": "UNKNOWN"},
    ],
)
def test_unknown_literals_are_refused(change: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        handoff(**change)


def test_expiry_must_be_timezone_aware_and_datetime() -> None:
    with pytest.raises(ValidationError, match="Timezone-aware"):
        handoff(expires_at=datetime(2026, 12, 31))
    with pytest.raises(ValidationError):
        handoff(expires_at="2026-12-31T00:00:00+00:00")
    offset = timezone(timedelta(hours=8))
    candidate = handoff(expires_at=datetime(2026, 12, 31, tzinfo=offset))
    assert candidate.expires_at.utcoffset() == timedelta(hours=8)


def test_strict_types_are_not_coerced() -> None:
    with pytest.raises(ValidationError):
        handoff(instrument=123)
    with pytest.raises(ValidationError):
        handoff(valuation_refs=[{"object_id": "valuation", "version": 1}])


@pytest.mark.parametrize(
    "change",
    [
        {"instrument": ""},
        {"instrument": " \t"},
        {"rationale": " "},
        {"key_unknowns": ["", "SYNTHETIC unknown"]},
        {"key_unknowns": ["SYNTHETIC unknown", "  "]},
        {"invalidation_conditions": [" "]},
        {"invalidation_conditions": ["SYNTHETIC invalidation", "\n"]},
    ],
)
def test_blank_text_and_list_members_are_refused(change: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        handoff(**change)


def test_invalidation_conditions_need_at_least_one_member() -> None:
    with pytest.raises(ValidationError):
        handoff(invalidation_conditions=[])


def test_valuation_refs_may_be_empty_but_never_duplicate() -> None:
    reference = {"object_id": "valuation", "version": "1"}
    with pytest.raises(ValidationError, match="Duplicate"):
        handoff(valuation_refs=[reference, reference])
    candidate = handoff(valuation_refs=[reference, {"object_id": "valuation", "version": "2"}])
    assert [(ref.object_id, ref.version) for ref in candidate.valuation_refs] == [
        ("valuation", "1"),
        ("valuation", "2"),
    ]


@pytest.mark.parametrize(
    "extra",
    [
        "target_weight",
        "quantity",
        "amount",
        "order",
        "portfolio_plan",
        "execution_permission",
        "approval",
        "authority",
    ],
)
def test_plan_and_authority_fields_are_forbidden(extra: str) -> None:
    with pytest.raises(ValidationError):
        handoff(**{extra: "forbidden"})


@pytest.mark.parametrize("version", ["0", "01", "v1"])
def test_reference_versions_must_be_exact(version: str) -> None:
    with pytest.raises(ValidationError):
        handoff(thesis_ref={"object_id": "thesis", "version": version})
