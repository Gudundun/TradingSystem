"""Synthetic company action facts, economic boundaries, and Fill reconciliation."""

from datetime import UTC, date, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from trading_system.de.application import ExactRef
from trading_system.de.corporate_action.infrastructure import ActionEvidence, CorporateActionStore
from trading_system.de.corporate_actions import (
    CorporateActionFact,
    CoverageReceipt,
    SyntheticSource,
)
from trading_system.portfolio.corporate_action.infrastructure import (
    DeliveryDisposition,
    evaluate,
    late_fill_disposition,
)

FIRST = date(2024, 1, 6)
TARGET = date(2024, 1, 8)
INSTRUMENT = ExactRef(object_id="SYNTHETIC:instrument", version="1")
CALENDAR = ExactRef(object_id="SYNTHETIC:calendar", version="1")
ACTION = ExactRef(object_id="SYNTHETIC:action", version="1")
SOURCE = SyntheticSource(
    provider="SYNTHETIC",
    source_version="fixture-1",
    locator="SYNTHETIC:notice",
    raw_key="sha256/ab/ab" + "0" * 62,
    available_at=datetime(2024, 1, 8, tzinfo=UTC),
)


def action(day: date = TARGET) -> CorporateActionFact:
    return CorporateActionFact(
        contract_version="de.corporate-action@1",
        ref=ACTION,
        previous=None,
        instrument_ref=INSTRUMENT,
        calendar_ref=CALENDAR,
        action="CASH_DIVIDEND",
        effective_session=day,
        source=SOURCE,
    )


def coverage(*refs: ExactRef) -> CoverageReceipt:
    return CoverageReceipt(
        contract_version="de.corporate-action-coverage@1",
        ref=ExactRef(object_id="SYNTHETIC:coverage", version="1"),
        previous=None,
        instrument_ref=INSTRUMENT,
        calendar_ref=CALENDAR,
        first_session=FIRST,
        last_session=TARGET,
        event_refs=refs,
        source=SOURCE,
    )


def fill(identity: str, day: date, share_delta: int, **overrides: Any) -> dict[str, Any]:
    return {
        "kind": "FILL",
        "id": identity,
        "fill": {"instrument_ref": INSTRUMENT.model_dump()},
        "effective_at": f"{day}T09:30:00+08:00",
        "posting": {"shares_delta": share_delta},
        # Capture the earlier economic fact even if it was recorded much later.
        "recorded_at": "2026-11-30T19:10:00+08:00",
        **overrides,
    }


def test_contracts_and_coverage_do_not_equate_a_list_to_verified_absence() -> None:
    with pytest.raises(ValidationError, match="literal_error"):
        SyntheticSource.model_validate({**SOURCE.model_dump(), "provider": "EXCHANGE"})
    with pytest.raises(ValidationError, match="Timezone-aware"):
        SyntheticSource.model_validate(
            {**SOURCE.model_dump(), "available_at": datetime(2024, 1, 8)}
        )
    with pytest.raises(ValidationError, match="Duplicate event identity"):
        coverage(ACTION, ACTION)
    assert ActionEvidence((), (FIRST, TARGET), False).status == "UNKNOWN"
    assert ActionEvidence((), (FIRST, TARGET), True).status == "VERIFIED_NONE"
    assert ActionEvidence((action(),), (FIRST, TARGET), False).status == "EVENT"

    assert CorporateActionStore._complete(coverage(), ())
    assert not CorporateActionStore._complete(coverage(), (action(),))
    assert CorporateActionStore._complete(coverage(ACTION), (action(),))
    revised = action().model_copy(update={"ref": ExactRef(object_id=ACTION.object_id, version="2")})
    assert not CorporateActionStore._complete(coverage(ACTION), (revised,))


def test_priors_use_ledger_economic_day_and_not_current_net_or_recording_day() -> None:
    # In recorded order the sell is already known. Economically it is after the opening boundary.
    ledger = [fill("sale", TARGET, -7), fill("purchase", FIRST, 7)]
    present = ActionEvidence((action(),), (FIRST, TARGET), True)
    absent = ActionEvidence((), (FIRST, TARGET), True)
    missing = ActionEvidence((), (FIRST, TARGET), False)
    assert evaluate(present, ledger, INSTRUMENT, FIRST, TARGET) == "EVENT"
    assert evaluate(absent, ledger, INSTRUMENT, FIRST, TARGET) == "ALLOW"
    assert evaluate(missing, ledger, INSTRUMENT, FIRST, TARGET) == "UNKNOWN"
    assert evaluate(present, [fill("new", TARGET, 7)], INSTRUMENT, FIRST, TARGET) == "ALLOW"

    # One known event in an earlier unexposed session does not cover a later exposed session.
    incomplete = ActionEvidence((action(FIRST),), (FIRST, TARGET), False)
    assert evaluate(incomplete, ledger, INSTRUMENT, FIRST, TARGET) == "UNKNOWN"


@pytest.mark.parametrize(
    ("ledger_state", "observed_exact", "receipt", "expected"),
    [
        ("BOOKED", True, "original", "ACK_ORIGINAL"),
        ("BOOKED", True, "other", "HOLD_UNKNOWN"),
        ("BOOKED", True, None, "HOLD_UNKNOWN"),
        ("NOT_BOOKED", True, None, "HOLD_UNBOOKED"),
        ("NOT_BOOKED", True, "original", "HOLD_UNKNOWN"),
        ("UNKNOWN", True, None, "HOLD_UNKNOWN"),
        ("BOOKED", False, "original", "HOLD_UNKNOWN"),
    ],
)
def test_late_fill_only_acks_an_exact_existing_economic_receipt(
    ledger_state: Any, observed_exact: bool, receipt: str | None, expected: DeliveryDisposition
) -> None:
    original = ExactRef(object_id="original", version="1")
    other = ExactRef(object_id="other", version="1")
    assert (
        late_fill_disposition(
            original,
            observed_fill_ref=original if observed_exact else other,
            ledger_state=ledger_state,
            receipt_fill_ref=None if receipt is None else ExactRef(object_id=receipt, version="1"),
        )
        == expected
    )
