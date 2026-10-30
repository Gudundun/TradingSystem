"""Focused acceptance tests for the pure incremental-BUY sizing function.

Every number below is an arbitrary synthetic test vector. None of it is an
adopted investment limit, price, fee schedule or trade instruction. Expected
values are derived here from the two frozen primary inequalities and, where
small enough, from an exhaustive whole-lot search, not from the implementation's
closed form.
"""

import inspect
from dataclasses import dataclass
from decimal import (
    ROUND_CEILING,
    ROUND_DOWN,
    ROUND_FLOOR,
    ROUND_HALF_EVEN,
    ROUND_UP,
    Decimal,
    getcontext,
    localcontext,
)
from fractions import Fraction
from typing import Any

import pytest

from trading_system.pcr.replanning_math import size_incremental_buy

AMOUNT_FIELDS = (
    "planning_market_value",
    "equity",
    "maximum_price",
    "fee_budget",
    "remaining_cash",
    "post_equity",
    "post_market_value",
)
PARAMETERS = (
    "confirmed_cash",
    "held_shares",
    "price",
    "price_tick",
    "lot_shares",
    "fee_rate",
    "tax_rate",
    "max_price_movement_fraction",
)
BASE: dict[str, Any] = {
    "confirmed_cash": "100000",
    "held_shares": 0,
    "price": "10",
    "price_tick": "0.01",
    "lot_shares": 100,
    "fee_rate": "0.0003",
    "tax_rate": "0.001",
    "max_price_movement_fraction": "0.01",
}


def call(**overrides: object) -> dict[str, Any]:
    """Call the frozen interface with explicit per-case overrides only."""
    return size_incremental_buy(**{**BASE, **overrides})


def exact(text: str) -> Fraction:
    return Fraction(Decimal(text))


@dataclass(frozen=True)
class Scenario:
    """One explicit synthetic state; all arithmetic below is independent."""

    cash: str
    held: int
    price: str
    tick: str
    lot: int
    fee: str
    tax: str
    movement: str

    @property
    def maximum_price(self) -> Fraction:
        return exact(self.price) * (1 + exact(self.movement))

    @property
    def combined_rate(self) -> Fraction:
        return exact(self.fee) + exact(self.tax)

    def call(self) -> dict[str, Any]:
        return size_incremental_buy(
            confirmed_cash=self.cash,
            held_shares=self.held,
            price=self.price,
            price_tick=self.tick,
            lot_shares=self.lot,
            fee_rate=self.fee,
            tax_rate=self.tax,
            max_price_movement_fraction=self.movement,
        )

    def feasible(self, shares: int) -> bool:
        """Apply both frozen primary inequalities directly in exact rationals."""
        maximum_price = self.maximum_price
        fee_budget = shares * maximum_price * self.combined_rate
        remaining_cash = exact(self.cash) - shares * maximum_price - fee_budget
        post_equity = exact(self.cash) + self.held * maximum_price - fee_budget
        post_market_value = (self.held + shares) * maximum_price
        return (
            post_market_value <= Fraction(1, 10) * post_equity
            and remaining_cash >= Fraction(9, 10) * post_equity
        )

    def brute_force_shares(self) -> int:
        shares = 0
        while self.feasible(shares + self.lot):
            shares += self.lot
        return shares


SCENARIOS = (
    Scenario("20000", 0, "10", "0.01", 100, "0.0003", "0.001", "0.01"),
    Scenario("50000", 300, "10", "0.01", 100, "0.0003", "0.001", "0.1"),
    Scenario("123456.78", 1250, "7.89", "0.01", 100, "0.00025", "0.0005", "0.02"),
)


def assert_canonical(text: object, expected: Fraction) -> None:
    """Check canonical finite decimal text and its exact value."""
    assert type(text) is str
    assert "e" not in text and "E" not in text and "+" not in text
    assert text != "-0"
    if "." in text:
        whole, fractional = text.split(".", 1)
        assert whole.lstrip("-").isdigit() and fractional.isdigit()
        assert not fractional.endswith("0")
    else:
        assert text.lstrip("-").isdigit()
        assert text == "0" or not text.lstrip("-").startswith("0")
    assert Fraction(Decimal(text)) == expected


