"""T14 synthetic target-opening value contract. All values here are fictional."""

from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from trading_system.de.market_contracts import DailyBar, MarketRecord
from trading_system.de.opening_contracts import OpeningObservation

MODULE_PATH = (
    Path(__file__).resolve().parents[1] / "src" / "trading_system" / "de" / "opening_contracts.py"
)


def provenance(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "provider": "SYNTHETIC",
        "source_version": "opening-fixture-v1",
        "source_locator": "SYNTHETIC:opening:row:1",
        "raw_key": "SYNTHETIC:raw-key",
        "published_at": "2024-01-08T09:30:01+08:00",
        "published_precision": "SECOND",
        "published_date_timezone": None,
        "published_date_timezone_basis_key": None,
        "available_at": "2024-01-08T09:30:02+08:00",
        "availability_basis_key": "SYNTHETIC:availability",
        "first_observed_at": "2024-01-08T09:30:03+08:00",
        "usage": {
            "basis_kind": "SYNTHETIC_FIXTURE",
            "actor": "TEST:fixture",
            "purpose": "SYNTHETIC engineering",
            "jurisdiction": "SYNTHETIC",
            "recipient": "LOCAL_ONLY",
            "retention": "retain test evidence",
            "deletion": "no cleanup authorized",
            "reviewed_by": "TEST:fixture",
            "reviewed_at": "2024-01-01T00:00:00+08:00",
            "allowed_uses": ["RECEIVE", "STORE", "METADATA", "LOCAL_DISPLAY"],
        },
        "processing_use": "LOCAL_MARKET_NORMALIZE",
        "usage_basis_key": "SYNTHETIC:processing",
    }
    data.update(changes)
    return data


def observation(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "contract_version": "de.opening-observation@1",
        "identity": "SYNTHETIC:opening:2024-01-08",
        "fixture": True,
        "instrument_ref": {"object_id": "SYNTHETIC:instrument", "version": "1"},
        "rule_ref": {"object_id": "SYNTHETIC:rule", "version": "1"},
        "calendar_ref": {"object_id": "SYNTHETIC:calendar", "version": "1"},
        "symbol": "002594.SZ",
        "trade_date": "2024-01-08",
        "market_at": "2024-01-08T09:30:00+08:00",
        "timezone": "Asia/Shanghai",
        "currency": "CNY",
        "price_unit": "CNY_PER_SHARE",
        "price_basis": "UNADJUSTED",
        "status": "TRADED",
        "price": "12.345",
        "status_reason": None,
        "provenance": provenance(),
    }
    data.update(changes)
    return data


def missing(kind: str, **changes: Any) -> dict[str, Any]:
    data = observation(status=kind, price=None, status_reason="SYNTHETIC " + kind.lower())
    data.update(changes)
    return data


def test_opening_moment_accepts_utc_and_plus_eight_equivalents() -> None:
    shanghai = OpeningObservation.model_validate(observation())
    utc = OpeningObservation.model_validate(observation(market_at="2024-01-08T01:30:00Z"))
    assert shanghai.market_at == utc.market_at
    assert utc.market_at == datetime.fromisoformat("2024-01-08T01:30:00Z")
    assert shanghai.trade_date == utc.trade_date


@pytest.mark.parametrize(
    "value",
    [
        "2024-01-08T09:29:59.999999+08:00",
        "2024-01-08T09:30:00.000001+08:00",
        "2024-01-08T09:30:01+08:00",
        "2024-01-08T15:00:00+08:00",
        "2024-01-08T09:30:00",
        "2024-01-07T17:30:00Z",
    ],
)
def test_non_synthetic_opening_clock_or_naive_time_is_rejected(value: str) -> None:
    with pytest.raises(ValidationError):
        OpeningObservation.model_validate(observation(market_at=value))


def test_market_time_must_match_trade_date_in_shanghai() -> None:
    with pytest.raises(ValidationError, match="trade date"):
        OpeningObservation.model_validate(observation(trade_date="2024-01-09"))
    crossing = "2024-01-07T17:30:00Z"  # 2024-01-08 01:30 Shanghai, not the opening.
    with pytest.raises(ValidationError):
        OpeningObservation.model_validate(observation(market_at=crossing))


def test_traded_requires_price_and_no_reason() -> None:
    with pytest.raises(ValidationError, match="Traded"):
        OpeningObservation.model_validate(observation(price=None))
    with pytest.raises(ValidationError, match="Traded"):
        OpeningObservation.model_validate(observation(status_reason="SYNTHETIC reason"))
    traded = OpeningObservation.model_validate(observation())
    assert traded.price == Decimal("12.345")
    assert traded.status_reason is None


def test_missing_and_suspended_quotes_are_null_with_explicit_reason() -> None:
    for kind in ("SUSPENDED", "NO_DATA"):
        accepted = OpeningObservation.model_validate(missing(kind))
        assert accepted.price is None and accepted.status_reason == "SYNTHETIC " + kind.lower()
        for reason in (None, "", "   "):
            with pytest.raises(ValidationError, match="reason"):
                OpeningObservation.model_validate(missing(kind, status_reason=reason))
        with pytest.raises(ValidationError, match="price"):
            OpeningObservation.model_validate(missing(kind, price="1.000"))


@pytest.mark.parametrize("value", ["0", "0.000", "-0.5", "-1"])
def test_zero_and_negative_price_is_not_missing(value: str) -> None:
    with pytest.raises(ValidationError):
        OpeningObservation.model_validate(observation(price=value))


