"""Pure negative boundary vectors, not Owner authentication or real market data."""

from copy import deepcopy
from datetime import datetime
from typing import Any

import pytest

from tests.test_execution_assessment import parameters
from tests.test_opening_observation import observation
from trading_system.execution.fill_application import evaluate_fill


def vector() -> dict[str, Any]:
    value = observation(price="12.005")
    return {
        "authorization": {
            "contract_version": "approval.target-opening-authorization@2",
            "authorization_ref": {"object_id": "SYNTHETIC:grant", "version": "2"},
            "plan_ref": {"object_id": "SYNTHETIC:plan", "version": "1"},
            "action_ref": {"object_id": "SYNTHETIC:action", "version": "1"},
            "state_ref": {"object_id": "SYNTHETIC:state", "version": 0},
            "mode": {"environment": "TEST", "portfolio_mode": "SHADOW", "approval_path": "AUTO"},
            "valid_from": "2024-01-08T01:30:00+00:00",
            "expires_at": "2024-01-08T01:35:00+00:00",
            "target_opening": {
                "calendar_ref": value["calendar_ref"],
                "trade_date": "2024-01-08",
                "market_at": "2024-01-08T01:30:00+00:00",
            },
            "market_basis": {
                "instrument_ref": value["instrument_ref"],
                "rule_ref": value["rule_ref"],
            },
            "action_scope": {"instrument": "002594.SZ", "shares": 26, "direction": "BUY"},
            "economic_target": {"price": "12.005", "currency": "CNY", "shares": 26},
        },
        "policy": {"parameters": parameters(max_data_age_seconds="300")},
        "opening": {
            "observation_ref": {"object_id": value["identity"], "version": "1"},
            "observation": value,
            "system_available_at": "2024-01-08T01:30:03+00:00",
        },
    }


@pytest.mark.parametrize(
    "instant,filled",
    [
        ("2024-01-08T01:30:02+00:00", False),
        ("2024-01-08T01:30:03+00:00", True),
        ("2024-01-08T01:34:59.999999+00:00", True),
        ("2024-01-08T01:35:00+00:00", False),
        ("2024-01-08T01:35:00.000001+00:00", False),
    ],
)
def test_exclusive_window_and_actual_availability(instant: str, filled: bool) -> None:
    result = evaluate_fill(vector(), datetime.fromisoformat(instant), True, None)
    assert result["execution_success"] == filled
    assert result["fill_count"] == int(filled)


@pytest.mark.parametrize(
    "case",
    [
        "old",
        "calendar",
        "rule",
        "instrument",
        "current",
        "consumed",
        "age",
        "price",
        "missing",
        "future_source",
    ],
)
def test_current_permission_and_exact_sources_cannot_be_bypassed(case: str) -> None:
    frozen = vector()
    original = deepcopy(frozen)
    current, consumed = case != "current", "SYNTHETIC:old-fill" if case == "consumed" else None
    if case == "old":
        frozen["authorization"]["contract_version"] = "approval.authorization@1"
    if case in {"calendar", "instrument", "rule"}:
        frozen["opening"]["observation"][case + "_ref"] = {"object_id": "wrong", "version": "1"}
    if case == "age":
        frozen["policy"]["parameters"]["max_data_age_seconds"] = "2"
    if case == "price":
        frozen["policy"]["parameters"]["max_price_movement_fraction"] = "0"
        frozen["authorization"]["economic_target"]["price"] = "12.004"
    if case == "missing":
        frozen["opening"]["observation"].update(
            status="NO_DATA", price=None, status_reason="missing"
        )
    if case == "future_source":
        frozen["opening"]["system_available_at"] = "2024-01-08T01:31:00+00:00"
    result = evaluate_fill(
        frozen, datetime.fromisoformat("2024-01-08T01:30:04+00:00"), current, consumed
    )
    assert not result["execution_success"] and result["fill_count"] == 0
    assert result["fill"] is None and not result["authorization_consumed"]
    if case in {"current", "consumed"}:
        assert frozen == original
