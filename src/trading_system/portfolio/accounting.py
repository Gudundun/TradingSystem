"""Adopted TEST-only pure posting and settlement rules; no IO or write authority.

See ``docs/development/portfolio-accounting.md``. Money is kept as exact
``Decimal``/``Fraction`` values and the returned strings never depend on the
ambient Decimal precision or rounding mode.
"""

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Any
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")
_OPEN = "OPEN"
_CLOSED = "CLOSED"
_DIRECTIONS = {"BUY", "SELL"}


def _field(record: dict[str, Any], key: str) -> Any:
    if key not in record:
        raise ValueError(f"Missing {key}")
    return record[key]


def _exact_decimal(value: object, name: str) -> Decimal:
    """Accept string/Decimal/int only; never binary floats, bools or non-finite."""
    if isinstance(value, bool) or isinstance(value, float):
        raise ValueError(f"{name} must be an exact decimal, not float/bool")
    if isinstance(value, Decimal):
        exact = value
    elif isinstance(value, int):
        exact = Decimal(value)
    elif isinstance(value, str):
        try:
            exact = Decimal(value)
        except InvalidOperation as error:
            raise ValueError(f"{name} is not an exact decimal") from error
    else:
        raise ValueError(f"{name} must be an exact decimal value")
    if not exact.is_finite():
        raise ValueError(f"{name} must be finite")
    return exact


