"""Version opt-in and actual-price budget barriers, without claiming Owner effects."""

from copy import deepcopy
from decimal import Decimal, localcontext
from fractions import Fraction
from typing import Any

import pytest

from trading_system.execution.application import cost_quote
from trading_system.execution.contracts import (
    ExpectedAuthorization,
    ReplanningExpectedAuthorization,
)
from trading_system.execution.fill_application import budget_allows
from trading_system.governance.execution_policy import ExecutionParameters
from trading_system.pcr.replanning_math import size_incremental_buy
from trading_system.portfolio.contracts import PortfolioStateRef, StateRef


@pytest.mark.parametrize("version", [1, 2, True, "1", -1, 1.0])
def test_old_reference_remains_closed(version: Any) -> None:
    with pytest.raises(ValueError):
        StateRef.model_validate({"object_id": "TEST:run", "version": version})


def test_opt_in_reference_and_old_json_hash_shape() -> None:
    old = StateRef(object_id="TEST:run", version=0)
    assert old.model_dump_json() == '{"object_id":"TEST:run","version":0}'
    assert PortfolioStateRef(object_id="TEST:run", version=2).version == 2
    binding = {
        "plan_ref": {"object_id": "plan", "version": "2"},
        "action_ref": {"object_id": "action", "version": "1"},
        "policy_snapshot_ref": {"object_id": "policy", "version": "1"},
        "state_ref": {"object_id": "TEST:run", "version": 1},
        "mode": {"environment": "TEST", "portfolio_mode": "SHADOW"},
    }
    with pytest.raises(ValueError):
        ExpectedAuthorization.model_validate(binding)
    assert ReplanningExpectedAuthorization.model_validate(binding).state_ref.version == 1


def budget_case() -> tuple[dict[str, Any], dict[str, Any], ExecutionParameters]:
    from tests.test_execution_assessment import parameters

    policy = {
        "policy_snapshot_ref": {"object_id": "budget", "version": "1"},
        "parameters": parameters(
            fee_rate="0.0003", tax_rate="0.001", max_price_movement_fraction="0.05"
        ),
    }
    target = {
        **size_incremental_buy(
            confirmed_cash="950000",
            held_shares=4000,
            price="10",
            price_tick="0.01",
            lot_shares=100,
            fee_rate="0.0003",
            tax_rate="0.001",
            max_price_movement_fraction="0.05",
        ),
        "confirmed_cash": "950000",
        "held_shares": 4000,
        "price_tick": "0.01",
        "execution_policy": policy,
    }
    return target, policy, ExecutionParameters.model_validate(policy["parameters"])


@pytest.mark.parametrize("price", ["9.50", "10", "10.50"])
def test_actual_price_and_fee_close_against_same_budget(price: str) -> None:
    target, policy, params = budget_case()
    quote = cost_quote(params, Decimal(price), target["shares"])
    assert budget_allows(target, policy, price, quote)
    fee, p = Fraction(quote["total_cost"]), Fraction(price)
    equity = 950000 + 4000 * p - fee
    assert (4000 + target["shares"]) * p <= equity / 10
    assert 950000 - target["shares"] * p - fee >= equity * 9 / 10


@pytest.mark.parametrize("change", ["policy", "fee", "tick", "price", "holdings", "cash", "gross"])
def test_actual_effect_cannot_cross_frozen_budget(change: str) -> None:
    target, policy, params = budget_case()
    target, policy = deepcopy(target), deepcopy(policy)
    price = "10"
    quote = cost_quote(params, Decimal(price), target["shares"])
    if change == "policy":
        policy["policy_snapshot_ref"]["object_id"] = "other"
    elif change == "fee":
        quote["total_cost"] = "100000"
    elif change == "tick":
        price = "10.001"
    elif change == "price":
        price = "10.51"
    elif change == "holdings":
        target["held_shares"] = 100000
    elif change == "cash":
        target["confirmed_cash"] = "1"
    else:
        quote["notional"] = "1"
    assert not budget_allows(target, policy, price, quote)


def test_execution_budget_is_independent_of_decimal_precision() -> None:
    target, policy, params = budget_case()
    expected = cost_quote(params, Decimal("10.50"), target["shares"])
    with localcontext() as ctx:
        ctx.prec = 2
        assert cost_quote(params, Decimal("10.50"), target["shares"]) == expected
        assert budget_allows(target, policy, "10.50", expected)
