"""T24 synthetic PIT and corrected Replay through existing Owner ports."""

import json
import secrets
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg import sql
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import DBAPIError, NoResultFound

from tests.test_learning_workflow_integration import existing_research as existing_research
from tests.test_learning_workflow_integration import learning_env as learning_env
from tests.test_monitoring_integration import Harness
from tests.test_research_integration import BUDGET, ResearchHarness
from trading_system.de.application import ExactRef
from trading_system.monitoring.contracts import ObservationCommand, digest
from trading_system.monitoring.replay import ReplayCorrection, ReplayRequest, replay
from trading_system.monitoring_cli import _monitoring_main_history
from trading_system.workflow.infrastructure import PostgresRuntime
from trading_system.workflow.replay.infrastructure import ReplayCapability, ReplayRunner
from trading_system.workflow.replay.schema.infrastructure import REPLAY_SCHEMA

pytestmark = pytest.mark.integration

ECONOMIC_TABLES = (
    "pcr.plans",
    "pcr.actions",
    "pcr.heads",
    "pcr.publications",
    "pcr.outbox",
    "approval.decisions",
    "approval.envelopes",
    "approval.publications",
    "approval.outbox",
    "execution.assessments",
    "execution.fills",
    "execution.publications",
    "execution.outbox",
    "execution.fill_results",
    "execution.fill_outbox",
    "portfolio.ledger",
    "portfolio.states",
    "portfolio.accounting_events",
    "portfolio.accounting_states",
    "portfolio.accounting_heads",
    "portfolio.accounting_publications",
    "portfolio.accounting_outbox",
    "portfolio.accounting_receipts",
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


def frozen_rows(research: ResearchHarness, tables: tuple[str, ...]) -> tuple[tuple[str, ...], ...]:
    with research.engine.connect() as connection:
        return tuple(
            tuple(connection.scalars(text(f"SELECT to_jsonb(t)::text FROM {table} t ORDER BY 1")))
            for table in tables
        )


def test_original_byd_cause_survives_late_close_correction(
    existing_research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
    learning_env: dict[str, str],
    tmp_path: Path,
) -> None:
    research = existing_research
    h = Harness(research, monkeypatch)
    market = h.mh
    original_input: dict[str, Any] = dict(h.market_commands[-1])
    original_cutoff = datetime.fromisoformat(original_input["cutoff_at"])
    original_ref = original_input["bar_ref"]
    previous_snapshot, original_snapshot = h.refs

    economic_before = frozen_rows(research, ECONOMIC_TABLES)
    run = h.runner.submit(h.command, BUDGET)
    original_result = h.runner.advance(run, BUDGET, 2)
    trigger_ref = h.trigger["trigger_ref"]
    assert original_result["business_outcome"] == "NO_ACTION"
    assert original_result["main"]["workflow_run_id"] == run
    assert original_result["main"]["monitoring_ref"] == trigger_ref
    assert original_result["main"]["trigger"] == h.trigger
    assert h.trigger["evidence"]["current"]["snapshot_ref"] == original_snapshot
    assert h.trigger["evidence"]["transition"] == "FALSE_TO_TRUE"
    assert frozen_rows(research, ECONOMIC_TABLES) == economic_before
    original_publications = frozen_rows(research, PUBLISHED_CAUSE_TABLES)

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

    market_cutoff = market.now()
    _, corrected_result = market.run(
        {
            **original_input,
            "bar_ref": corrected_ref,
            "purpose": "ANALYSIS",
            "cutoff_at": market_cutoff.isoformat(),
            "requested_as_of": market_cutoff.isoformat(),
        }
    )
    corrected_snapshot = corrected_result["snapshot_ref"]
    assert corrected_snapshot != original_snapshot

    with research.engine.begin() as c:
        assert market.cap.read_snapshot(c, original_snapshot) == original
        prior = market.cap.read_snapshot(c, previous_snapshot)
        corrected = market.cap.read_snapshot(c, corrected_snapshot)
        state = h.ledger.genesis.read(c, h.ledger.v0["state_ref"])

    corrected_cutoff = market.now()
    assert market_cutoff < datetime.fromisoformat(corrected["published_at"]) <= corrected_cutoff
    new_member = corrected["snapshot"]["members"][3]
    assert new_member["ref"] == corrected_ref
    assert new_member["record"]["data"]["close"] == "12.5"
    assert datetime.fromisoformat(new_member["record"]["provenance"]["available_at"]) > (
        original_cutoff
    )
    assert (
        original_cutoff < datetime.fromisoformat(new_member["system_available_at"]) <= market_cutoff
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
                snapshot_ref=ExactRef.model_validate(corrected_snapshot), cutoff_at=corrected_cutoff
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

    _exercise_formal_replays(
        h,
        research,
        learning_env,
        original_result,
        run,
        corrected_snapshot,
        market_cutoff,
        corrected_cutoff,
        monkeypatch,
        tmp_path,
    )
    assert h.runner.status(run) == original_result
    assert frozen_rows(research, PUBLISHED_CAUSE_TABLES) == original_publications
    assert frozen_rows(research, ECONOMIC_TABLES) == economic_before


def _exercise_formal_replays(
    h: Harness,
    research: ResearchHarness,
    environment: dict[str, str],
    original: dict[str, Any],
    original_run: str,
    corrected_snapshot: dict[str, Any],
    market_cutoff: datetime,
    cutoff: datetime,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # The existing CI fixture owns an isolated TEST-only database, never a local/shared source.
    url = research.engine.url
    assert url.database == "ai_investment_test" and url.host == "127.0.0.1"
    assert url.port is not None
    password = secrets.token_urlsafe(36)
    registry = tmp_path / "producer.json"
    registry.write_text(h.registry.model_dump_json(), encoding="utf-8")
    monkeypatch.setenv("TS_DB_REPLAY_PASSWORD", password)

    def replay_cli(command: str, *arguments: str) -> dict[str, Any]:
        cli = subprocess.run(
            [
                sys.executable,
                "-c",
                "from trading_system.cli import main; raise SystemExit(main())",
                command,
                "--producer-registry",
                str(registry),
                *arguments,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        output = json.loads(cli.stdout)
        assert isinstance(output, dict)
        assert cli.returncode == 0, output.get("failure_category", "Replay did not complete")
        return output

    with psycopg.connect(
        host=url.host,
        port=url.port,
        dbname=url.database,
        user="ts_bootstrap_admin",
        password=Path(environment["TS_T05_ADMIN_PASSWORD_FILE"]).read_text().strip(),
    ) as administrator:
        verifier = administrator.pgconn.encrypt_password(
            password.encode(), b"ts_test_replay", b"scram-sha-256"
        ).decode()
        administrator.execute(
            sql.SQL("CREATE ROLE ts_test_replay LOGIN NOINHERIT PASSWORD {}").format(
                sql.Literal(verifier)
            )
        )
        administrator.execute("GRANT CONNECT ON DATABASE ai_investment_test TO ts_test_replay")

    with research.engine.begin() as owner:
        for statement in REPLAY_SCHEMA:
            owner.execute(text(statement))
    writer = create_engine(
        URL.create(
            "postgresql+psycopg",
            username="ts_test_replay",
            password=password,
            host=url.host,
            port=url.port,
            database=url.database,
        ),
        hide_parameters=True,
    )
    try:
        runner = ReplayRunner(
            writer,
            ReplayCapability(
                h.runner.main,
                h.monitoring,
                research.redactor,
                history=_monitoring_main_history(research.cas, h.monitoring, research.redactor),
            ),
        )
        origin = {
            "run_id": original_run,
            "main_completion_id": original["main"]["completion_id"],
            "trigger_ref": h.trigger["trigger_ref"],
            "observation_id": h.trigger["observation_id"],
            "decision_ref": original["decision"]["decision_ref"],
        }
        command = {
            "contract_version": "replay.monitoring@1",
            "mode": "ORIGINAL_PIT",
            "origin": origin,
        }
        with pytest.raises(ValueError, match="requires one exact run"):
            runner.runtime.recover(cutoff)
        with pytest.raises(NoResultFound):
            runner.advance(original_run)
        with pytest.raises(DBAPIError), writer.begin() as c:
            c.execute(text("UPDATE decision.results SET id=id WHERE FALSE"))
        with pytest.raises(DBAPIError) as rejected, writer.begin() as c:
            c.execute(
                text("""INSERT INTO workflow.runs
                    (id,intake_key,definition,specification,state,created_at,deadline)
                    VALUES ('isolated-test','ordinary-intake-not-yet-submitted',
                    'replay.monitoring@1','{}','PENDING',clock_timestamp(),clock_timestamp())""")
            )
        assert getattr(rejected.value.orig, "sqlstate", None) == "42501"
        ordinary = PostgresRuntime(research.engine, "TEST")
        ordinary_key = "ordinary-intake-not-yet-submitted"
        ordinary_id = ordinary.admit(ordinary_key, 2, BUDGET, cutoff)
        assert ordinary.admit(ordinary_key, 2, BUDGET, cutoff) == ordinary_id

        with pytest.raises(ValueError, match="exact published causal chain"):
            runner.submit(
                {**command, "origin": {**origin, "observation_id": "wrong-observation"}}, BUDGET
            )
        correction = {
            "snapshot_ref": corrected_snapshot,
            "cutoff_at": cutoff.isoformat(),
        }
        corrected_command = {**command, "mode": "CORRECTED", "correction": correction}
        with pytest.raises(ValueError, match="Invalid PIT or publication time"):
            runner.submit(
                {
                    **corrected_command,
                    "correction": {**correction, "cutoff_at": market_cutoff.isoformat()},
                },
                BUDGET,
            )

        first = runner.submit(command, BUDGET)
        assert runner.submit(command, BUDGET) == first
        before_recovery = ordinary.status(ordinary_id)
        original_claim = runner.runtime.claim(first, cutoff)
        assert original_claim is not None
        assert runner.runtime.publish(original_claim, cutoff) == original_claim.completion_id
        assert runner.status(first)["workflow"]["state"] != "SUCCEEDED"
        writer.dispose()
        runner = ReplayRunner(writer, runner.capability)
        resumed = replay_cli("replay-resume", "--run-id", first)
        original_result = runner.status(first)
        assert resumed == json.loads(json.dumps(original_result, default=str))
        assert original_result["workflow"]["state"] == "SUCCEEDED"
        assert original_result["workflow"]["requests"][0]["attempts"] == 1
        assert original_result["publication"]["receipt"]["conditions"] == ["FALSE", "TRUE"]
        assert ordinary.status(ordinary_id) == before_recovery
        with pytest.raises(DBAPIError), writer.begin() as c:
            c.execute(text("UPDATE replay.publications SET content_hash=content_hash WHERE FALSE"))
        with pytest.raises(DBAPIError), writer.begin() as c:
            c.execute(text("DELETE FROM replay.publications WHERE FALSE"))

        selection = tmp_path / "corrected.json"
        selection.write_text(json.dumps(corrected_command), encoding="utf-8")
        submitted = replay_cli(
            "replay-submit",
            "--command-file",
            str(selection),
            "--max-attempts",
            str(BUDGET.max_attempts),
            "--elapsed-seconds",
            str(BUDGET.elapsed_seconds),
            "--lease-seconds",
            str(BUDGET.lease_seconds),
            "--backoff-seconds",
            str(BUDGET.backoff_seconds),
        )
        corrected_run = submitted["workflow"]["run_id"]
        assert corrected_run != first
        corrected = runner.status(corrected_run)
        assert submitted == json.loads(json.dumps(corrected, default=str))
        assert replay_cli("replay-status", "--run-id", corrected_run) == submitted
        assert corrected["workflow"]["state"] == "SUCCEEDED"
        assert corrected["publication"]["receipt"]["conditions"] == ["FALSE", "FALSE"]
        with research.engine.connect() as owner:
            original_observation = owner.execute(
                text("SELECT content FROM monitoring.observations WHERE id=:id"),
                {"id": origin["observation_id"]},
            ).scalar_one()
        original_evidence_hash = digest(
            {
                "main": original["main"],
                "observation": original_observation,
                "decision": original["decision"],
            }
        )
        assert (
            corrected["publication"]["original_evidence_sha256"]
            == original_result["publication"]["original_evidence_sha256"]
            == original_evidence_hash
        )
        assert runner.status(first) == original_result

        # Both modes publish one origin, so each must read back exactly and keep its own
        # fixed publication reference across duplicate intake and a second recovery.
        original_request = original_result["workflow"]["requests"][0]
        corrected_request = corrected["workflow"]["requests"][0]
        original_completion = original_request["completion_id"]
        corrected_completion = corrected_request["completion_id"]
        assert original_request["result_ref"] == original_completion
        assert corrected_request["result_ref"] == corrected_completion
        assert original_completion != corrected_completion
        with writer.begin() as c:
            original_row = runner.capability.read_publication(c, original_completion)
            corrected_row = runner.capability.read_publication(c, corrected_completion)
            assert original_row is not None and corrected_row is not None
            original_content = dict(original_row["content"])
            corrected_content = dict(corrected_row["content"])
            original_hash = str(original_row["content_hash"])
            corrected_hash = str(corrected_row["content_hash"])
        assert original_content == original_result["publication"]
        assert corrected_content == corrected["publication"]
        assert original_content["selection"]["mode"] == "ORIGINAL_PIT"
        assert corrected_content["selection"]["mode"] == "CORRECTED"
        assert original_content["selection"]["origin"] == corrected_content["selection"]["origin"]
        assert corrected_content["selection"]["correction"]["snapshot_ref"] == (
            ExactRef.model_validate(corrected_snapshot).model_dump(mode="json")
        )

        assert runner.submit(command, BUDGET) == first
        assert runner.submit(corrected_command, BUDGET) == corrected_run
        assert runner.runtime.recover(cutoff, run_id=first) == []
        assert runner.runtime.recover(cutoff, run_id=corrected_run) == []
        assert runner.advance(first) == original_result
        assert runner.advance(corrected_run) == corrected
        with writer.begin() as c:
            original_again = runner.capability.read_publication(c, original_completion)
            corrected_again = runner.capability.read_publication(c, corrected_completion)
            assert original_again is not None and corrected_again is not None
            assert dict(original_again["content"]) == original_content
            assert dict(corrected_again["content"]) == corrected_content
            assert str(original_again["content_hash"]) == original_hash
            assert str(corrected_again["content_hash"]) == corrected_hash
        assert runner.status(first)["workflow"]["requests"][0]["result_ref"] == original_completion
        assert runner.status(corrected_run)["workflow"]["requests"][0]["result_ref"] == (
            corrected_completion
        )
    finally:
        writer.dispose()
