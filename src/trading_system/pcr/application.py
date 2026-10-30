"""One adopted synthetic Genesis BUY closure; no optimizer, rankings or real policy."""

import json
from datetime import datetime
from decimal import Decimal, localcontext
from typing import Any

from trading_system.de.application import (
    DailyBar,
    Instrument,
    TradingCalendar,
    TradingRuleProfile,
)
from trading_system.decision.contracts import PortfolioCandidateHandoff
from trading_system.governance.application import (
    ConstraintTarget,
    PortfolioConstraintParameters,
    evaluate_constraints,
)
from trading_system.pcr.contracts import ConstructionCommand, ReplanningCommand
from trading_system.pcr.replanning import construct_replanning
from trading_system.portfolio.contracts import PortfolioStateV0


def check_publication_time(
    command: ConstructionCommand, frozen: dict[str, Any], now: datetime
) -> None:
    if command.as_of > now:
        raise ValueError("Future construction cutoff")
    if any(
        datetime.fromisoformat(value) <= now
        for value in (
            frozen["candidate"]["expires_at"],
            frozen["candidate"]["candidate"]["expires_at"],
        )
    ):
        raise ValueError("Expired candidate cannot publish a new Plan")


def construct(command: ConstructionCommand, frozen: dict[str, Any]) -> dict[str, Any]:
    if isinstance(command, ReplanningCommand):
        return construct_replanning(command, frozen)
    candidate = PortfolioCandidateHandoff.model_validate_json(
        json.dumps(frozen["candidate"]["candidate"])
    )
    state = PortfolioStateV0.model_validate_json(json.dumps(frozen["state"]))
    parameters = PortfolioConstraintParameters.model_validate(frozen["policy"]["parameters"])
    if (
        frozen["policy"]["method"] != "portfolio-constraint@1"
        or candidate.direction != "BUY"
        or command.declaration.operational_exposure != "NONE_CONFIRMED"
        or candidate.instrument != "002594.SZ"
        or state.environment != "TEST"
        or state.state_ref != command.state_ref
        or (
            parameters.max_instrument_fraction,
            parameters.max_risk_asset_fraction,
            parameters.min_cash_fraction,
        )
        != (Decimal("0.10"), Decimal("0.10"), Decimal("0.90"))
    ):
        raise ValueError(
            "Unsupported/unknown construction inputs; no successful no-feasible outcome"
        )
    market = frozen["market"]["snapshot"]
    instrument, rule, calendar, bar = [member["record"]["data"] for member in market["members"]]
    instrument = Instrument.model_validate(instrument)
    rule = TradingRuleProfile.model_validate(rule)
    calendar = TradingCalendar.model_validate(calendar)
    bar = DailyBar.model_validate(bar)
    if (
        instrument.symbol != candidate.instrument
        or market["session"]["status"] != "OPEN"
        or calendar.session(bar.trade_date).status != "OPEN"
        or bar.status != "TRADED"
        or bar.close is None
        or bar.price_basis != "UNADJUSTED"
        or market["input"]["purpose"] != "TRADING_ACCOUNTING"
        or not market["fixture"]
    ):
        raise ValueError("Missing/unsupported synthetic tradable market")
    if (
        state.positions
        or state.currency != instrument.currency
        or state.source != "LEDGER_PROJECTION"
    ):
        raise ValueError("Only formal CNY Genesis with no positions supported")
    for value in (candidate.expires_at, datetime.fromisoformat(frozen["candidate"]["expires_at"])):
        if value <= command.as_of:
            raise ValueError("Expired candidate at cutoff")
    equity = Decimal(state.confirmed_cash)
    # Exact rational floor avoids rounding a quotient up across a lot boundary.
    with localcontext() as ctx:
        ctx.prec = 64
        maximum = min(
            equity * parameters.max_instrument_fraction,
            equity * parameters.max_risk_asset_fraction,
            equity * (Decimal(1) - parameters.min_cash_fraction),
        )
    numerator, denominator = maximum.as_integer_ratio()
    price_numerator, price_denominator = bar.close.as_integer_ratio()
    tick_numerator, tick_denominator = rule.price_tick.as_integer_ratio()
    if (price_numerator * tick_denominator) % (price_denominator * tick_numerator):
        raise ValueError("Price does not align with exact synthetic rule tick")
    lots = (numerator * price_denominator) // (denominator * price_numerator * rule.buy_lot_shares)
    shares = lots * rule.buy_lot_shares
    with localcontext() as ctx:
        ctx.prec = max(
            64,
            len(bar.close.as_tuple().digits)
            + len(str(shares))
            + abs(int(bar.close.as_tuple().exponent))
            + 20,
        )
        notional = bar.close * shares
        remaining = equity - notional
    if shares <= 0:
        raise ValueError("No supported positive lot target; construction remains blocked")
    target = ConstraintTarget(equity=equity, target_notional=notional, remaining_cash=remaining)
    decision = evaluate_constraints(parameters, target)
    if decision.outcome != "PASS":
        raise ValueError("Constraint closure not PASS")
    return {
        "instrument": instrument.symbol,
        "direction": "BUY",
        "currency": "CNY",
        "price": str(bar.close),
        "buy_lot_shares": rule.buy_lot_shares,
        "shares": shares,
        "target_notional": str(notional),
        "remaining_cash": str(remaining),
        "maximum_notional": str(maximum),
        "equity": str(equity),
        "constraint_check": decision.model_dump(mode="json"),
        "candidate_unknowns": candidate.key_unknowns,
    }
