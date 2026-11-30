"""T24 synthetic PIT and corrected comparison through existing Owner ports.

The corrected comparison is analysis-only while the formal isolated Replay
WorkflowRun contract remains pending.
"""

import json
from datetime import datetime
from typing import Any

import pytest
from sqlalchemy import text

from tests.test_learning_workflow_integration import existing_research as existing_research
from tests.test_learning_workflow_integration import learning_env as learning_env
from tests.test_monitoring_integration import Harness
from tests.test_research_integration import BUDGET, ResearchHarness
from trading_system.de.application import ExactRef
from trading_system.monitoring.contracts import ObservationCommand
from trading_system.monitoring.replay import ReplayCorrection, ReplayRequest, replay

pytestmark = pytest.mark.integration

ECONOMIC_TABLES = (
    "pcr.plans",
    "pcr.actions",
    "approval.decisions",
    "approval.envelopes",
    "execution.assessments",
    "execution.fills",
    "portfolio.ledger",
    "portfolio.states",
    "portfolio.accounting_events",
    "portfolio.accounting_states",
)
PUBLISHED_CAUSE_TABLES = (
    "monitoring.observations",
    "monitoring.triggers",
    "workflow.monitoring_inputs",
    "workflow.monitoring_requests",
    "workflow.monitoring_outbox",
    "decision.results",
    "decision.publications",
    "decision.outbox",
)


def row_counts(research: ResearchHarness, tables: tuple[str, ...]) -> tuple[int, ...]:
    with research.engine.connect() as connection:
        return tuple(
            connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
            for table in tables
        )


def test_original_byd_cause_survives_late_close_correction(
    existing_research: ResearchHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    research = existing_research
    h = Harness(research, monkeypatch)
    market = h.mh
    original_input: dict[str, Any] = dict(h.market_commands[-1])
    original_cutoff = datetime.fromisoformat(original_input["cutoff_at"])
    original_ref = original_input["bar_ref"]
    previous_snapshot, original_snapshot = h.refs

    economic_before = row_counts(research, ECONOMIC_TABLES)
    run = h.runner.submit(h.command, BUDGET)
    original_result = h.runner.advance(run, BUDGET, 2)
    trigger_ref = h.trigger["trigger_ref"]
    assert original_result["business_outcome"] == "NO_ACTION"
    assert original_result["main"]["workflow_run_id"] == run
    assert original_result["main"]["monitoring_ref"] == trigger_ref
    assert original_result["main"]["trigger"] == h.trigger
    assert h.trigger["evidence"]["current"]["snapshot_ref"] == original_snapshot
    assert h.trigger["evidence"]["transition"] == "FALSE_TO_TRUE"
    assert row_counts(research, ECONOMIC_TABLES) == economic_before
    original_publications = row_counts(research, PUBLISHED_CAUSE_TABLES)

    with research.engine.begin() as c:
        original = market.cap.read_snapshot(c, original_snapshot)

    old_member = original["snapshot"]["members"][3]
    old_record = old_member["record"]
    assert old_member["ref"] == original_ref
    assert old_record["data"]["close"] == "11.5"
    assert datetime.fromisoformat(old_member["system_available_at"]) <= original_cutoff

    correction_time = market.now()
    correction_key = market.cap.cas.put_bytes(b"SYNTHETIC BYD v2 correction: close=12.5")
    correction = market.record(
        "DAILY_BAR",
        identity=old_record["identity"],
        valid_from=old_record["valid_from"],
        valid_to=old_record["valid_to"],
        data={**old_record["data"], "close": "12.5"},
        provenance={
            **old_record["provenance"],
            "source_version": "t24-synthetic-close-correction-v2",
            "raw_key": correction_key,
            "published_at": correction_time.isoformat(timespec="seconds"),
            "available_at": correction_time.isoformat(),
            "availability_basis_key": correction_key,
            "first_observed_at": correction_time.isoformat(),
        },
    )
    corrected_ref = market.ingest(correction, original_ref)
    assert corrected_ref == {**original_ref, "version": "2"}

    # A new request cannot use the correction with the old information cutoff.
    old_cutoff_with_correction = {**original_input, "bar_ref": corrected_ref}
    with (
        research.engine.begin() as c,
        pytest.raises(ValueError, match="Unknown or future availability at cutoff"),
    ):
        market.cap.validate(c, old_cutoff_with_correction)
    rejected = market.admit(old_cutoff_with_correction)
    assert rejected in market.store.recover(market.now(), run_id=rejected)
    assert market.cap.inspect(research.engine, rejected)["results"] == []

    corrected_cutoff = market.now()
    _, corrected_result = market.run(
        {
            **original_input,
            "bar_ref": corrected_ref,
            "purpose": "ANALYSIS",
            "cutoff_at": corrected_cutoff.isoformat(),
            "requested_as_of": corrected_cutoff.isoformat(),
        }
    )
    corrected_snapshot = corrected_result["snapshot_ref"]
    assert corrected_snapshot != original_snapshot

    with research.engine.begin() as c:
        assert market.cap.read_snapshot(c, original_snapshot) == original
        prior = market.cap.read_snapshot(c, previous_snapshot)
        corrected = market.cap.read_snapshot(c, corrected_snapshot)
        state = h.ledger.genesis.read(c, h.ledger.v0["state_ref"])

    new_member = corrected["snapshot"]["members"][3]
    assert new_member["ref"] == corrected_ref
    assert new_member["record"]["data"]["close"] == "12.5"
    assert datetime.fromisoformat(new_member["record"]["provenance"]["available_at"]) > (
        original_cutoff
    )
    assert (
        original_cutoff
        < datetime.fromisoformat(new_member["system_available_at"])
        <= corrected_cutoff
    )

    original_command = ObservationCommand.model_validate_json(json.dumps(h.observation))
    rule = h.registry.rules[0]
    historical = replay(
        ReplayRequest(
            mode="ORIGINAL_PIT", original=original_command, original_observed_at=h.observed_at
        ),
        rule,
        prior,
        original,
        state,
    )
    corrected_receipt = replay(
        ReplayRequest(
            mode="CORRECTED",
            original=original_command,
            original_observed_at=h.observed_at,
            correction=ReplayCorrection(
                snapshot_ref=ExactRef.model_validate(corrected_snapshot), cutoff_at=market.now()
            ),
        ),
        rule,
        prior,
        original,
        state,
        corrected=corrected,
    )
    assert historical.applied == original_command
    assert historical.evaluated_at == h.observed_at
    assert historical.conditions == ("FALSE", "TRUE")
    assert historical.transition == h.trigger["evidence"]["transition"]
    assert corrected_receipt.applied.current == ExactRef.model_validate(corrected_snapshot)
    assert corrected_receipt.request.original == original_command
    assert corrected_receipt.conditions == ("FALSE", "FALSE")
    assert corrected_receipt.reasons == ()
    assert (
        historical.sessions
        == corrected_receipt.sessions
        == tuple(h.trigger["evidence"]["sessions"])
    )
    assert corrected_receipt.transition is None

    assert h.runner.status(run) == original_result
    assert row_counts(research, PUBLISHED_CAUSE_TABLES) == original_publications
    assert row_counts(research, ECONOMIC_TABLES) == economic_before
