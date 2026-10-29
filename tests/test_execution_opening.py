"""T14 local package B: pure next-session opening-candidate tests (SYNTHETIC only)."""

import re
from datetime import date, datetime, timedelta
from typing import Any, cast

import pytest

from trading_system.de.application import TradingCalendar
from trading_system.de.market_contracts import MarketRecord
from trading_system.de.verified_contracts import ExactRef
from trading_system.execution.opening import (
    OpeningUnavailable,
    next_opening_day,
    opening_candidate,
)

ELIGIBLE = datetime.fromisoformat("2024-01-06T10:00:00+08:00")
DEFAULT_STATUSES = ["OPEN", "CLOSED", "OPEN", "CLOSED"]


def _rule(**changes: Any) -> dict[str, Any]:
    from trading_system.de.application import TradingRuleProfile

    data = {
        "kind": "RULE",
        "venue": "SYNTHETIC",
        "price_tick": "0.001",
        "buy_lot_shares": 13,
        "settlement": "SYNTHETIC_ONLY",
        "daily_limit_fraction": None,
    }
    data.update(changes)
    return TradingRuleProfile.model_validate(data).model_dump(mode="json")


def _instrument(rule_ref: dict[str, str], **changes: Any) -> dict[str, Any]:
    from trading_system.de.application import Instrument

    data = {
        "kind": "INSTRUMENT",
        "symbol": "002594.SZ",
        "name": "SYNTHETIC BYD",
        "venue": "SYNTHETIC",
        "currency": "CNY",
        "timezone": "Asia/Shanghai",
        "rule_ref": rule_ref,
    }
    data.update(changes)
    return Instrument.model_validate(data).model_dump(mode="json")


def _calendar(statuses: list[str] | None = None) -> dict[str, Any]:
    start = date(2024, 1, 6)
    chosen = DEFAULT_STATUSES if statuses is None else statuses
    sessions = [
        {"day": (start + timedelta(days=index)).isoformat(), "status": status}
        for index, status in enumerate(chosen)
    ]
    data = {
        "kind": "CALENDAR",
        "venue": "SYNTHETIC",
        "timezone": "Asia/Shanghai",
        "start": start.isoformat(),
        "end": (start + timedelta(days=len(chosen) - 1)).isoformat(),
        "sessions": sessions,
    }
    return TradingCalendar.model_validate(data).model_dump(mode="json")


