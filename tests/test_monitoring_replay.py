"""Pure replay boundary checks; Owner evidence remains the caller's responsibility."""

from copy import deepcopy
from datetime import timedelta
from typing import Any

import pytest

from tests.test_monitoring import OBSERVED, observation, pair, rule, state
from trading_system.de.application import ExactRef
from trading_system.monitoring.replay import ReplayCorrection, ReplayRequest, replay


def inputs() -> tuple[ReplayRequest, dict[str, Any], dict[str, Any]]:
    previous, current = pair()
    for fact, name in ((previous, "prior"), (current, "original")):
        fact["snapshot_ref"] = {"object_id": name, "version": "1"}
        bar_ref = {"object_id": f"bar-{name}", "version": "1"}
        fact["snapshot"]["input"].update(
            bar_ref=bar_ref,
            trade_date=fact["snapshot"]["members"][3]["record"]["data"]["trade_date"],
        )
        fact["snapshot"]["members"][3].update(
            ref=bar_ref,
            system_available_at=fact["snapshot"]["input"]["cutoff_at"],
        )
    request = ReplayRequest(
        mode="ORIGINAL_PIT",
        original=observation().model_copy(
            update={
                "previous": ExactRef.model_validate(previous["snapshot_ref"]),
                "current": ExactRef.model_validate(current["snapshot_ref"]),
            }
        ),
        original_observed_at=OBSERVED,
    )
    return request, previous, current


def test_original_uses_only_its_exact_pit_inputs() -> None:
    request, previous, current = inputs()
    receipt = replay(request, rule(), previous, current, state())
    assert receipt.conditions == ("FALSE", "TRUE")
    assert receipt.transition == "FALSE_TO_TRUE"
    assert receipt.applied == request.original
    assert receipt.evaluated_at == request.original_observed_at
    with pytest.raises(ValueError, match="exact reference"):
        replay(request, rule(), current, previous, state())
    with pytest.raises(ValueError, match="exact original reference"):
        replay(request, rule(), previous, current, None)


def test_corrected_uses_a_later_bar_version_without_changing_original_inputs() -> None:
    request, previous, current = inputs()
    corrected = deepcopy(current)
    corrected_ref = ExactRef(object_id="corrected", version="1")
    corrected["snapshot_ref"] = corrected_ref.model_dump()
    revised_bar = {"object_id": "bar-original", "version": "2"}
    original_rule = rule().model_copy(update={"expires_at": OBSERVED + timedelta(seconds=30)})
    request = request.model_copy(
        update={"original": request.original.model_copy(update={"rule_ref": original_rule.ref()})}
    )
    later = OBSERVED + timedelta(minutes=1)
    corrected["published_at"] = later.isoformat()
    corrected["snapshot"]["input"].update(
        bar_ref=revised_bar, purpose="ANALYSIS", requested_as_of=later.isoformat()
    )
    member = corrected["snapshot"]["members"][3]
    member.update(ref=revised_bar, system_available_at=later.isoformat())
    member["record"]["data"]["close"] = "12.5"
    updated = ReplayRequest(
        mode="CORRECTED",
        original=request.original,
        original_observed_at=request.original_observed_at,
        correction=ReplayCorrection(snapshot_ref=corrected_ref, cutoff_at=later),
    )

    result = replay(updated, original_rule, previous, current, state(), corrected=corrected)
    assert result.conditions == ("FALSE", "FALSE")
    assert result.transition is None
    assert result.applied.current == corrected_ref
    assert result.applied.previous == request.original.previous
    assert result.applied.state_ref == request.original.state_ref
    assert result.applied.rule_ref == request.original.rule_ref
    assert result.applied.cutoff_at == request.original.cutoff_at
    assert result.evaluated_at == OBSERVED
    assert result.market_evidence_cutoff == later
    assert result.request.original == request.original
    assert current["snapshot"]["members"][3]["record"]["data"]["close"] == "11.5"

    with pytest.raises(ValueError, match="cannot receive corrected evidence"):
        replay(request, original_rule, previous, current, state(), corrected=corrected)

    market_input = corrected["snapshot"]["input"]
    original_calendar = market_input["calendar_ref"]
    market_input["calendar_ref"] = {"object_id": "revised-calendar", "version": "2"}
    with pytest.raises(ValueError, match="later revision"):
        replay(updated, original_rule, previous, current, state(), corrected=corrected)
    market_input["calendar_ref"] = original_calendar

    member["system_available_at"] = OBSERVED.isoformat()
    with pytest.raises(ValueError, match="later revision"):
        replay(updated, original_rule, previous, current, state(), corrected=corrected)

    member["system_available_at"] = (later + timedelta(seconds=1)).isoformat()
    with pytest.raises(ValueError, match="later revision"):
        replay(updated, original_rule, previous, current, state(), corrected=corrected)

    member["system_available_at"] = later.isoformat()
    revised_bar["version"] = "1"
    with pytest.raises(ValueError, match="later revision"):
        replay(updated, original_rule, previous, current, state(), corrected=corrected)
