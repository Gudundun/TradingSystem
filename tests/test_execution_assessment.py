"""Explicit test vectors; numeric values are not real trading policy."""

from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from typing import Any

import pytest

from tests.test_execution_opening import ELIGIBLE, _case
from trading_system.execution.application import assess, cost_quote
from trading_system.governance.execution_policy import ExecutionParameters


def parameters(**changes: Any) -> dict[str, Any]:
    return {
        "provenance": "SYNTHETIC_TEST",
        "declaration": "EXPLICIT_TEST_VECTOR_NOT_PRODUCTION_POLICY",
        "scenario_version": "SYNTHETIC:T14:vector@1",
        "execution_model": "execution.next-trading-day-open@1",
        "cost_model": "execution.proportional-cost@1",
        "slippage_model": "ZERO_V1",
        "currency": "CNY",
        "price_unit": "CNY_PER_SHARE",
        "rate_unit": "FRACTION_OF_NOTIONAL",
        "age_unit": "SECOND",
        "movement_unit": "ABSOLUTE_FRACTION_OF_PLAN_PRICE",
        "fee_rate": "0",
        "tax_rate": "0",
        "max_data_age_seconds": "86400",
        "max_price_movement_fraction": "0.01",
        **changes,
    }


def authorization() -> dict[str, Any]:
    return {
        "issued_at": ELIGIBLE.isoformat(),
        "valid_from": ELIGIBLE.isoformat(),
        "expires_at": (ELIGIBLE + timedelta(minutes=5)).isoformat(),
        "economic_target": {"price": "12.001", "shares": 26, "currency": "CNY"},
        "action_scope": {"instrument": "002594.SZ", "shares": 26},
    }


@pytest.mark.parametrize("field", list(parameters()))
def test_every_parameter_is_explicit(field: str) -> None:
    value = parameters()
    del value[field]
    with pytest.raises(ValueError):
        ExecutionParameters.model_validate(value)


@pytest.mark.parametrize("bad", [None, True, 0, 0.01, "NaN", "Infinity", "-1", "1.1", "", "abc"])
def test_invalid_rate_never_defaults_to_zero(bad: Any) -> None:
    with pytest.raises(ValueError):
        ExecutionParameters.model_validate(parameters(fee_rate=bad))


@pytest.mark.parametrize(
    "field,value",
    [
        ("age_unit", "DAY"),
        ("currency", "USD"),
        ("slippage_model", "ESTIMATED"),
        ("rate_unit", "BPS"),
        ("max_data_age_seconds", "-0.1"),
        ("max_price_movement_fraction", "-1"),
        ("cost_model", "latest"),
    ],
)
def test_units_models_and_limits_are_frozen(field: str, value: Any) -> None:
    with pytest.raises(ValueError):
        ExecutionParameters.model_validate(parameters(**{field: value}))


def test_exact_costs_and_explicit_zero_under_low_decimal_precision() -> None:
    p = ExecutionParameters.model_validate(parameters(fee_rate="0.0003", tax_rate="0.001"))
    with localcontext() as context:
        context.prec = 3
        quote = cost_quote(p, Decimal("12.001"), 26)
    assert quote["notional"] == "312.026"
    assert Decimal(quote["fee"]) == Decimal("0.0936078")
    assert Decimal(quote["tax"]) == Decimal("0.312026")
    assert Decimal(quote["total_cost"]) == Decimal("0.4056338")
    assert quote["slippage_cost"] == "0" and not quote["is_fill_cost_fact"]
    zero = cost_quote(ExecutionParameters.model_validate(parameters()), Decimal("12.001"), 26)
    assert Decimal(zero["total_cost"]) == 0


def test_next_trading_day_expiry_never_produces_success_or_consumption() -> None:
    auth = authorization()
    original = deepcopy(auth)
    result = assess(
        ExecutionParameters.model_validate(parameters()),
        auth,
        _case(),
        datetime.fromisoformat("2024-01-08T15:00:00+08:00"),
        current_authorization=False,
    )
    assert "AUTHORIZATION_EXPIRED" in result["reasons"]
    assert result["outcome"] == "REJECTED" and not result["execution_success"]
    assert result["fill_count"] == 0 and not result["authorization_consumed"]
    assert result["positive_fill"] == "BLOCKED" and auth == original


@pytest.mark.parametrize("offset,expired", [(-1, False), (0, True)])
def test_authorization_expiry_is_exclusive(offset: int, expired: bool) -> None:
    auth = authorization()
    now = datetime.fromisoformat(auth["expires_at"]) + timedelta(microseconds=offset)
    result = assess(
        ExecutionParameters.model_validate(parameters()),
        auth,
        _case(),
        now,
        current_authorization=not expired,
    )
    assert ("AUTHORIZATION_EXPIRED" in result["reasons"]) == expired
    assert result["fill_count"] == 0


@pytest.mark.parametrize(
    "field,value",
    [
        ("max_data_age_seconds", "0"),
        ("max_price_movement_fraction", "0"),
    ],
)
def test_stale_or_moving_price_requires_reevaluation(field: str, value: str) -> None:
    auth = authorization()
    auth["economic_target"]["price"] = "12.000"
    result = assess(
        ExecutionParameters.model_validate(parameters(**{field: value})),
        auth,
        _case(),
        datetime.fromisoformat("2024-01-11T00:00:00+08:00"),
        current_authorization=False,
    )
    assert "STALE_REQUIRES_REEVALUATION" in result["reasons"]
    assert result["fill_count"] == 0


def test_missing_price_and_extended_ttl_cannot_create_fill() -> None:
    auth = authorization()
    wrapper = _case()
    wrapper["snapshot"]["members"][3]["record"]["data"]["open"] = None
    result = assess(
        ExecutionParameters.model_validate(parameters()),
        auth,
        wrapper,
        ELIGIBLE,
        current_authorization=True,
    )
    assert "NO_LEGAL_NEXT_OPENING_PRICE" in result["reasons"] and result["fill_count"] == 0
    auth["expires_at"] = (ELIGIBLE + timedelta(days=1)).isoformat()
    with pytest.raises(ValueError, match="five-minute"):
        assess(
            ExecutionParameters.model_validate(parameters()),
            auth,
            _case(),
            ELIGIBLE,
            current_authorization=True,
        )


@pytest.mark.parametrize(
    "age_limit,tolerance,stale",
    [
        ("60", "0.001", False),
        ("59.999999", "0.001", True),
        ("60", "0.00001", True),
    ],
)
def test_freshness_and_movement_have_separate_exact_boundaries(
    age_limit: str,
    tolerance: str,
    stale: bool,
) -> None:
    wrapper = _case()
    wrapper["published_at"] = "2024-01-08T15:00:00+08:00"
    wrapper["snapshot"]["input"]["cutoff_at"] = "2024-01-08T15:00:00+08:00"
    wrapper["snapshot"]["input"]["requested_as_of"] = "2024-01-08T15:00:00+08:00"
    auth = authorization()
    auth["economic_target"]["price"] = "12.000"
    result = assess(
        ExecutionParameters.model_validate(
            parameters(max_data_age_seconds=age_limit, max_price_movement_fraction=tolerance)
        ),
        auth,
        wrapper,
        datetime.fromisoformat("2024-01-08T15:01:00+08:00"),
        current_authorization=False,
    )
    assert ("STALE_REQUIRES_REEVALUATION" in result["reasons"]) == stale
    assert result["fill_count"] == 0
