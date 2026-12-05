"""Pure replay over exact, already-resolved Monitoring evidence."""

from datetime import datetime
from typing import Any, Literal, Self

from pydantic import field_validator, model_validator

from trading_system.de.application import ExactRef
from trading_system.monitoring.contracts import MonitoringSpec, ObservationCommand, Record, aware


class ReplayCorrection(Record):
    snapshot_ref: ExactRef
    cutoff_at: datetime

    _time = field_validator("cutoff_at")(aware)


class ReplayRequest(Record):
    mode: Literal["ORIGINAL_PIT", "CORRECTED"]
    original: ObservationCommand
    original_observed_at: datetime
    correction: ReplayCorrection | None = None

    _time = field_validator("original_observed_at")(aware)

    @model_validator(mode="after")
    def boundaries(self) -> Self:
        if self.original.cutoff_at > self.original_observed_at:
            raise ValueError("Original cutoff follows the original observation")
        if self.mode == "ORIGINAL_PIT":
            if self.correction is not None:
                raise ValueError("Original replay cannot select a correction")
        elif (
            self.correction is None
            or self.original.current is None
            or self.correction.snapshot_ref == self.original.current
            or self.correction.cutoff_at <= self.original_observed_at
        ):
            raise ValueError("Corrected replay requires a distinct snapshot and later cutoff")
        return self


class ReplayReceipt(Record):
    request: ReplayRequest
    applied: ObservationCommand
    evaluated_at: datetime
    market_evidence_cutoff: datetime
    conditions: tuple[Literal["FALSE", "TRUE", "UNKNOWN"], ...]
    reasons: tuple[str, ...]
    sessions: tuple[str | None, ...]
    transition: Literal["FALSE_TO_TRUE"] | None


def _check_snapshot(ref: ExactRef | None, fact: dict[str, Any] | None) -> None:
    actual = None if fact is None else ExactRef.model_validate(fact["snapshot_ref"])
    if actual != ref:
        raise ValueError("Replay snapshot does not match its exact reference")


def _check_correction(
    original: dict[str, Any],
    corrected: dict[str, Any],
    original_cutoff: datetime,
    corrected_cutoff: datetime,
) -> None:
    before = original["snapshot"]["input"]
    after = corrected["snapshot"]["input"]
    old_bar = ExactRef.model_validate(before["bar_ref"])
    new_bar = ExactRef.model_validate(after["bar_ref"])
    # Market Owner's frozen member order is instrument, rule, calendar, daily bar.
    member = corrected["snapshot"]["members"][3]
    if (
        after["purpose"] != "ANALYSIS"
        or new_bar.object_id != old_bar.object_id
        or int(new_bar.version) <= int(old_bar.version)
        or ExactRef.model_validate(member["ref"]) != new_bar
        or any(
            after[key] != before[key]
            for key in ("trade_date", "instrument_ref", "rule_ref", "calendar_ref")
        )
        or not original_cutoff
        < aware(datetime.fromisoformat(member["system_available_at"]))
        <= corrected_cutoff
    ):
        raise ValueError("Corrected replay requires a later revision of the original observation")


def replay(
    request: ReplayRequest,
    rule: MonitoringSpec,
    previous: dict[str, Any] | None,
    original_current: dict[str, Any] | None,
    state: dict[str, Any] | None,
    *,
    corrected: dict[str, Any] | None = None,
) -> ReplayReceipt:
    """Compute a comparison. The caller supplies readbacks verified by their Owners."""
    from trading_system.monitoring.application import evaluate

    if rule.ref() != request.original.rule_ref:
        raise ValueError("Replay rule does not match its exact original reference")
    if (state is None) != (request.original.state_ref is None):
        raise ValueError("Replay state does not match its exact original reference")
    _check_snapshot(request.original.previous, previous)
    _check_snapshot(request.original.current, original_current)
    original_result = evaluate(
        rule, request.original, previous, original_current, state, request.original_observed_at
    )
    command = request.original
    evidence_cutoff = request.original.cutoff_at
    result = original_result
    if request.correction is not None:
        _check_snapshot(request.correction.snapshot_ref, corrected)
        assert original_current is not None and corrected is not None
        evidence_cutoff = request.correction.cutoff_at
        _check_correction(original_current, corrected, request.original.cutoff_at, evidence_cutoff)
        command = command.model_copy(update={"current": request.correction.snapshot_ref})
        result = evaluate(
            rule,
            command,
            previous,
            corrected,
            state,
            request.original_observed_at,
            market_evidence_cutoff=evidence_cutoff,
        )
    elif corrected is not None:
        raise ValueError("Original replay cannot receive corrected evidence")
    return ReplayReceipt(
        request=request,
        applied=command,
        evaluated_at=request.original_observed_at,
        market_evidence_cutoff=evidence_cutoff,
        conditions=tuple(result["conditions"]),
        reasons=tuple(result["reasons"]),
        sessions=tuple(result["sessions"]),
        transition=result["transition"],
    )