def assert_exact_vector(scenario: Scenario, result: dict[str, Any]) -> None:
    """Rebuild every amount from the primary definitions and compare exactly."""
    shares = result["shares"]
    assert type(shares) is int
    maximum_price = scenario.maximum_price
    fee_budget = shares * maximum_price * scenario.combined_rate
    assert_canonical(result["planning_market_value"], scenario.held * exact(scenario.price))
    assert_canonical(result["equity"], exact(scenario.cash) + scenario.held * exact(scenario.price))
    assert_canonical(result["maximum_price"], maximum_price)
    assert_canonical(result["fee_budget"], fee_budget)
    remaining_cash = exact(scenario.cash) - shares * maximum_price - fee_budget
    post_equity = exact(scenario.cash) + scenario.held * maximum_price - fee_budget
    assert_canonical(result["remaining_cash"], remaining_cash)
    assert_canonical(result["post_equity"], post_equity)
    assert_canonical(result["post_market_value"], (scenario.held + shares) * maximum_price)
    assert remaining_cash + (scenario.held + shares) * maximum_price == post_equity
    assert exact(result["remaining_cash"]) + exact(result["post_market_value"]) == exact(
        result["post_equity"]
    )


def test_signature_is_keyword_only_without_financial_defaults() -> None:
    signature = inspect.signature(size_incremental_buy)
    assert tuple(signature.parameters) == PARAMETERS
    for parameter in signature.parameters.values():
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
        assert parameter.default is inspect.Parameter.empty


def test_result_shape_and_types_are_exact() -> None:
    result = call()
    assert set(result) == {*AMOUNT_FIELDS, "shares"}
    assert type(result["shares"]) is int
    for field in AMOUNT_FIELDS:
        assert type(result[field]) is str


def test_zero_holdings_first_buy_keeps_conservative_price_and_fee_budget() -> None:
    result = call()
    assert result == {
        "planning_market_value": "0",
        "equity": "100000",
        "maximum_price": "10.1",
        "fee_budget": "11.817",
        "remaining_cash": "90898.183",
        "post_equity": "99988.183",
        "post_market_value": "9090",
        "shares": 900,
    }
    scenario = Scenario("100000", 0, "10", "0.01", 100, "0.0003", "0.001", "0.01")
    assert scenario.feasible(result["shares"])
    assert not scenario.feasible(result["shares"] + scenario.lot)


def test_held_shares_use_conservative_market_value_not_cost_or_planning_price() -> None:
    scenario = Scenario("50000", 300, "10", "0.01", 100, "0.0003", "0.001", "0.1")
    result = scenario.call()
    assert result == {
        "planning_market_value": "3000",
        "equity": "53000",
        "maximum_price": "11",
        "fee_budget": "1.43",
        "remaining_cash": "48898.57",
        "post_equity": "53298.57",
        "post_market_value": "4400",
        "shares": 100,
    }
    # Valuing the existing position at the planning price instead of P would
    # wrongly admit 200 shares; the conservative market value binds at 100.
    at_planning_price = (Fraction(1, 10) * exact("50000") - Fraction(9, 10) * 300 * exact("10")) / (
        exact("10") * (1 + Fraction(1, 10) * exact("0.0013"))
    )
    assert int(at_planning_price / 100) == 2
    assert result["shares"] == 100


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_largest_whole_lot_matches_independent_exhaustive_search(
    scenario: Scenario,
) -> None:
    result = scenario.call()
    shares = result["shares"]
    assert shares == scenario.brute_force_shares()
    assert scenario.feasible(shares)
    assert not scenario.feasible(shares + scenario.lot)
    assert_exact_vector(scenario, result)


def test_fee_budget_reduces_post_equity_and_cash_closes_exactly() -> None:
    scenario = Scenario("75000.55", 300, "12.34", "0.01", 100, "0.0003", "0.0005", "0.03")
    result = scenario.call()
    assert_exact_vector(scenario, result)
    assert exact(result["remaining_cash"]) + exact(result["post_market_value"]) == exact(
        result["post_equity"]
    )
    no_fee_post_equity = exact("75000.55") + 300 * scenario.maximum_price
    assert no_fee_post_equity - exact(result["post_equity"]) == exact(result["fee_budget"])


