"""Local logic checks only; actual Owner publication is covered by integration."""

import json
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

from tests.test_market_reference import values
from trading_system.monitoring.application import evaluate
from trading_system.monitoring.contracts import MonitoringSpec, ObservationCommand, ProducerRegistry
from trading_system.portfolio.contracts import PortfolioStateRef
from trading_system.workflow.monitoring.infrastructure import MonitoringReevaluation

OBSERVED = datetime(2026, 11, 25, 8, tzinfo=UTC)


def rule_value(portfolio: str = "TEST:portfolio") -> dict[str, Any]:
    return {
        "contract_version": "monitoring.spec@1",
        "context": "MarketBehavior",
        "producer": "TEST:portfolio-operator",
        "rule_id": "close-crossing",
        "version": "1",
        "environment": "TEST",
        "portfolio_mode": "SHADOW",
        "portfolio_id": portfolio,
        "instrument": "002594.SZ",
        "currency": "CNY",
        "price_basis": "UNADJUSTED",
        "session_close": "15:00:00",
        "threshold": "12",
        "max_age_seconds": 1000000000,
        "effective_at": "2024-01-01T00:00:00Z",
        "expires_at": "2030-01-01T00:00:00Z",
    }


def rule(portfolio: str = "TEST:portfolio") -> MonitoringSpec:
    return MonitoringSpec.model_validate_json(json.dumps(rule_value(portfolio)))


def pair() -> tuple[dict[str, Any], dict[str, Any]]:
    result = []
    for day, close in (("2024-01-06", "12"), ("2024-01-07", "11.5")):
        data = values()
        data["CALENDAR"]["sessions"][1]["status"] = "OPEN"
        data["DAILY_BAR"].update(trade_date=day, market_at=day + "T15:00:00+08:00", close=close)
        result.append(
            {
                "published_at": "2026-11-25T07:00:00Z",
                "snapshot": {
                    "input": {
                        "pit_mode": "SYSTEM_AVAILABLE",
                        "cutoff_at": "2026-11-25T06:00:00Z",
                        "requested_as_of": "2026-11-25T06:00:00Z",
                        **{
                            k: {"object_id": k, "version": "1"}
                            for k in ("instrument_ref", "rule_ref", "calendar_ref")
                        },
                    },
                    "session": {"status": "OPEN"},
                    "members": [
                        {"record": {"data": data[k]}}
                        for k in ("INSTRUMENT", "RULE", "CALENDAR", "DAILY_BAR")
                    ],
                },
            }
        )
    return result[0], result[1]


def observation() -> ObservationCommand:
    return ObservationCommand(
        rule_ref=rule().ref(),
        previous=None,
        current=None,
        state_ref=PortfolioStateRef(object_id="TEST:portfolio", version=0),
        cutoff_at=OBSERVED,
    )


def state() -> dict[str, Any]:
    return {
        "state_ref": {"object_id": "TEST:portfolio", "version": 0},
        "portfolio_run_id": "TEST:portfolio",
        "environment": "TEST",
        "portfolio_mode": "SHADOW",
        "currency": "CNY",
        "as_of": "2026-11-25T07:00:00Z",
    }


def test_exact_crossing_equality_false_and_only_false_to_true() -> None:
    a, b = pair()
    result = evaluate(rule(), observation(), a, b, state(), OBSERVED)
    assert result["conditions"] == ["FALSE", "TRUE"]
    assert result["transition"] == "FALSE_TO_TRUE"
    a["snapshot"]["members"][3]["record"]["data"]["close"] = "11.5"
    assert evaluate(rule(), observation(), a, b, state(), OBSERVED)["transition"] is None


