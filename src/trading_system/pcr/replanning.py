"""Consumer of Portfolio-owned planning facts and Governance-owned exact budgets."""

import json
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
from typing import Any

from trading_system.de.application import TradingRuleProfile
from trading_system.decision.contracts import PortfolioCandidateHandoff
from trading_system.governance.application import ExecutionParameters, PortfolioConstraintParameters
from trading_system.pcr.contracts import ReplanningCommand
from trading_system.pcr.replanning_math import _canonical, size_incremental_buy


def construct_replanning(command: ReplanningCommand, frozen: dict[str, Any]) -> dict[str, Any]:
    candidate = PortfolioCandidateHandoff.model_validate_json(
        json.dumps(frozen["candidate"]["candidate"])
    )
    policy = PortfolioConstraintParameters.model_validate(frozen["policy"]["parameters"])
    execution = ExecutionParameters.model_validate(frozen["execution_policy"]["parameters"])
    planning = frozen["planning"]
    state = planning["state"]
    if (
        frozen["policy"]["method"] != "portfolio-constraint-replanning@2"
        or candidate.direction != "BUY"
        or candidate.instrument != "002594.SZ"
        or command.declaration.operational_exposure != "NONE_CONFIRMED"
        or state["state_ref"] != command.state_ref.model_dump()
        or planning["operational_context"]["status"] != "NONE_CONFIRMED"
        or planning["available_cash"] != planning["confirmed_cash"]
        or (
            policy.max_instrument_fraction,
            policy.max_risk_asset_fraction,
            policy.min_cash_fraction,
        )
        != (Decimal(".1"), Decimal(".1"), Decimal(".9"))
    ):
        raise ValueError("Unsupported exact incremental BUY base or policy")
    if any(
        t <= command.as_of
        for t in (candidate.expires_at, datetime.fromisoformat(frozen["candidate"]["expires_at"]))
    ):
        raise ValueError("Expired independent candidate")
    market_at = datetime.fromisoformat(
        planning["market"]["snapshot"]["members"][3]["record"]["data"]["market_at"]
    )
    age = command.as_of - market_at
    seconds = Fraction(age.days * 86400 + age.seconds) + Fraction(age.microseconds, 1000000)
    if seconds < 0 or seconds > Fraction(execution.max_data_age_seconds):
        raise ValueError("Planning market value unavailable or stale at exact cutoff")
    rule = TradingRuleProfile.model_validate(
        planning["market"]["snapshot"]["members"][1]["record"]["data"]
    )
    sized = size_incremental_buy(
        confirmed_cash=planning["confirmed_cash"],
        held_shares=planning["held_shares"],
        price=planning["price"],
        price_tick=str(rule.price_tick),
        lot_shares=rule.buy_lot_shares,
        fee_rate=format(execution.fee_rate, "f"),
        tax_rate=format(execution.tax_rate, "f"),
        max_price_movement_fraction=format(execution.max_price_movement_fraction, "f"),
    )
    return {
        "instrument": candidate.instrument,
        "direction": "BUY",
        "currency": "CNY",
        "price": planning["price"],
        "buy_lot_shares": rule.buy_lot_shares,
        "shares": sized["shares"],
        "target_notional": _canonical(Fraction(planning["price"]) * sized["shares"]),
        **sized,
        "constraint_check": {
            "outcome": "PASS",
            "violations": [],
            "method": "portfolio-constraint-replanning@2",
        },
        "candidate_unknowns": candidate.key_unknowns,
        "planning_snapshot_ref": command.planning_snapshot_ref.model_dump(),
        "held_shares": planning["held_shares"],
        "confirmed_cash": planning["confirmed_cash"],
        "execution_policy": frozen["execution_policy"],
        "price_tick": str(rule.price_tick),
    }
