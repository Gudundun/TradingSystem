"""Pure whole-lot sizing for one incremental BUY on an existing PortfolioState.

``size_incremental_buy`` is a pure function of the exact strings and integers it
receives. It reads no database, file, clock, network or random source, and it
never approves, authorizes, executes, writes a Ledger, or decides PIT, Owner,
policy or execution eligibility. No financial parameter has a default: every
price, tick, rate, movement bound and share count must be supplied explicitly.

The two frozen risk limits are contract constants here, not policy chosen by
this module: a 10% single-instrument cap and a 90% post-trade cash floor. With
confirmed cash ``C``, held shares ``H``, legal planning price ``p``, allowed
movement ``m``, conservative price ``P = p * (1 + m)``, fee+tax rate ``r`` and a
candidate increment ``Q``, both limits must hold simultaneously:

    (H + Q) * P <= 0.10 * (C + H * P - Q * P * r)
    C - Q * P * (1 + r) >= 0.90 * (C + H * P - Q * P * r)

Each inequality is solved exactly for ``Q`` and the tighter bound is floored to
a whole multiple of ``lot_shares``. The result is the largest admissible whole
lot; when no positive whole lot fits, ``ValueError`` is raised. Arithmetic is
exact rational (``Fraction``). ``Decimal`` is used only to parse finite decimal
text and to inspect its exact digit/scale, so the ambient Decimal precision and
rounding mode cannot change any result.

Returned amounts are canonical finite decimal text: no exponent, no plus sign,
no trailing fractional zeros, and zero is ``"0"``. ``shares`` is an exact
integer. Nothing here is an investment policy, a Plan, an approval or a trade.
"""

import re
from decimal import Decimal
from fractions import Fraction
from typing import Any, Final

__all__ = ["size_incremental_buy"]

# Frozen contract pair copied from the approved re-planning contract. They are
# not tunable defaults and must not be changed by this module.
_MAX_INSTRUMENT_FRACTION: Final = Fraction(1, 10)
_MIN_CASH_FRACTION: Final = Fraction(9, 10)

# Same exact-text boundary the adopted Execution cost quote uses.
_MAX_DECIMAL_DIGITS: Final = 36
_MAX_DECIMAL_SCALE: Final = 18

_DECIMAL_TEXT: Final = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")


def _exact_decimal(value: object, name: str) -> Decimal:
    """Parse strict finite decimal text; never accept float, bool, int or exponent."""
    if type(value) is not str:
        raise ValueError(f"{name} must be an exact decimal string")
    if _DECIMAL_TEXT.fullmatch(value) is None:
        raise ValueError(f"{name} is not a plain finite decimal text")
    parsed = Decimal(value)
    if not parsed.is_finite():
        raise ValueError(f"{name} must be finite")
    digits, exponent = parsed.as_tuple().digits, parsed.as_tuple().exponent
    if not isinstance(exponent, int):
        raise ValueError(f"{name} must be finite")
    if len(digits) > _MAX_DECIMAL_DIGITS:
        raise ValueError(f"{name} exceeds {_MAX_DECIMAL_DIGITS} exact digits")
    if abs(exponent) > _MAX_DECIMAL_SCALE:
        raise ValueError(f"{name} exceeds exact scale {_MAX_DECIMAL_SCALE}")
    return parsed


def _exact_integer(value: object, name: str, *, minimum: int) -> int:
    """Accept only a real ``int`` at or above ``minimum``; ``bool`` is not an int here."""
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an exact integer >= {minimum}")
    return value


def _scaled_integer_text(coefficient: int, scale: int) -> str:
    """Render ``coefficient / 10**scale`` as plain canonical decimal text."""
    sign = "-" if coefficient < 0 else ""
    digits = str(abs(coefficient))
    if scale == 0:
        return sign + digits
    digits = digits.rjust(scale + 1, "0")
    text = f"{sign}{digits[:-scale]}.{digits[-scale:]}".rstrip("0").rstrip(".")
    return text


