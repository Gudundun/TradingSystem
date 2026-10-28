"""One adopted synthetic arithmetic demonstration, never a real investment valuation."""

from decimal import Decimal, InvalidOperation, localcontext
from typing import Any

from trading_system.thesis.valuation_contracts import METHOD_REF, PARAMETER_REF, SCENARIO_REF


def calculate(assessment: dict[str, Any], profit_ref: dict[str, str]) -> dict[str, Any]:
    """A calculation candidate only; FORMED requires a separately committed Result."""
    outcome: dict[str, Any] = {
        "state": "NOT_CALCULATED",
        "reason": "INPUT_NOT_ELIGIBLE",
        "amount": None,
        "currency": None,
        "unit": None,
        "method_ref": METHOD_REF.copy(),
        "parameter_ref": PARAMETER_REF.copy(),
        "scenario_ref": SCENARIO_REF.copy(),
        "parameter": {"multiple": "10", "dimension": "DIMENSIONLESS"},
        "profit_ref": profit_ref,
    }
    if (
        assessment["applicability"] != "SYNTHETIC_TEST_ONLY"
        or assessment["contradictions"]
        or assessment["contract_version"] != "research.assessment@2"
    ):
        return outcome
    profits = [
        c["evidence"]
        for c in assessment["claims"]
        if c["kind"] == "SOURCE_REPORTED_FACT"
        and c["evidence"]["evidence_ref"] == profit_ref
        and c["evidence"]["field"] == "net_profit"
        and c["evidence"]["slot"] == "current"
    ]
    currencies = [
        c["evidence"]
        for c in assessment["claims"]
        if c["kind"] == "SOURCE_REPORTED_FACT"
        and c["evidence"]["evidence_ref"] == profit_ref
        and c["evidence"]["field"] == "currency"
        and c["evidence"]["slot"] == "value"
    ]
    if len(profits) != 1 or len(currencies) != 1:
        return outcome
    profit, currency = profits[0], currencies[0]
    if (
        profit["state"] != "VALUE"
        or currency["state"] != "VALUE"
        or currency["value"] != "CNY"
        or profit["unit"] not in {"元", "万元", "百万元", "亿元"}
        or not isinstance(profit["value"], str)
        or len(profit["value"]) > 512
        or not currency.get("quote")
        or not currency.get("page")
    ):
        return outcome
    try:
        value = Decimal(profit["value"])
    except InvalidOperation:
        return outcome
    if not value.is_finite() or value <= 0 or abs(value.adjusted()) > 512:
        return outcome
    with localcontext() as context:
        context.prec = max(32, len(value.as_tuple().digits) + 2)
        amount = format(value * Decimal("10"), "f")
    outcome.update(
        state="CALCULATED",
        reason="ADOPTED_SYNTHETIC_DEMONSTRATION",
        amount=amount,
        currency="CNY",
        unit=profit["unit"],
        label="合成总股权价值",
        currency_evidence=currency,
        profit_evidence=profit,
    )
    return outcome