@pytest.mark.parametrize(
    "value",
    [12.5, 0.0, True, False, "NaN", "Infinity", "-Infinity", Decimal("NaN"), Decimal("Infinity")],
)
def test_binary_float_bool_and_non_finite_price_are_rejected(value: Any) -> None:
    with pytest.raises(ValidationError):
        OpeningObservation.model_validate(observation(price=value))


@pytest.mark.parametrize(
    "changes",
    [
        {"published_precision": "UNKNOWN", "published_at": None},
        {"published_precision": "UNKNOWN", "published_at": None, "available_at": None},
        {
            "published_precision": "DATE",
            "published_at": "2024-01-08",
            "published_date_timezone": "Asia/Shanghai",
            "published_date_timezone_basis_key": "SYNTHETIC:date-zone",
        },
    ],
)
def test_unknown_or_inferred_publication_time_is_rejected(changes: dict[str, Any]) -> None:
    data = provenance(**changes)
    if changes["published_precision"] == "UNKNOWN":
        data.update(available_at=None, availability_basis_key=None)
    with pytest.raises(ValidationError):
        OpeningObservation.model_validate(observation(provenance=data))


def test_unknown_availability_is_never_inferred() -> None:
    data = provenance(available_at=None, availability_basis_key=None)
    with pytest.raises(ValidationError, match="availability"):
        OpeningObservation.model_validate(observation(provenance=data))


def test_available_before_published_or_after_observation_is_rejected() -> None:
    with pytest.raises(ValidationError, match="order"):
        OpeningObservation.model_validate(
            observation(
                provenance=provenance(
                    published_at="2024-01-08T09:30:03+08:00",
                    available_at="2024-01-08T09:30:02+08:00",
                    first_observed_at="2024-01-08T09:30:04+08:00",
                )
            )
        )
    with pytest.raises(ValidationError, match="order"):
        OpeningObservation.model_validate(
            observation(
                provenance=provenance(
                    available_at="2024-01-08T09:30:04+08:00",
                    first_observed_at="2024-01-08T09:30:03+08:00",
                )
            )
        )
    with pytest.raises(ValidationError, match="order"):
        OpeningObservation.model_validate(
            observation(provenance=provenance(published_at="2024-01-08T09:29:59+08:00"))
        )


def test_non_synthetic_source_usage_is_rejected() -> None:
    usage = provenance()["usage"]
    usage["basis_kind"] = "REVIEWED_SOURCE_USAGE"
    with pytest.raises(ValidationError, match="Synthetic"):
        OpeningObservation.model_validate(observation(provenance=provenance(usage=usage)))


@pytest.mark.parametrize(
    "identity",
    ["opening", "REAL:opening", "SYNTHETIC:", "SYNTHETIC:" + "a" * 191],
)
def test_identity_must_stay_synthetic_and_bounded(identity: str) -> None:
    with pytest.raises(ValidationError):
        OpeningObservation.model_validate(observation(identity=identity))
    accepted = OpeningObservation.model_validate(observation(identity="SYNTHETIC:" + "a" * 190))
    assert len(accepted.identity) == 200


def test_every_field_is_required_and_extra_fields_are_forbidden() -> None:
    for field in observation():
        payload = observation()
        del payload[field]
        with pytest.raises(ValidationError):
            OpeningObservation.model_validate(payload)
    with pytest.raises(ValidationError):
        OpeningObservation.model_validate(observation(note="unexpected"))
    with pytest.raises(ValidationError):
        OpeningObservation.model_validate(observation(contract_version="de.opening-observation@2"))
    with pytest.raises(ValidationError):
        OpeningObservation.model_validate(observation(fixture=False))


def test_frozen_value_rejects_mutation() -> None:
    value = OpeningObservation.model_validate(observation())
    with pytest.raises(ValidationError):
        value.price = Decimal("1.000")  # type: ignore[misc]


def test_existing_market_contracts_keep_their_own_rules() -> None:
    bar = DailyBar.model_validate(
        {
            "kind": "DAILY_BAR",
            "symbol": "002594.SZ",
            "trade_date": "2024-01-08",
            "market_at": "2024-01-08T15:00:00+08:00",
            "timezone": "Asia/Shanghai",
            "status": "TRADED",
            "status_reason": None,
            "price_basis": "UNADJUSTED",
            "derived_from": None,
            "method_version": None,
            "currency": "CNY",
            "price_unit": "CNY_PER_SHARE",
            "volume_unit": "SHARE",
            "amount_unit": "CNY",
            "open": "12.001",
            "high": "13.001",
            "low": "11.001",
            "close": "12.003",
            "volume": "26",
            "amount": "312.104",
        }
    )
    assert bar.market_at.hour == 15
    unknown = provenance(
        published_precision="UNKNOWN",
        published_at=None,
        available_at=None,
        availability_basis_key=None,
    )
    record = MarketRecord.model_validate(
        {
            "contract_version": "de.market-record@1",
            "identity": "SYNTHETIC:bar:2024-01-08",
            "fixture": True,
            "valid_from": "2024-01-08",
            "valid_to": None,
            "provenance": unknown,
            "data": bar.model_dump(mode="json"),
        }
    )
    assert record.data == bar
    with pytest.raises(ValidationError):
        OpeningObservation.model_validate(observation(provenance=unknown))


def test_contract_module_calls_no_clock_or_io() -> None:
    source = MODULE_PATH.read_text(encoding="utf-8")
    for forbidden in (
        "datetime.now",
        "datetime.utcnow",
        "time.time",
        "open(",
        "socket",
        "requests",
        "os.environ",
        "sqlalchemy",
    ):
        assert forbidden not in source
