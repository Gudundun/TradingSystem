"""Target-opening @2 only, with explicit costs and exact freshness comparisons."""

from datetime import UTC, datetime
from decimal import Decimal
from fractions import Fraction
from typing import Any

from trading_system.de.application import OpeningObservation
from trading_system.execution.application import cost_quote
from trading_system.governance.application import ExecutionParameters


def evaluate_fill(
    frozen: dict[str, Any],
    now: datetime,
    current: bool,
    consumed: str | None,
    *,
    stale_base: bool = False,
    stale_action: bool = False,
) -> dict[str, Any]:
    auth = frozen["authorization"]
    opening = OpeningObservation.model_validate(frozen["opening"]["observation"])
    parameters = ExecutionParameters.model_validate(frozen["policy"]["parameters"])
    reasons = []
    if not current and not stale_base:
        reasons.append("AUTHORIZATION_CURRENT_CHECK_REJECTED")
    if stale_base or stale_action:
        reasons.append("STALE_REQUIRES_REEVALUATION")
    if consumed is not None:
        reasons.append("ACTION_ALREADY_FILLED")
    if auth["contract_version"] not in {
        "approval.target-opening-authorization@2",
        "approval.replanning-opening-authorization@3",
    }:
        reasons.append("TARGET_OPENING_AUTHORIZATION_REQUIRED")
    else:
        target = auth["target_opening"]
        if (
            not datetime.fromisoformat(auth["valid_from"])
            <= now
            < datetime.fromisoformat(auth["expires_at"])
        ):
            reasons.append("AUTHORIZATION_OUTSIDE_EXCLUSIVE_WINDOW")
        if (
            opening.calendar_ref.model_dump() != target["calendar_ref"]
            or opening.trade_date.isoformat() != target["trade_date"]
            or opening.market_at != datetime.fromisoformat(target["market_at"])
        ):
            reasons.append("TARGET_OPENING_CONFLICT")
        if (
            opening.instrument_ref.model_dump() != auth["market_basis"]["instrument_ref"]
            or opening.rule_ref.model_dump() != auth["market_basis"]["rule_ref"]
        ):
            reasons.append("PLAN_MARKET_BASIS_CONFLICT")
    if (
        opening.symbol != auth["action_scope"]["instrument"]
        or opening.currency != parameters.currency
        or opening.currency != auth["economic_target"]["currency"]
    ):
        reasons.append("ACTION_APPLICABILITY_CONFLICT")
    if opening.status != "TRADED" or opening.price is None:
        reasons.append("NO_LEGAL_PRICE")
    available = datetime.fromisoformat(frozen["opening"]["system_available_at"])
    if available > now or opening.provenance.first_observed_at > now:
        reasons.append("PRICE_NOT_ACTUALLY_AVAILABLE")
    delta = now - opening.market_at
    age = Fraction(delta.days * 86400 + delta.seconds) + Fraction(delta.microseconds, 1_000_000)
    baseline = Decimal(auth["economic_target"]["price"])
    if age < 0 or age > Fraction(parameters.max_data_age_seconds):
        reasons.append("STALE_REQUIRES_REEVALUATION")
    if opening.price is not None:
        if abs(Fraction(opening.price) - Fraction(baseline)) > (
            Fraction(baseline) * Fraction(parameters.max_price_movement_fraction)
        ):
            reasons.append("STALE_REQUIRES_REEVALUATION")
    if (
        auth["contract_version"] == "approval.replanning-opening-authorization@3"
        and opening.price is not None
    ):
        target = auth["economic_target"]
        costs = cost_quote(parameters, opening.price, target["shares"])
        if not budget_allows(target, frozen["policy"], str(opening.price), costs):
            reasons.append("PLANNING_BUDGET_OR_POST_TRADE_CONSTRAINT_REJECTED")
    result: dict[str, Any] = {
        "contract_version": "execution.fill-result@1",
        "owner": "execution",
        "applicability": "SYNTHETIC_TEST_ONLY",
        "reasons": reasons,
        "outcome": "REJECTED" if reasons else "FILLED",
        "execution_success": not reasons,
        "fill_count": 0 if reasons else 1,
        "authorization_consumed": not reasons,
        "published_at": now.astimezone(UTC).isoformat(),
        "fill": None,
        "already_filled_ref": consumed,
        "real_execution_eligibility": "UNKNOWN",
    }
    if not reasons:
        assert opening.price is not None
        assert opening.provenance.available_at is not None
        costs = cost_quote(parameters, opening.price, auth["action_scope"]["shares"])
        costs["is_fill_cost_fact"] = True
        result["fill"] = {
            "contract_version": "execution.fill-fact@1",
            "owner": "execution",
            "model_version": "execution.target-opening-fill@1",
            "authorization_ref": auth["authorization_ref"],
            "plan_ref": auth["plan_ref"],
            "action_ref": auth["action_ref"],
            "state_ref": auth["state_ref"],
            "mode": auth["mode"],
            "opening_ref": frozen["opening"]["observation_ref"],
            "calendar_ref": opening.calendar_ref.model_dump(),
            "instrument_ref": opening.instrument_ref.model_dump(),
            "rule_ref": opening.rule_ref.model_dump(),
            "price": str(opening.price),
            "price_unit": opening.price_unit,
            "currency": opening.currency,
            "shares": auth["action_scope"]["shares"],
            "direction": auth["action_scope"]["direction"],
            "market_at": opening.market_at.astimezone(UTC).isoformat(),
            "available_at": opening.provenance.available_at.isoformat(),
            "system_available_at": frozen["opening"]["system_available_at"],
            "published_at": now.astimezone(UTC).isoformat(),
            "policy": frozen["policy"],
            "costs": costs,
        }
    return result


def budget_allows(
    target: dict[str, Any], policy: dict[str, Any], price: str, costs: dict[str, Any]
) -> bool:
    """Recheck the fixed approved target against actual gross/cost facts; no resizing."""
    p, q, h = Fraction(price), target["shares"], target["held_shares"]
    cash, fee = Fraction(target["confirmed_cash"]), Fraction(costs["total_cost"])
    equity = cash + h * p - fee
    return not (
        policy != target["execution_policy"]
        or p <= 0
        or fee < 0
        or p % Fraction(target["price_tick"])
        or p > Fraction(target["maximum_price"])
        or fee > Fraction(target["fee_budget"])
        or Fraction(costs["notional"]) != p * q
        or (h + q) * p * 10 > equity
        or (cash - q * p - fee) * 10 < equity * 9
    )