def test_equality_boundary_is_admissible_with_zero_fees() -> None:
    scenario = Scenario("100000", 0, "10", "0.01", 100, "0", "0", "0")
    result = scenario.call()
    assert result["shares"] == 1000
    assert result["post_market_value"] == "10000"
    assert result["remaining_cash"] == "90000"
    assert result["post_equity"] == "100000"
    assert result["fee_budget"] == "0"
    assert exact(result["remaining_cash"]) == Fraction(9, 10) * exact(result["post_equity"])
    assert scenario.feasible(1000)
    assert not scenario.feasible(1100)


def test_single_share_lot_uses_full_exact_headroom() -> None:
    scenario = Scenario("1000", 0, "10", "0.01", 1, "0", "0", "0")
    result = scenario.call()
    assert result["shares"] == 10
    assert result["post_market_value"] == "100"
    assert exact(result["remaining_cash"]) == Fraction(9, 10) * exact(result["post_equity"])


def test_first_order_leaves_mathematically_feasible_second_buy_at_new_legal_price() -> None:
    first = call()
    assert first["shares"] == 900
    # Pure arithmetic continuation only: a later, lower legal planning price is a
    # new input. This does not claim a new Plan, approval or execution chain.
    second_scenario = Scenario(
        first["remaining_cash"],
        900,
        "8",
        "0.01",
        100,
        "0.0003",
        "0.001",
        "0.01",
    )
    second = second_scenario.call()
    assert second == {
        "planning_market_value": "7200",
        "equity": "98098.183",
        "maximum_price": "8.08",
        "fee_budget": "3.1512",
        "remaining_cash": "88471.0318",
        "post_equity": "98167.0318",
        "post_market_value": "9696",
        "shares": 300,
    }
    assert second["shares"] > 0
    assert second_scenario.feasible(second["shares"])
    assert not second_scenario.feasible(second["shares"] + second_scenario.lot)


def test_tick_alignment_accepts_exact_multiples() -> None:
    assert call(price="10.01", price_tick="0.01")["maximum_price"] == "10.1101"
    assert call(price="10.005", price_tick="0.001")["maximum_price"] == "10.10505"


def test_decimal_boundary_accepts_thirty_six_digits_and_scale_eighteen() -> None:
    huge = call(
        confirmed_cash="1" + "0" * 35,
        price="1",
        price_tick="0.01",
        lot_shares=1,
        fee_rate="0",
        tax_rate="0",
        max_price_movement_fraction="0",
    )
    assert huge["shares"] == 10**34
    assert huge["post_market_value"] == "1" + "0" * 34
    assert huge["remaining_cash"] == "9" + "0" * 34

    tiny_rate = call(fee_rate="0.000000000000000001", tax_rate="0", max_price_movement_fraction="0")
    assert tiny_rate["shares"] == 900
    scenario = Scenario("100000", 0, "10", "0.01", 100, "0.000000000000000001", "0", "0")
    assert tiny_rate["shares"] == scenario.brute_force_shares()


def test_exact_zero_headroom_is_rejected() -> None:
    with pytest.raises(ValueError, match="[Hh]eadroom"):
        call(confirmed_cash="9000", held_shares=100, max_price_movement_fraction="0")


def test_negative_headroom_is_rejected() -> None:
    with pytest.raises(ValueError, match="[Hh]eadroom"):
        call(confirmed_cash="8999.99", held_shares=100, max_price_movement_fraction="0")


def test_positive_headroom_below_one_whole_lot_is_rejected() -> None:
    with pytest.raises(ValueError, match="[Hh]eadroom"):
        call(confirmed_cash="1000", held_shares=0)


def test_unknown_keyword_is_rejected() -> None:
    with pytest.raises(TypeError):
        size_incremental_buy(**{**BASE, "slippage": "0"})


