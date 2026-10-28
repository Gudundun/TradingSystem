"""Adopted TEST arithmetic and exact currency/source failure boundaries."""

import json
from typing import Any

import pytest

from tests.fixtures.t04.pdf_factory import make_pdf
from tests.test_research import context
from trading_system.de.extraction import extract_pdf
from trading_system.research.application import assess
from trading_system.research.contracts import CURRENCY_METHOD
from trading_system.thesis.valuation import calculate

REF = {"object_id": "fixture-evidence", "version": "1"}


def projected(**changes: Any) -> dict[str, Any]:
    ctx = context()
    extraction = extract_pdf(make_pdf(currency="CNY", **changes), version="byd-text-pdf@2")
    ctx["members"][0]["content"]["facts"]["extraction"] = extraction
    proposal = {
        "schema_version": "research.proposal@1",
        "missing_facts": [],
        "missing_explanations": [],
        "claims": [
            {
                "evidence_ref": REF,
                "field": "net_profit",
                "slot": "current",
                "value": extraction["fields"]["net_profit"]["cells"][0]["value"],
            },
            {"evidence_ref": REF, "field": "currency", "slot": "value", "value": "CNY"},
        ],
    }
    return assess(ctx, json.dumps(proposal), method=CURRENCY_METHOD)


def test_actual_currency_span_and_legacy_extractor_unchanged() -> None:
    pdf = make_pdf(currency="CNY")
    legacy = extract_pdf(pdf)
    assert legacy["extractor"] == "byd-text-pdf@1"
    assert "currency" not in legacy["fields"]
    new = extract_pdf(pdf, version="byd-text-pdf@2")
    currency = new["fields"]["currency"]
    assert currency["value"] == "CNY"
    assert (
        new["pages"][currency["page"] - 1][currency["start"] : currency["end"]] == currency["quote"]
    )
    assert "金额币种：CNY" in currency["quote"]


@pytest.mark.parametrize("unit", ["元", "万元", "百万元", "亿元"])
def test_adopted_positive_value_preserves_units_currency_and_exact_refs(unit: str) -> None:
    result = calculate(projected(unit=unit), REF)
    assert result["state"] == "CALCULATED"
    assert result["amount"] == "100.00"
    assert result["currency"] == "CNY"
    assert result["unit"] == unit
    assert result["label"] == "合成总股权价值"
    assert (
        result["profit_evidence"]["evidence_ref"]
        == result["currency_evidence"]["evidence_ref"]
        == REF
    )
    assert not {"share_price", "margin_of_safety", "branch_ref", "result_ref"} & result.keys()


@pytest.mark.parametrize(
    "attack",
    [
        "missing",
        "conflict",
        "zero",
        "negative",
        "unknown_currency",
        "different_ref",
        "unit",
        "unknown_value",
        "nan",
        "huge",
    ],
)
def test_ineligible_inputs_never_form_numeric_or_bne(attack: str) -> None:
    assessment = projected()
    profit = assessment["claims"][0]["evidence"]
    currency = assessment["claims"][1]["evidence"]
    if attack == "missing":
        assessment["claims"].pop()
    elif attack == "conflict":
        assessment["contradictions"] = [{"reason": "CONFLICT"}]
    elif attack in {"zero", "negative", "nan", "huge"}:
        profit["value"] = {"zero": "0", "negative": "-1", "nan": "NaN", "huge": "1e9999999"}[attack]
    elif attack == "unknown_currency":
        currency["value"] = "USD"
    elif attack == "different_ref":
        currency["evidence_ref"] = {"object_id": "different", "version": "1"}
    elif attack == "unit":
        profit["unit"] = None
    else:
        profit["state"], profit["value"] = "UNKNOWN", None
    result = calculate(assessment, REF)
    assert result["state"] == "NOT_CALCULATED"
    assert result["amount"] is None
    assert "BUSINESS_NOT_ESTIMABLE" not in json.dumps(result)


def test_v1_assessment_never_gets_currency_from_new_default_rules() -> None:
    ctx = context()
    ctx["members"][0]["content"]["facts"]["extraction"] = extract_pdf(
        make_pdf(currency="CNY"), version="byd-text-pdf@2"
    )
    response = json.dumps(
        {
            "schema_version": "research.proposal@1",
            "claims": [{"evidence_ref": REF, "field": "currency", "slot": "value", "value": "CNY"}],
            "missing_facts": [],
            "missing_explanations": [],
        }
    )
    old = assess(ctx, response)
    assert old["contract_version"] == "research.assessment@1"
    assert old["claims"] == []
    assert old["unknowns"][-1]["reason"] == "UNSUPPORTED_CANDIDATE"


@pytest.mark.parametrize("currency,duplicate", [(None, ()), ("usd", ()), ("CNY", ("currency",))])
def test_optional_currency_gaps_do_not_invalidate_other_facts(
    currency: str | None,
    duplicate: tuple[str, ...],
) -> None:
    result = extract_pdf(make_pdf(currency=currency, duplicate=duplicate), version="byd-text-pdf@2")
    assert result["validation"] == "PASS"
    assert result["fields"]["net_profit"]["cells"][0]["value"] == "10.00"
    assert result["fields"]["currency"]["state"] in {"UNKNOWN", "MISSING_OR_AMBIGUOUS"}
