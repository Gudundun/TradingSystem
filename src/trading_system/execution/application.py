"""Exact scenario calculations and explicit refusal; never a Fill authority."""

from datetime import UTC, datetime
from decimal import Decimal, localcontext
from fractions import Fraction
from typing import Any

from trading_system.execution.opening import OpeningUnavailable, opening_candidate
from trading_system.governance.application import ExecutionParameters


def cost_quote(parameters: ExecutionParameters, price: Decimal, shares: int) -> dict[str, Any]:
    if not price.is_finite() or price <= 0 or type(shares) is not int or shares <= 0:
        raise ValueError("Positive exact price and integer shares required")
    if len(price.as_tuple().digits) > 36 or abs(int(price.as_tuple().exponent)) > 18:
        raise ValueError("Unsupported exact TEST price scale")
    # Precision is derived from inputs, not the ambient Decimal context. There
    # is no hidden currency rounding or assertion of real fee/tax applicability.
    with localcontext() as context:
        context.prec = 150 + len(str(shares))
        notional = price * shares
        fee, tax = notional * parameters.fee_rate, notional * parameters.tax_rate
        return {
            "model_version": parameters.cost_model,
            "scenario_version": parameters.scenario_version,
            "currency": parameters.currency,
            "rate_unit": parameters.rate_unit,
            "rounding": "EXACT_DECIMAL_NO_ROUNDING@1",
            "notional": str(notional),
            "fee": str(fee),
            "tax": str(tax),
            "total_cost": str(fee + tax),
            "slippage_model": "ZERO_V1",
            "slippage_cost": "0",
            "is_fill_cost_fact": False,
        }


def assess(
    parameters: ExecutionParameters,
    authorization: dict[str, Any],
    market: dict[str, Any],
    evaluated_at: datetime,
    *,
    current_authorization: bool,
) -> dict[str, Any]:
    """A successfully saved refusal is never a successful execution."""
    if evaluated_at.utcoffset() is None:
        raise ValueError("Aware evaluation instant required")
    issued, valid, expiry = (
        datetime.fromisoformat(authorization[k]) for k in ("issued_at", "valid_from", "expires_at")
    )
    if any(t.utcoffset() is None for t in (issued, valid, expiry)):
        raise ValueError("Aware authorization boundaries required")
    if valid != issued or not 0 < (expiry - issued).total_seconds() <= 300:
        raise ValueError("Original T13 five-minute authorization required")
    reasons = []
    if evaluated_at < valid:
        reasons.append("AUTHORIZATION_NOT_YET_VALID")
    if evaluated_at >= expiry:
        reasons.append("AUTHORIZATION_EXPIRED")
    if not current_authorization:
        reasons.append("AUTHORIZATION_CURRENT_CHECK_REJECTED")
    candidate, quote = None, None
    try:
        candidate = opening_candidate(market, issued)
    except OpeningUnavailable:
        reasons.append("NO_LEGAL_NEXT_OPENING_PRICE")
    if candidate is not None:
        price = Decimal(candidate["price"])
        target = authorization["economic_target"]
        if (
            candidate["instrument"] != authorization["action_scope"]["instrument"]
            or candidate["currency"] != target["currency"]
            or candidate["currency"] != parameters.currency
            or authorization["action_scope"]["shares"] != target["shares"]
        ):
            raise ValueError("Candidate/Action/Policy applicability conflict")
        quote = cost_quote(parameters, price, target["shares"])
        observed = datetime.fromisoformat(candidate["market_at"])
        published = datetime.fromisoformat(market["published_at"])
        cutoff = datetime.fromisoformat(market["snapshot"]["input"]["cutoff_at"])
        available = [
            datetime.fromisoformat(m["system_available_at"]) for m in market["snapshot"]["members"]
        ]
        age = Fraction((evaluated_at - observed).days * 86400)
        age += Fraction((evaluated_at - observed).seconds)
        age += Fraction((evaluated_at - observed).microseconds, 1_000_000)
        baseline = Decimal(target["price"])
        if not baseline.is_finite() or baseline <= 0:
            raise ValueError("Exact positive Plan reference price required")
        moved = abs(Fraction(price) - Fraction(baseline)) / Fraction(baseline)
        if (
            age < 0
            or max(published, cutoff, *available) > evaluated_at
            or age > Fraction(parameters.max_data_age_seconds)
            or moved > Fraction(parameters.max_price_movement_fraction)
        ):
            reasons.append("STALE_REQUIRES_REEVALUATION")
    reasons.append("POSITIVE_FILL_BLOCKED_BY_ADOPTED_STAGE")
    return {
        "contract_version": "execution.rejection-assessment@1",
        "owner": "execution",
        "applicability": "SYNTHETIC_TEST_ONLY",
        "outcome": "REJECTED",
        "reasons": reasons,
        "execution_success": False,
        "fill_count": 0,
        "authorization_consumed": False,
        "positive_fill": "BLOCKED",
        "t14_overall": "PARTIAL_BLOCKED",
        "evaluated_at": evaluated_at.astimezone(UTC).isoformat(),
        "candidate": candidate,
        "cost_quote": quote,
        "model_version": parameters.execution_model,
        "real_execution_eligibility": "UNKNOWN",
    }