INVALID_CASES = (
    pytest.param({"confirmed_cash": 100}, id="cash-int"),
    pytest.param({"confirmed_cash": True}, id="cash-bool"),
    pytest.param({"confirmed_cash": 100.0}, id="cash-float"),
    pytest.param({"confirmed_cash": "1e5"}, id="cash-exponent"),
    pytest.param({"confirmed_cash": " 100"}, id="cash-whitespace"),
    pytest.param({"confirmed_cash": "100 "}, id="cash-trailing-whitespace"),
    pytest.param({"confirmed_cash": "100."}, id="cash-trailing-point"),
    pytest.param({"confirmed_cash": ".5"}, id="cash-leading-point"),
    pytest.param({"confirmed_cash": "+100"}, id="cash-plus"),
    pytest.param({"confirmed_cash": "1_000"}, id="cash-underscore"),
    pytest.param({"confirmed_cash": ""}, id="cash-empty"),
    pytest.param({"confirmed_cash": "NaN"}, id="cash-nan"),
    pytest.param({"confirmed_cash": "Infinity"}, id="cash-infinity"),
    pytest.param({"confirmed_cash": "-Infinity"}, id="cash-negative-infinity"),
    pytest.param({"confirmed_cash": "-1"}, id="cash-negative"),
    pytest.param({"confirmed_cash": "0." + "0" * 18 + "1"}, id="cash-scale-19"),
    pytest.param({"confirmed_cash": "1" * 37}, id="cash-37-digits"),
    pytest.param({"held_shares": "900"}, id="held-string"),
    pytest.param({"held_shares": True}, id="held-bool"),
    pytest.param({"held_shares": -1}, id="held-negative"),
    pytest.param({"held_shares": 900.0}, id="held-float"),
    pytest.param({"price": "0"}, id="price-zero"),
    pytest.param({"price": "-10"}, id="price-negative"),
    pytest.param({"price": "10.005"}, id="price-off-tick"),
    pytest.param({"price": "NaN"}, id="price-nan"),
    pytest.param({"price": "1e1"}, id="price-exponent"),
    pytest.param({"price_tick": "0"}, id="tick-zero"),
    pytest.param({"price_tick": "-0.01"}, id="tick-negative"),
    pytest.param({"price": "10.0005", "price_tick": "0.001"}, id="price-off-fine-tick"),
    pytest.param({"lot_shares": 0}, id="lot-zero"),
    pytest.param({"lot_shares": -100}, id="lot-negative"),
    pytest.param({"lot_shares": "100"}, id="lot-string"),
    pytest.param({"lot_shares": True}, id="lot-bool"),
    pytest.param({"lot_shares": 100.0}, id="lot-float"),
    pytest.param({"fee_rate": "1.0001"}, id="fee-above-one"),
    pytest.param({"fee_rate": "-0.0001"}, id="fee-negative"),
    pytest.param({"fee_rate": 0.0003}, id="fee-float"),
    pytest.param({"fee_rate": True}, id="fee-bool"),
    pytest.param({"fee_rate": "NaN"}, id="fee-nan"),
    pytest.param({"tax_rate": "1.5"}, id="tax-above-one"),
    pytest.param({"tax_rate": "-0.001"}, id="tax-negative"),
    pytest.param({"max_price_movement_fraction": "-0.1"}, id="movement-negative"),
    pytest.param({"max_price_movement_fraction": "1.0001"}, id="movement-above-one"),
    pytest.param({"max_price_movement_fraction": 0.01}, id="movement-float"),
    pytest.param({"max_price_movement_fraction": "0." + "0" * 18 + "1"}, id="movement-scale-19"),
)


@pytest.mark.parametrize("overrides", INVALID_CASES)
def test_invalid_inputs_are_rejected(overrides: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        call(**overrides)


def test_result_is_independent_of_ambient_decimal_context() -> None:
    baseline = call()
    for rounding in (ROUND_UP, ROUND_DOWN, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN):
        with localcontext() as context:
            context.prec = 1
            context.rounding = rounding
            assert call() == baseline

    precision, rounding = getcontext().prec, getcontext().rounding
    try:
        getcontext().prec = 1
        getcontext().rounding = ROUND_UP
        assert call() == baseline
    finally:
        getcontext().prec = precision
        getcontext().rounding = rounding