def _aware(value: object, name: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be an ISO datetime string")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise ValueError(f"{name} is not an ISO datetime") from error
    if parsed.utcoffset() is None:
        raise ValueError(f"{name} must be timezone aware")
    return parsed


def _iso_date(value: object, name: str) -> date:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be an ISO date string")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as error:
        raise ValueError(f"{name} is not an ISO date") from error
    if parsed.isoformat() != value:
        raise ValueError(f"{name} must use canonical ISO form")
    return parsed


def _exact_ref(value: object, name: str) -> dict[str, str]:
    if not isinstance(value, dict) or set(value) != {"object_id", "version"}:
        raise ValueError(f"{name} must be an exact reference")
    object_id = value["object_id"]
    version = value["version"]
    if type(object_id) is not str or not object_id:
        raise ValueError(f"{name} object_id is invalid")
    if (
        type(version) is not str
        or not version.isascii()
        or not version.isdigit()
        or version[0] == "0"
    ):
        raise ValueError(f"{name} version is invalid")
    return {"object_id": object_id, "version": version}


def _decimal_from_scaled_integer(coefficient: int, scale: int) -> Decimal:
    """Build an exact Decimal from ``coefficient / 10**scale`` without context."""
    sign = "-" if coefficient < 0 else ""
    digits = str(abs(coefficient)).rjust(scale + 1, "0")
    if scale:
        text = f"{sign}{digits[:-scale]}.{digits[-scale:]}"
    else:
        text = sign + digits
    return Decimal(text)


def _decimal_from_fraction(value: Fraction) -> Decimal:
    """Convert a rational that has a finite decimal expansion, exactly."""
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
    return _decimal_from_scaled_integer(coefficient, scale)


def _canonical(value: Decimal) -> str:
    """Plain, non-exponential, no negative zero, no trailing fractional zeros."""
    if not value.is_finite():
        raise ValueError("Monetary result must be finite")
    if value == 0:
        return "0"
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _round_half_even_12(value: Fraction) -> Decimal:
    """Round a nonnegative rational to 12 decimal places, HALF_EVEN, exactly."""
    scaled = value * 10**12
    quotient, remainder = divmod(scaled.numerator, scaled.denominator)
    doubled = remainder * 2
    if doubled > scaled.denominator or (doubled == scaled.denominator and quotient % 2 == 1):
        quotient += 1
    return _decimal_from_scaled_integer(quotient, 12)


def post_fill(fill: dict[str, Any], current_shares: int, current_cost: str) -> dict[str, Any]:
    """Return the exact TEST posting deltas for one confirmed Execution Fill."""
    if not isinstance(fill, dict):
        raise ValueError("Fill must be a mapping")
    direction = _field(fill, "direction")
    if type(direction) is not str or direction not in _DIRECTIONS:
        raise ValueError("Fill direction must be BUY or SELL")
    quantity = _field(fill, "shares")
    if type(quantity) is not int or quantity <= 0:
        raise ValueError("Fill shares must be a positive exact integer")
    price = _exact_decimal(_field(fill, "price"), "price")
    if price <= 0:
        raise ValueError("Fill price must be positive")
    currency = _field(fill, "currency")
    if type(currency) is not str or currency != "CNY":
        raise ValueError("Fill currency must be CNY")

    costs = _field(fill, "costs")
    if not isinstance(costs, dict):
        raise ValueError("Fill costs must be a mapping")
    if _field(costs, "is_fill_cost_fact") is not True:
        raise ValueError("Confirmed Fill costs required")
    if _field(costs, "currency") != "CNY":
        raise ValueError("Cost currency must be CNY")
    if _field(costs, "rounding") != "EXACT_DECIMAL_NO_ROUNDING@1":
        raise ValueError("Exact unrounded cost quote required")
    if _field(costs, "slippage_model") != "ZERO_V1":
        raise ValueError("Only zero-slippage TEST costs are accepted")
    slippage = _exact_decimal(_field(costs, "slippage_cost"), "slippage_cost")
    if slippage != 0:
        raise ValueError("Slippage must not be deducted again")

    notional = _exact_decimal(_field(costs, "notional"), "notional")
    fee = _exact_decimal(_field(costs, "fee"), "fee")
    tax = _exact_decimal(_field(costs, "tax"), "tax")
    total_cost = _exact_decimal(_field(costs, "total_cost"), "total_cost")
    if fee < 0 or tax < 0 or total_cost < 0 or notional < 0:
        raise ValueError("Cost components must be nonnegative")
    gross = Fraction(price) * quantity
    if Fraction(notional) != gross:
        raise ValueError("Notional must equal price times shares")
    if Fraction(total_cost) != Fraction(fee) + Fraction(tax):
        raise ValueError("Total cost must equal fee plus tax")

    if type(current_shares) is not int or current_shares < 0:
        raise ValueError("Current shares must be a nonnegative exact integer")
    held_cost = _exact_decimal(current_cost, "current_cost")
    if held_cost < 0:
        raise ValueError("Current cost must be nonnegative")
    if current_shares == 0 and held_cost != 0:
        raise ValueError("Zero shares require zero cost")

    fee_fraction, tax_fraction = Fraction(fee), Fraction(tax)
    if direction == "BUY":
        outflow = gross + fee_fraction + tax_fraction
        return {
            "shares_delta": quantity,
            "cash_delta": _canonical(_decimal_from_fraction(-outflow)),
            "cost_delta": _canonical(_decimal_from_fraction(outflow)),
            "realized_pnl_delta": "0",
        }

    if quantity > current_shares:
        raise ValueError("Cannot sell more shares than held")
    net_cash = gross - fee_fraction - tax_fraction
    held_fraction = Fraction(held_cost)
    if quantity == current_shares:
        allocated = held_fraction
    else:
        allocated = Fraction(_round_half_even_12(held_fraction * quantity / current_shares))
        if allocated > held_fraction:
            allocated = held_fraction
    return {
        "shares_delta": -quantity,
        "cash_delta": _canonical(_decimal_from_fraction(net_cash)),
        "cost_delta": _canonical(_decimal_from_fraction(-allocated)),
        "realized_pnl_delta": _canonical(_decimal_from_fraction(net_cash - allocated)),
    }


def _calendar_sessions(value: object) -> tuple[date, date, dict[date, str]]:
    """Validate D&E's TradingCalendar JSON and index its explicit sessions."""
    if not isinstance(value, dict):
        raise ValueError("Calendar must be a mapping")
    if value.get("kind") != "CALENDAR":
        raise ValueError("Calendar kind is invalid")
    if value.get("timezone") != "Asia/Shanghai":
        raise ValueError("Calendar timezone must be Asia/Shanghai")
    start = _iso_date(_field(value, "start"), "calendar start")
    end = _iso_date(_field(value, "end"), "calendar end")
    if end < start or (end - start).days >= 3700:
        raise ValueError("Calendar range is invalid")
    sessions = _field(value, "sessions")
    if not isinstance(sessions, list) or not sessions:
        raise ValueError("Calendar sessions are missing")
    days: dict[date, str] = {}
    previous: date | None = None
    for entry in sessions:
        if not isinstance(entry, dict):
            raise ValueError("Calendar session is invalid")
        day = _iso_date(_field(entry, "day"), "session day")
        status = _field(entry, "status")
        if type(status) is not str or status not in {_OPEN, _CLOSED}:
            raise ValueError("Calendar session status is invalid")
        if day in days:
            raise ValueError("Calendar session is duplicated")
        if previous is not None and day != previous + timedelta(days=1):
            raise ValueError("Calendar requires explicit ordered coverage")
        previous = day
        days[day] = status
    expected = (end - start).days + 1
    if len(days) != expected or start not in days or end not in days:
        raise ValueError("Calendar requires explicit complete coverage")
    return start, end, days


def settlement(fill: dict[str, Any], calendar: dict[str, Any] | None) -> dict[str, Any]:
    """Return T+1 sellability from the exact original calendar or UNKNOWN."""
    if not isinstance(fill, dict):
        raise ValueError("Fill must be a mapping")
    market_at = _aware(_field(fill, "market_at"), "market_at")
    published_at = _aware(_field(fill, "published_at"), "published_at")
    fill_ref = _exact_ref(_field(fill, "calendar_ref"), "calendar_ref")
    trade_date = market_at.astimezone(SHANGHAI).date()
    result: dict[str, Any] = {
        "status": "UNKNOWN",
        "trade_date": trade_date.isoformat(),
        "unlock_at": None,
        "calendar_ref": fill_ref,
    }
    if calendar is None:
        return result
    if not isinstance(calendar, dict):
        raise ValueError("Calendar envelope must be a mapping")
    envelope_ref = _exact_ref(_field(calendar, "calendar_ref"), "calendar_ref")
    if envelope_ref != fill_ref:
        raise ValueError("Calendar reference does not match the Fill")
    available_at = _aware(_field(calendar, "system_available_at"), "system_available_at")
    if available_at > published_at:
        raise ValueError("Calendar was not available at Fill publication")
    start, end, days = _calendar_sessions(_field(calendar, "calendar"))
    if not start <= trade_date <= end:
        return result
    if days[trade_date] == _CLOSED:
        raise ValueError("Trade date is explicitly CLOSED")
    unlock_day = trade_date + timedelta(days=1)
    while unlock_day <= end and days[unlock_day] != _OPEN:
        unlock_day += timedelta(days=1)
    if unlock_day > end:
        return result
    unlock_local = datetime.combine(unlock_day, time(0, 0), tzinfo=SHANGHAI)
    result["status"] = "KNOWN"
    result["unlock_at"] = unlock_local.astimezone(UTC).isoformat()
    return result
