"""Adversarial Claim validation independent of Fake output or database state."""

import copy
import json
from typing import Any

import pytest

from tests.fixtures.t04.pdf_factory import make_pdf
from trading_system.de.extraction import extract_pdf
from trading_system.research.application import assess


def context() -> dict[str, Any]:
    return {
        "owner": "de",
        "contract_version": "de.research-context@1",
        "pit_mode": "SYSTEM_AVAILABLE",
        "cutoff_at": "2026-10-27T12:00:00+00:00",
        "requested_as_of": "2026-10-27T12:00:00+00:00",
        "created_at": "2026-10-27T12:00:01+00:00",
        "conflicts": [],
        "members": [
            {
                "ref": {"object_id": "fixture-evidence", "version": "1"},
                "available_at": "2026-10-27T11:00:00+00:00",
                "content": {
                    "facts": {
                        "fixture": True,
                        "extraction": extract_pdf(make_pdf(revenue="0", unaudited=False)),
                    }
                },
            }
        ],
    }


def proposal(**changes: Any) -> dict[str, Any]:
    return {
        "schema_version": "research.proposal@1",
        "claims": [candidate()],
        "missing_facts": [],
        "missing_explanations": [],
        **changes,
    }


def candidate(**changes: Any) -> dict[str, Any]:
    return {
        "evidence_ref": {"object_id": "fixture-evidence", "version": "1"},
        "field": "revenue",
        "slot": "current",
        "value": "0",
        **changes,
    }


def test_only_exact_values_become_source_reported_claims() -> None:
    result = assess(
        context(),
        json.dumps(
            proposal(
                claims=[
                    candidate(),
                    candidate(field="unaudited", slot="value", value=False),
                    candidate(),
                ]
            )
        ),
    )
    assert len(result["claims"]) == 2
    assert [c["evidence"]["value"] for c in result["claims"]] == ["0", False]
    assert all(c["kind"] == "SOURCE_REPORTED_FACT" for c in result["claims"])
    assert result["investment_value"] == "UNKNOWN"


@pytest.mark.parametrize(
    "changes",
    [
        {"evidence_ref": {"object_id": "outside-context", "version": "1"}},
        {"evidence_ref": {"object_id": "fixture-evidence", "version": "2"}},
        {"value": "1000000"},
        {"value": "0.0"},
        {"value": False},
        {"field": "market_leadership"},
        {"slot": "prior"},
        {"assertion": "Has a global monopoly", "value": "0"},
        {"evidence_ref": {"object_id": "fixture-evidence", "version": "latest"}},
        {"value": 0},
        {"value": None},
        {"slot": "value"},
    ],
)
def test_attaching_legal_citation_cannot_launder_assertions(changes: dict[str, Any]) -> None:
    result = assess(context(), json.dumps(proposal(claims=[candidate(**changes)])))
    assert result["claims"] == []
    assert result["outcome"] == "INCONCLUSIVE"
    assert result["unknowns"]


@pytest.mark.parametrize("state", ["UNKNOWN", "NULL", "UNDISCLOSED", "FAILED", "NOT_APPLICABLE"])
def test_missing_value_cannot_become_zero(state: str) -> None:
    frozen = context()
    frozen["members"][0]["content"]["facts"]["extraction"]["fields"]["revenue"]["cells"][0] = {
        "state": state,
        "value": None,
    }
    result = assess(frozen, json.dumps(proposal()))
    assert result["claims"] == []
    assert any(u["reason"] == "EVIDENCE_GAP" for u in result["unknowns"])


def test_conflict_in_context_blocks_even_one_sided_candidate() -> None:
    frozen = context()
    other = copy.deepcopy(frozen["members"][0])
    other["ref"]["version"] = "2"
    other["content"]["facts"]["extraction"]["fields"]["revenue"]["cells"][0]["value"] = "1"
    frozen["members"].append(other)
    result = assess(frozen, json.dumps(proposal()))
    assert result["claims"] == []
    assert result["contradictions"][0]["reason"] == "CONTEXT_VALUES_DISAGREE"
    assert result["outcome"] == "INCONCLUSIVE"


def test_upstream_conflicts_are_not_silently_resolved() -> None:
    frozen = context()
    frozen["conflicts"] = ["UNRESOLVED"]
    result = assess(frozen, json.dumps(proposal()))
    assert not result["claims"] and result["contradictions"]


def test_questions_are_requests_never_claims() -> None:
    result = assess(
        context(),
        json.dumps(
            proposal(
                missing_facts=["Check invented sales figure"],
                missing_explanations=["Explain the cash conversion pattern"],
            )
        ),
    )
    assert len(result["claims"]) == 1
    assert {r["kind"] for r in result["requests"]} == {
        "ContextExpansionRequest",
        "FollowUpResearchRequest",
    }


@pytest.mark.parametrize("response", ["not json", "{}", "[]", '{"claims":[]}', "null"])
def test_bad_model_output_is_inconclusive(response: str) -> None:
    result = assess(context(), response)
    assert result["claims"] == []
    assert {u["reason"] for u in result["unknowns"]} == {"MODEL_OUTPUT_INVALID"}


@pytest.mark.parametrize("change", ["future", "real", "naive", "duplicate"])
def test_invalid_context_is_refused(change: str) -> None:
    frozen = context()
    if change == "future":
        frozen["members"][0]["available_at"] = "2026-10-28T11:00:00+00:00"
    elif change == "real":
        frozen["members"][0]["content"]["facts"]["fixture"] = False
    elif change == "naive":
        frozen["cutoff_at"] = "2026-10-27T12:00:00"
    else:
        frozen["members"].append(copy.deepcopy(frozen["members"][0]))
    with pytest.raises(ValueError):
        assess(frozen, json.dumps(proposal()))