@pytest.mark.parametrize(
    "missing", ["previous", "current", "state", "suspended", "stale", "adjacent"]
)
def test_unknown_never_triggers(missing: str) -> None:
    a, b = pair()
    r = rule()
    if missing == "suspended":
        bar = b["snapshot"]["members"][3]["record"]["data"]
        bar.update(status="SUSPENDED", status_reason="SYNTHETIC suspension")
        for key in ("open", "high", "low", "close", "volume", "amount"):
            bar[key] = None
    if missing == "stale":
        r = r.model_copy(update={"max_age_seconds": 1})
    if missing == "adjacent":
        for fact in (a, b):
            fact["snapshot"]["members"][2]["record"]["data"]["sessions"][1]["status"] = "CLOSED"
    result = evaluate(
        r,
        observation(),
        None if missing == "previous" else a,
        None if missing == "current" else b,
        None if missing == "state" else state(),
        OBSERVED,
    )
    assert "UNKNOWN" in result["conditions"] and result["transition"] is None


@pytest.mark.parametrize(
    "bad",
    [
        "pit",
        "late",
        "asof",
        "calendar",
        "adjusted",
        "instrument",
        "state",
        "future_state",
        "future_cutoff",
        "order",
    ],
)
def test_incompatible_facts_are_refused(bad: str) -> None:
    a, b = pair()
    s, command = state(), observation()
    if bad == "pit":
        b["snapshot"]["input"]["pit_mode"] = "MARKET_AVAILABLE"
    if bad == "late":
        b["published_at"] = (OBSERVED + timedelta(seconds=1)).isoformat()
    if bad == "asof":
        b["snapshot"]["input"]["requested_as_of"] = (OBSERVED + timedelta(seconds=1)).isoformat()
    if bad == "calendar":
        b["snapshot"]["input"]["calendar_ref"]["version"] = "2"
    if bad == "adjusted":
        bar = b["snapshot"]["members"][3]["record"]["data"]
        bar.update(
            price_basis="ADJUSTED_DERIVED",
            derived_from={"object_id": "raw", "version": "1"},
            method_version="adjust@1",
        )
    if bad == "instrument":
        b["snapshot"]["members"][0]["record"]["data"]["symbol"] = "WRONG"
    if bad == "state":
        s["portfolio_run_id"] = "OTHER"
    if bad == "future_state":
        s["as_of"] = (OBSERVED + timedelta(seconds=1)).isoformat()
    if bad == "future_cutoff":
        command = command.model_copy(update={"cutoff_at": OBSERVED + timedelta(seconds=1)})
    if bad == "order":
        a, b = b, a
    with pytest.raises(ValueError):
        evaluate(rule(), command, a, b, s, OBSERVED)


def test_registry_exact_binding_threshold_normalization_and_no_arbitrary_input() -> None:
    r = rule()
    assert r.ref() == r.model_copy(update={"threshold": r.threshold * 10 / 10}).ref()
    precise = "123456789012345678901234567890.00012345000"
    assert r.model_copy(update={"threshold": Decimal(precise)}).content()[
        "threshold"
    ] == precise.rstrip("0")
    offset = r.model_copy(
        update={"effective_at": r.effective_at.astimezone(timezone(timedelta(hours=8)))}
    )
    assert offset.ref() == r.ref()
    config = {
        "contract_version": "portfolio.monitoring-producers@1",
        "environment": "TEST",
        "portfolio_mode": "SHADOW",
        "portfolio_id": "OTHER",
        "rules": [r.content()],
    }
    with pytest.raises(ValueError):
        ProducerRegistry.model_validate_json(json.dumps(config))
    with pytest.raises(ValueError):
        ObservationCommand.model_validate({**observation().model_dump(), "threshold": "99"})
    for key, value in (
        ("threshold", 12.0),
        ("environment", "PROD"),
        ("producer", "ANYONE"),
        ("expires_at", "2023-01-01T00:00:00Z"),
    ):
        with pytest.raises(ValueError):
            MonitoringSpec.model_validate_json(json.dumps({**rule_value(), key: value}))


def test_main_contract_has_no_execution_or_authorization_fields() -> None:
    assert set(MonitoringReevaluation.model_fields) == {
        "contract_version",
        "trigger_ref",
        "decision",
    }