def _bar(trade_date: str = "2024-01-08", **changes: Any) -> dict[str, Any]:
    from trading_system.de.application import DailyBar

    data = {
        "kind": "DAILY_BAR",
        "symbol": "002594.SZ",
        "trade_date": trade_date,
        "market_at": f"{trade_date}T15:00:00+08:00",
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
    data.update(changes)
    return DailyBar.model_validate(data).model_dump(mode="json")


def _record(data: dict[str, Any], identity: str) -> dict[str, Any]:
    return MarketRecord.model_validate(
        {
            "contract_version": "de.market-record@1",
            "identity": identity,
            "fixture": True,
            "valid_from": "2024-01-01",
            "valid_to": None,
            "provenance": {
                "provider": "SYNTHETIC",
                "source_version": "fixture-v1",
                "source_locator": "SYNTHETIC:row:1",
                "raw_key": "SYNTHETIC:raw-key",
                "published_at": "2024-01-05T15:00:00+08:00",
                "published_precision": "SECOND",
                "published_date_timezone": None,
                "published_date_timezone_basis_key": None,
                "available_at": "2024-01-05T15:01:00+08:00",
                "availability_basis_key": "SYNTHETIC:availability",
                "first_observed_at": "2024-01-05T15:02:00+08:00",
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
            },
            "data": data,
        }
    ).model_dump(mode="json")


def _refs() -> dict[str, dict[str, str]]:
    return {
        "instrument": {"object_id": "SYNTHETIC:instrument", "version": "1"},
        "rule": {"object_id": "SYNTHETIC:rule", "version": "1"},
        "calendar": {"object_id": "SYNTHETIC:calendar", "version": "1"},
        "bar": {"object_id": "SYNTHETIC:bar-20240108", "version": "1"},
    }


def _case(
    *,
    rule_data: dict[str, Any] | None = None,
    instrument_data: dict[str, Any] | None = None,
    calendar_data: dict[str, Any] | None = None,
    bar_data: dict[str, Any] | None = None,
    trade_date: str = "2024-01-08",
    session: dict[str, str] | None = None,
    purpose: str = "TRADING_ACCOUNTING",
) -> dict[str, Any]:
    refs = _refs()
    members = [
        {
            "ref": dict(refs["instrument"]),
            "record_key": "SYNTHETIC:instrument-source",
            "system_available_at": "2024-01-05T15:02:00+08:00",
            "record": _record(
                _instrument(refs["rule"]) if instrument_data is None else instrument_data,
                "SYNTHETIC:instrument",
            ),
        },
        {
            "ref": dict(refs["rule"]),
            "record_key": "SYNTHETIC:rule-source",
            "system_available_at": "2024-01-05T15:02:00+08:00",
            "record": _record(_rule() if rule_data is None else rule_data, "SYNTHETIC:rule"),
        },
        {
            "ref": dict(refs["calendar"]),
            "record_key": "SYNTHETIC:calendar-source",
            "system_available_at": "2024-01-05T15:02:00+08:00",
            "record": _record(
                _calendar() if calendar_data is None else calendar_data, "SYNTHETIC:calendar"
            ),
        },
        {
            "ref": dict(refs["bar"]),
            "record_key": "SYNTHETIC:bar-source",
            "system_available_at": "2024-01-05T15:02:00+08:00",
            "record": _record(_bar(trade_date) if bar_data is None else bar_data, "SYNTHETIC:bar"),
        },
    ]
    body = {
        "contract_version": "de.market-snapshot@1",
        "owner": "de",
        "fixture": True,
        "input": {
            "action": "freeze",
            "instrument_ref": dict(refs["instrument"]),
            "rule_ref": dict(refs["rule"]),
            "calendar_ref": dict(refs["calendar"]),
            "bar_ref": dict(refs["bar"]),
            "trade_date": trade_date,
            "requested_as_of": "2024-01-09T16:00:00+08:00",
            "cutoff_at": "2024-01-09T16:00:00+08:00",
            "pit_mode": "SYSTEM_AVAILABLE",
            "purpose": purpose,
        },
        "session": ({"day": trade_date, "status": "OPEN"} if session is None else session),
        "members": members,
    }
    return {
        "snapshot_ref": {"object_id": "market-snapshot:synthetic", "version": "1"},
        "snapshot": body,
        "published_at": "2024-01-10T00:00:00+08:00",
    }


def _calendar_model() -> TradingCalendar:
    return TradingCalendar.model_validate(_calendar())


def test_canonical_case_is_a_valid_fixture() -> None:
    wrapper = _case()
    ExactRef.model_validate(wrapper["snapshot_ref"])
    members = wrapper["snapshot"]["members"]
    assert [member["record"]["data"]["kind"] for member in members] == [
        "INSTRUMENT",
        "RULE",
        "CALENDAR",
        "DAILY_BAR",
    ]
    for member in members:
        ExactRef.model_validate(member["ref"])
        record = MarketRecord.model_validate(member["record"])
        assert record.fixture is True


def test_opening_unavailable_is_a_value_error() -> None:
    assert issubclass(OpeningUnavailable, ValueError)


def test_next_opening_day_skips_explicitly_closed_days() -> None:
    assert next_opening_day(_calendar_model(), ELIGIBLE) == date(2024, 1, 8)


def test_next_opening_day_same_instant_across_zones() -> None:
    calendar = _calendar_model()
    shanghai = datetime.fromisoformat("2024-01-06T10:00:00+08:00")
    utc = datetime.fromisoformat("2024-01-06T02:00:00Z")
    assert next_opening_day(calendar, shanghai) == next_opening_day(calendar, utc)


def test_next_opening_day_never_uses_the_same_day() -> None:
    # 2024-01-06 is explicitly OPEN, but "next" starts strictly at 2024-01-07.
    early = datetime.fromisoformat("2024-01-06T00:00:01+08:00")
    assert next_opening_day(_calendar_model(), early) == date(2024, 1, 8)


def test_next_opening_day_honors_an_explicit_weekend_open() -> None:
    # 2024-01-07 is a Sunday and explicitly OPEN; 2024-01-08 is CLOSED.
    calendar = TradingCalendar.model_validate(_calendar(["OPEN", "OPEN", "CLOSED"]))
    assert calendar.session(date(2024, 1, 7)).status == "OPEN"
    assert next_opening_day(calendar, ELIGIBLE) == date(2024, 1, 7)


@pytest.mark.parametrize(
    "instant",
    [
        "2024-01-05T23:59:59+08:00",
        "2024-01-09T10:00:00+08:00",
        "2024-01-10T00:00:00+08:00",
    ],
)
def test_next_opening_day_requires_coverage_of_the_eligible_local_day(instant: str) -> None:
    with pytest.raises(OpeningUnavailable):
        next_opening_day(_calendar_model(), datetime.fromisoformat(instant))


def test_next_opening_day_requires_an_aware_time() -> None:
    with pytest.raises(OpeningUnavailable):
        next_opening_day(_calendar_model(), datetime.fromisoformat("2024-01-06T10:00:00"))


def test_opening_candidate_returns_exact_candidate_binding() -> None:
    wrapper = _case()
    result = opening_candidate(wrapper, ELIGIBLE)
    assert result == {
        "model_version": "execution.next-trading-day-open@1",
        "market_snapshot_ref": {"object_id": "market-snapshot:synthetic", "version": "1"},
        "price_observation_ref": {"object_id": "SYNTHETIC:bar-20240108", "version": "1"},
        "calendar_ref": {"object_id": "SYNTHETIC:calendar", "version": "1"},
        "rule_ref": {"object_id": "SYNTHETIC:rule", "version": "1"},
        "instrument": "002594.SZ",
        "trade_date": "2024-01-08",
        "price": "12.001",
        "currency": "CNY",
        "price_unit": "CNY_PER_SHARE",
        "price_basis": "UNADJUSTED",
        "market_at": "2024-01-08T07:00:00+00:00",
        "eligible_at": "2024-01-06T02:00:00+00:00",
        "slippage_model": "ZERO_V1",
        "applicability": "SYNTHETIC_TEST_ONLY",
    }
    assert "fill" not in result and "authorization" not in result


def test_opening_candidate_same_instant_across_zones() -> None:
    shanghai = datetime.fromisoformat("2024-01-06T10:00:00+08:00")
    utc = datetime.fromisoformat("2024-01-06T02:00:00Z")
    assert opening_candidate(_case(), shanghai) == opening_candidate(_case(), utc)


def test_opening_candidate_uses_open_not_high_low_or_close() -> None:
    wrapper = _case(
        bar_data=_bar(high="20.001", low="1.001", close="19.999"),
    )
    result = opening_candidate(wrapper, ELIGIBLE)
    assert result["price"] == "12.001"


def test_opening_candidate_requires_trading_accounting_purpose() -> None:
    with pytest.raises(OpeningUnavailable, match="purpose"):
        opening_candidate(_case(purpose="ANALYSIS"), ELIGIBLE)


def test_opening_candidate_rejects_a_closed_session_marker() -> None:
    wrapper = _case(session={"day": "2024-01-08", "status": "CLOSED"})
    with pytest.raises(OpeningUnavailable, match="session"):
        opening_candidate(wrapper, ELIGIBLE)


def test_opening_candidate_rejects_a_bar_on_a_later_open_day() -> None:
    # 2024-01-08 and 2024-01-09 are both OPEN, but the snapshot only carries the
    # later price. The candidate must fail rather than skip the required day.
    wrapper = _case(
        calendar_data=_calendar(["OPEN", "CLOSED", "OPEN", "OPEN"]),
        bar_data=_bar("2024-01-09"),
        trade_date="2024-01-09",
    )
    with pytest.raises(OpeningUnavailable, match="trade date"):
        opening_candidate(wrapper, ELIGIBLE)


@pytest.mark.parametrize(
    "bar_data",
    [
        _bar(
            status="SUSPENDED",
            status_reason="SYNTHETIC suspension",
            open=None,
            high=None,
            low=None,
            close=None,
            volume=None,
            amount=None,
        ),
        _bar(
            status="NO_DATA",
            open=None,
            high=None,
            low=None,
            close=None,
            volume=None,
            amount=None,
        ),
    ],
)
def test_opening_candidate_rejects_suspended_or_missing_prices_without_skipping(
    bar_data: dict[str, Any],
) -> None:
    wrapper = _case(
        calendar_data=_calendar(["OPEN", "CLOSED", "OPEN", "OPEN"]),
        bar_data=bar_data,
    )
    with pytest.raises(OpeningUnavailable, match="traded price"):
        opening_candidate(wrapper, ELIGIBLE)


def test_opening_candidate_rejects_a_derived_price() -> None:
    wrapper = _case(
        bar_data=_bar(
            price_basis="ADJUSTED_DERIVED",
            derived_from={"object_id": "SYNTHETIC:bar-origin", "version": "1"},
            method_version="adjustment@1",
        )
    )
    with pytest.raises(OpeningUnavailable, match="derived"):
        opening_candidate(wrapper, ELIGIBLE)


def test_opening_candidate_rejects_a_price_outside_the_rule_tick() -> None:
    wrapper = _case(rule_data=_rule(price_tick="0.003"))
    with pytest.raises(OpeningUnavailable, match="tick"):
        opening_candidate(wrapper, ELIGIBLE)


def test_opening_candidate_rejects_a_member_ref_conflict() -> None:
    wrapper = _case()
    wrapper["snapshot"]["members"][3]["ref"]["version"] = "2"
    with pytest.raises(OpeningUnavailable, match="exactly match"):
        opening_candidate(wrapper, ELIGIBLE)


def test_opening_candidate_rejects_reordered_members() -> None:
    wrapper = _case()
    members = wrapper["snapshot"]["members"]
    members[1], members[2] = members[2], members[1]
    with pytest.raises(OpeningUnavailable, match="exactly match"):
        opening_candidate(wrapper, ELIGIBLE)


@pytest.mark.parametrize("count", [3, 5])
def test_opening_candidate_requires_exactly_four_members(count: int) -> None:
    wrapper = _case()
    members = wrapper["snapshot"]["members"]
    if count == 3:
        members.pop()
    else:
        members.append(dict(members[-1]))
    with pytest.raises(OpeningUnavailable, match="members"):
        opening_candidate(wrapper, ELIGIBLE)


@pytest.mark.parametrize(
    "field,value",
    [
        ("fixture", False),
        ("contract_version", "de.market-record@2"),
        ("identity", "UNMARKED:bar"),
    ],
)
def test_opening_candidate_requires_a_fixture_market_record(field: str, value: object) -> None:
    wrapper = _case()
    wrapper["snapshot"]["members"][3]["record"][field] = value
    with pytest.raises(OpeningUnavailable):
        opening_candidate(wrapper, ELIGIBLE)


def test_opening_candidate_rejects_non_synthetic_record_usage() -> None:
    wrapper = _case()
    wrapper["snapshot"]["members"][3]["record"]["provenance"]["usage"]["basis_kind"] = (
        "REVIEWED_SOURCE_USAGE"
    )
    with pytest.raises(OpeningUnavailable, match="cannot promote fixture"):
        opening_candidate(wrapper, ELIGIBLE)


@pytest.mark.parametrize(
    "field,value",
    [
        ("owner", "portfolio"),
        ("contract_version", "de.market-snapshot@2"),
        ("fixture", False),
    ],
)
def test_opening_candidate_requires_the_exact_synthetic_snapshot(field: str, value: object) -> None:
    wrapper = _case()
    wrapper["snapshot"][field] = value
    with pytest.raises(OpeningUnavailable):
        opening_candidate(wrapper, ELIGIBLE)


def test_opening_candidate_requires_matching_input_trade_date() -> None:
    wrapper = _case()
    wrapper["snapshot"]["input"]["trade_date"] = "2024-01-09"
    with pytest.raises(OpeningUnavailable, match="trade_date"):
        opening_candidate(wrapper, ELIGIBLE)


def test_opening_candidate_requires_matching_session_day() -> None:
    wrapper = _case(session={"day": "2024-01-09", "status": "OPEN"})
    with pytest.raises(OpeningUnavailable, match="session day"):
        opening_candidate(wrapper, ELIGIBLE)


def test_opening_candidate_requires_consistent_instrument_references() -> None:
    instrument = _instrument(_refs()["rule"])
    instrument["rule_ref"] = {"object_id": "SYNTHETIC:rule", "version": "2"}
    with pytest.raises(OpeningUnavailable, match="rule_ref"):
        opening_candidate(_case(instrument_data=instrument), ELIGIBLE)


def test_opening_candidate_requires_consistent_venues() -> None:
    with pytest.raises(OpeningUnavailable, match="venue"):
        opening_candidate(_case(rule_data=_rule(venue="OTHER")), ELIGIBLE)


def test_opening_candidate_rejects_naive_or_non_datetime_eligibility() -> None:
    wrapper = _case()
    with pytest.raises(OpeningUnavailable, match="timezone-aware"):
        opening_candidate(wrapper, datetime.fromisoformat("2024-01-06T10:00:00"))
    with pytest.raises(OpeningUnavailable):
        opening_candidate(wrapper, cast("Any", "2024-01-06T10:00:00+08:00"))


@pytest.mark.parametrize(
    "mutate",
    [
        lambda wrapper: wrapper.pop("published_at"),
        lambda wrapper: wrapper.update({"extra": True}),
        lambda wrapper: wrapper.update({"snapshot_ref": {"object_id": "", "version": "1"}}),
        lambda wrapper: wrapper.update({"snapshot_ref": {"object_id": "x", "version": "0"}}),
        lambda wrapper: wrapper.update({"snapshot": []}),
        lambda wrapper: wrapper["snapshot"]["members"][0].update({"record": "not-a-record"}),
    ],
    ids=[
        "missing-published-at",
        "extra-read-field",
        "empty-ref-id",
        "zero-ref-version",
        "snapshot-not-mapping",
        "record-not-mapping",
    ],
)
def test_malformed_envelopes_are_opening_unavailable(
    mutate: Any,
) -> None:
    wrapper = _case()
    mutate(wrapper)
    with pytest.raises(OpeningUnavailable):
        opening_candidate(wrapper, ELIGIBLE)


def test_module_has_no_io_or_foreign_infrastructure_imports() -> None:
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[1] / "src/trading_system/execution/opening.py"
    ).read_text(encoding="utf-8")
    imported = set(re.findall(r"^(?:from|import)\s+([\w.]+)", source, re.MULTILINE))
    assert imported <= {
        "re",
        "datetime",
        "typing",
        "zoneinfo",
        "trading_system.de.application",
    }


def test_owner_record_provenance_uses_formal_validation() -> None:
    wrapper = _case()
    wrapper["snapshot"]["members"][3]["record"]["provenance"]["available_at"] = None
    # An availability basis without an availability instant violates the Owner contract.
    with pytest.raises(OpeningUnavailable, match="Availability needs evidence"):
        opening_candidate(wrapper, ELIGIBLE)


def test_tick_check_does_not_depend_on_decimal_context_precision() -> None:
    from decimal import localcontext

    wrapper = _case()
    with localcontext() as context:
        context.prec = 3
        assert opening_candidate(wrapper, ELIGIBLE)["price"] == "12.001"