def _canonical(value: Fraction) -> str:
    """Return the exact finite decimal text of a rational, never rounded."""
    if value == 0:
        return "0"
    denominator = value.denominator
    twos = fives = 0
    while denominator % 2 == 0:
        denominator //= 2
        twos += 1
    while denominator % 5 == 0:
        denominator //= 5
        fives += 1
    if denominator != 1:
        raise ValueError("Result has no finite decimal representation")
    scale = max(twos, fives)
    coefficient = value.numerator * (10**scale // value.denominator)
    return _scaled_integer_text(coefficient, scale)


def size_incremental_buy(
    *,
    confirmed_cash: str,
    held_shares: int,
    price: str,
    price_tick: str,
    lot_shares: int,
    fee_rate: str,
    tax_rate: str,
    max_price_movement_fraction: str,
) -> dict[str, Any]:
    """Return the largest whole-lot increment satisfying both frozen limits.

    ``confirmed_cash`` is confirmed cash ``C``; ``held_shares`` is the existing
    position ``H`` (nonnegative, not necessarily a whole lot); ``price`` is the
    legal planning price ``p`` and must be an exact multiple of ``price_tick``;
    ``fee_rate`` and ``tax_rate`` sum to ``r``; ``max_price_movement_fraction``
    is ``m`` and yields the conservative price ``P = p * (1 + m)``. The function
    rejects every non-finite, unknown, mistyped, off-tick, out-of-range or
    no-positive-lot input instead of defaulting, clamping or rounding a price.

    This sizing is arithmetic only. It does not prove PIT legality, policy
    consistency, approval, execution availability or a second-buy chain.
    """
    cash = _exact_decimal(confirmed_cash, "confirmed_cash")
    held = _exact_integer(held_shares, "held_shares", minimum=0)
    planning_price = _exact_decimal(price, "price")
    tick = _exact_decimal(price_tick, "price_tick")
    lot = _exact_integer(lot_shares, "lot_shares", minimum=1)
    fee = _exact_decimal(fee_rate, "fee_rate")
    tax = _exact_decimal(tax_rate, "tax_rate")
    movement = _exact_decimal(max_price_movement_fraction, "max_price_movement_fraction")

    if cash < 0:
        raise ValueError("confirmed_cash must be nonnegative")
    if planning_price <= 0 or tick <= 0:
        raise ValueError("price and price_tick must be positive")
    for name, rate in (
        ("fee_rate", fee),
        ("tax_rate", tax),
        ("max_price_movement_fraction", movement),
    ):
        if rate < 0 or rate > 1:
            raise ValueError(f"{name} must lie in [0, 1]")

    cash_exact = Fraction(cash)
    price_exact = Fraction(planning_price)
    tick_exact = Fraction(tick)
    if (price_exact / tick_exact).denominator != 1:
        raise ValueError("price must align exactly to price_tick")

    maximum_price = price_exact * (1 + Fraction(movement))
    combined_rate = Fraction(fee) + Fraction(tax)

    # Solve each primary inequality for Q with exact rationals. Both are kept
    # separate so the binding constraint is not assumed from the 10%/90% pair.
    instrument_bound = (
        _MAX_INSTRUMENT_FRACTION * cash_exact
        - (1 - _MAX_INSTRUMENT_FRACTION) * held * maximum_price
    ) / (maximum_price * (1 + _MAX_INSTRUMENT_FRACTION * combined_rate))
    cash_bound = (
        (1 - _MIN_CASH_FRACTION) * cash_exact - _MIN_CASH_FRACTION * held * maximum_price
    ) / (maximum_price * (1 + (1 - _MIN_CASH_FRACTION) * combined_rate))
    share_bound = min(instrument_bound, cash_bound)

    if share_bound <= 0:
        raise ValueError("No positive headroom under the frozen caps")
    whole_lots = int(share_bound / lot)
    if whole_lots <= 0:
        raise ValueError("Headroom does not fund one whole lot")
    shares = whole_lots * lot

    planning_market_value = held * price_exact
    equity = cash_exact + planning_market_value
    fee_budget = shares * maximum_price * combined_rate
    remaining_cash = cash_exact - shares * maximum_price - fee_budget
    post_equity = cash_exact + held * maximum_price - fee_budget
    post_market_value = (held + shares) * maximum_price

    return {
        "planning_market_value": _canonical(planning_market_value),
        "equity": _canonical(equity),
        "maximum_price": _canonical(maximum_price),
        "fee_budget": _canonical(fee_budget),
        "remaining_cash": _canonical(remaining_cash),
        "post_equity": _canonical(post_equity),
        "post_market_value": _canonical(post_market_value),
        "shares": shares,
    }
