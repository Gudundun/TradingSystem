"""Input diagnostics keep missing knowledge separate from investment acceptance."""

from copy import deepcopy
from typing import Any

import pytest

from trading_system.thesis.application import inspect_assessment
from trading_system.thesis.contracts import AssessmentRef

REF = AssessmentRef(object_id="assessment-1", version="1")
TIME = "2026-10-28T00:00:00+00:00"


def assessment() -> dict[str, Any]:
    return {
        "assessment_ref": REF.model_dump(),
        "owner": "research",
        "contract_version": "research.assessment@1",
        "applicability": "SYNTHETIC_TEST_ONLY",
        "scope": {"instrument": "002594.SZ", "period": "2026Q1"},
        "as_of": TIME,
        "cutoff_at": TIME,
        "generated_at": TIME,
        "validity": "WITH_GAPS",
        "validity_scope": "EXACT_FROZEN_INPUTS_ONLY",
        "unknowns": [{"reason": "EVIDENCE_GAP", "value": None}],
        "contradictions": [{"reason": "CONTEXT_VALUES_DISAGREE"}],
        "real_strict_pit": "UNKNOWN",
        "evidence_refs": [{"object_id": "evidence", "version": "2"}],
        "claims": [{"value": "0"}, {"value": False}],
        "policy": {"evaluation_ref": {"object_id": "policy", "version": "1"}},
        "model_request_id": "gateway-request",
        "trace_id": "test-trace",
    }


class Reader:
    def __init__(self) -> None:
        self.actual = assessment()
        self.calls: list[tuple[object, dict[str, Any]]] = []

    def thesis_assessment(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((transaction, ref))
        return self.actual


def inspect(reader: Reader, **kwargs: Any) -> dict[str, Any]:
    args = dict(
        environment="TEST", instrument="002594.SZ", period="2026Q1", as_of=TIME, cutoff_at=TIME
    )
    args.update(kwargs)
    return inspect_assessment(reader, reader, REF, **args)


def test_actual_consumption_preserves_provenance_gaps_and_separate_dimensions() -> None:
    reader = Reader()
    original = deepcopy(reader.actual)
    result = inspect(reader)
    assert reader.calls == [(reader, REF.model_dump())]
    assert result["actual_consumption"] == original
    assert result["authority"] is False
    assert result["consumer_acceptance"] == "UNKNOWN"
    dims = result["dimensions"]
    assert set(dims) == {
        "scope",
        "validity",
        "applicability",
        "subject_mapping",
        "instrument_mapping",
        "pit",
        "missing",
        "stale",
        "conflict",
    }
    for dimension in ("subject_mapping", "instrument_mapping", "stale"):
        assert dims[dimension]["state"] == "UNKNOWN"
        assert dims[dimension]["reason"]
    assert dims["missing"] == original["unknowns"]
    assert dims["conflict"] == original["contradictions"]
    result["actual_consumption"]["claims"].clear()
    assert reader.actual == original


@pytest.mark.parametrize(
    "field,value",
    [
        ("assessment_ref", {"object_id": "other", "version": "1"}),
        ("owner", "model"),
        ("contract_version", "unknown"),
        ("applicability", "REAL"),
        ("scope", {"instrument": "other", "period": "2026Q1"}),
        ("as_of", "2026-10-29T00:00:00+00:00"),
        ("cutoff_at", "2026-10-29T00:00:00+00:00"),
        ("generated_at", "2026-10-27T00:00:00+00:00"),
    ],
)
def test_wrong_identity_scope_or_time_rejected(field: str, value: Any) -> None:
    reader = Reader()
    reader.actual[field] = value
    with pytest.raises(ValueError):
        inspect(reader)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"environment": "DEV"},
        {"environment": "PROD"},
        {"instrument": ""},
        {"period": ""},
        {"as_of": "2026-10-28T00:00:00"},
        {"cutoff_at": "2026-10-29T00:00:00+00:00"},
    ],
)
def test_invalid_request_rejected_before_owner_read(kwargs: dict[str, str]) -> None:
    reader = Reader()
    with pytest.raises(ValueError):
        inspect(reader, **kwargs)
    assert reader.calls == []


@pytest.mark.parametrize("version", ["latest", "2", "", 1])
def test_exact_supported_version_required(version: Any) -> None:
    with pytest.raises(ValueError):
        AssessmentRef(object_id="assessment-1", version=version)
