"""Formal Owner authorization -> durable rejection, with no Fill implementation."""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, time, timedelta
from pathlib import Path
from threading import Event
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from tests.test_approval_integration import Harness as ApprovalHarness
from tests.test_execution_assessment import parameters
from tests.test_research_integration import ACTOR, BUDGET, ResearchHarness
from tests.test_valuation_integration import research as research
from tests.test_valuation_integration import valuation_env as valuation_env
from trading_system.de.application import TradingCalendar
from trading_system.execution.contracts import DEFINITION, OPERATION
from trading_system.execution.infrastructure import ExecutionStore
from trading_system.execution.opening import next_opening_day
from trading_system.governance.execution.infrastructure import ExecutionPolicyStore
from trading_system.governance.execution_policy import METHOD, ExecutionParameters
from trading_system.platform.cas import IntegrityError
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import WorkflowConflict
from trading_system.workflow.infrastructure import PostgresRuntime

pytestmark = pytest.mark.integration


class Harness:
    def __init__(self, h: ResearchHarness) -> None:
        self.h = h
        self.approval = ApprovalHarness(h)
        self.approval_command = self.approval.command()
        self.decision = self.approval.finish(self.approval.admit(self.approval_command))
        self.policies = ExecutionPolicyStore(h.engine, h.cas, "TEST", h.redactor)
        self.version = str(uuid4())
        self.policies.register(
            self.version, ExecutionParameters.model_validate(parameters()), method=METHOD, **ACTOR
        )
        self.policies.approve_test(self.version, **ACTOR)
        head = self.policies.head()
        assert head is not None
        self.policy_ref = self.policies.activate_test(
            self.version, expected_generation=head.generation, **ACTOR
        )
        self.cap = ExecutionStore(
            h.engine, "TEST", self.approval.cap, self.approval.pcr.market, self.policies, h.redactor
        )
        self.runtime = PostgresRuntime(
            h.engine,
            "TEST",
            definitions=frozenset({DEFINITION}),
            capabilities={OPERATION: self.cap},
        )

    def command(self) -> dict[str, Any]:
        return {
            "contract_version": DEFINITION,
            "applicability": "SYNTHETIC_TEST_ONLY",
            "execution_id": str(uuid4()),
            "decision_ref": self.decision["decision_ref"],
            "authorization_ref": self.decision["authorization"]["authorization_ref"],
            "expected": self.approval.expected(self.decision["authorization"]),
            "execution_policy_ref": self.policy_ref,
            "market_snapshot_ref": self.approval.plan["market_ref"],
        }

    def admit(self, command: dict[str, Any], key: str | None = None) -> str:
        return self.runtime.admit_operation(
            key or str(uuid4()), DEFINITION, OPERATION, command, BUDGET, self.h.clock.now()
        )

    def counts(self, identity: str) -> list[int]:
        with self.h.engine.connect() as c:
            return [
                int(
                    c.scalar(
                        text(
                            f"SELECT count(*) FROM execution.{table} WHERE "
                            + ("id=:id" if table == "assessments" else "assessment_id=:id")
                        ),
                        {"id": identity},
                    )
                    or 0
                )
                for table in ("assessments", "publications", "outbox")
            ]


def assert_refusal(result: dict[str, Any]) -> None:
    assert result["outcome"] == "REJECTED"
    assert not result["execution_success"] and result["fill_count"] == 0
    assert not result["authorization_consumed"] and result["positive_fill"] == "BLOCKED"


def test_formal_five_minute_authorization_at_next_day_is_zero_fill(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(research)
    command = h.command()
    auth = deepcopy(h.decision["authorization"])
    issued = datetime.fromisoformat(auth["issued_at"])
    local_day = issued.astimezone(ZoneInfo("Asia/Shanghai")).date()
    # Ordinary 24-hour dates. A synthetic calendar declares two successive
    # available sessions; it does not compress a day or change the issued grant.
    calendar = TradingCalendar.model_validate(
        {
            "kind": "CALENDAR",
            "venue": "SYNTHETIC",
            "timezone": "Asia/Shanghai",
            "start": local_day.isoformat(),
            "end": (local_day + timedelta(days=1)).isoformat(),
            "sessions": [
                {"day": (local_day + timedelta(days=i)).isoformat(), "status": "OPEN"}
                for i in range(2)
            ],
        }
    )
    next_day = next_opening_day(calendar, issued)
    observation = datetime.combine(next_day, time(9, 30), ZoneInfo("Asia/Shanghai"))
    assert observation > datetime.fromisoformat(auth["expires_at"])
    assert datetime.fromisoformat(auth["expires_at"]) - issued == timedelta(minutes=5)
    # Only the observation clock is advanced, after the actual Owner issued its
    # original envelope. No issued_at/TTL/Plan/history bytes are backfilled.
    monkeypatch.setattr(h.approval.cap, "_now", lambda c: observation)
    monkeypatch.setattr(h.cap, "_now", lambda c: observation)
    with research.engine.begin() as c, pytest.raises(ValueError, match="expired"):
        h.approval.cap.authorize(c, command["decision_ref"]["object_id"], command["expected"])
    run = h.admit(command)
    Runtime(h.runtime).tick(run, research.clock.now(), Event())
    result = h.cap.result(command["execution_id"])
    assert_refusal(result)
    assert "AUTHORIZATION_EXPIRED" in result["reasons"]
    assert not result["current_authorization_check"]
    assert h.approval.cap.result(command["decision_ref"]["object_id"])["authorization"] == auth
    assert h.counts(command["execution_id"]) == [1, 1, 1]
    assert h.approval.pcr.portfolio.result(command["expected"]["state_ref"])["positions"] == []
    with research.engine.connect() as c:
        tables = set(
            c.scalars(text("SELECT tablename FROM pg_tables WHERE schemaname='execution'"))
        )
        assert tables == {
            "inputs",
            "assessments",
            "publications",
            "outbox",
            "fill_inputs",
            "fill_results",
            "fills",
            "fill_outbox",
        }
        assert (
            c.scalar(
                text("SELECT count(*) FROM execution.fills WHERE authorization_id=:id"),
                {"id": auth["authorization_ref"]["object_id"]},
            )
            == 0
        )
    # Technical workflow completion means the refusal was saved, never a Fill.
    assert h.runtime.status(run)["state"] == "SUCCEEDED"


def test_current_valid_authorization_still_blocked_and_duplicate_intake_stable(
    research: ResearchHarness,
) -> None:
    h = Harness(research)
    command, key = h.command(), str(uuid4())
    with ThreadPoolExecutor(max_workers=2) as pool:
        runs = list(pool.map(lambda _: h.admit(command, key), range(2)))
    assert runs[0] == runs[1]
    Runtime(h.runtime).tick(runs[0], research.clock.now(), Event())
    result = h.cap.result(command["execution_id"])
    assert_refusal(result)
    assert result["current_authorization_check"]
    assert h.admit(command, key) == runs[0]
    assert h.counts(command["execution_id"]) == [1, 1, 1]
    with pytest.raises(WorkflowConflict):
        h.admit({**command, "execution_id": str(uuid4())}, key)
    with pytest.raises(WorkflowConflict):
        h.admit(command)
    wrong = deepcopy(command)
    wrong["execution_id"] = str(uuid4())
    wrong["expected"]["state_ref"]["object_id"] = str(uuid4())
    with pytest.raises(ValueError):
        h.admit(wrong)
    with research.engine.begin() as c, pytest.raises(DBAPIError):
        c.execute(
            text("UPDATE execution.assessments SET content=content WHERE id=:id"),
            {"id": command["execution_id"]},
        )


@pytest.mark.parametrize("table", ["assessments", "publications", "outbox"])
def test_rollback_recovery_after_revocation_never_creates_fill(
    research: ResearchHarness,
    table: str,
) -> None:
    h = Harness(research)
    command = h.command()
    run = h.admit(command)
    claim = h.runtime.claim(run, research.clock.now())
    assert claim is not None

    def fail(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        if "INSERT INTO execution." + table + " " in statement:
            raise RuntimeError("T14 synthetic rejection publication crash")

    event.listen(research.engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RuntimeError):
            h.runtime.publish(claim, research.clock.now())
    finally:
        event.remove(research.engine, "before_cursor_execute", fail)
    assert h.counts(command["execution_id"]) == [0, 0, 0]
    h.approval.cap.revoke(command["decision_ref"]["object_id"], str(uuid4()), "TEST revoke")
    h.runtime.publish(claim, research.clock.now())
    original = h.cap.result(command["execution_id"])
    assert_refusal(original)
    assert not original["current_authorization_check"]
    head = h.policies.head()
    assert head is not None
    h.policies.revoke_test(h.version, expected_generation=head.generation, **ACTOR)
    with research.engine.begin() as c:
        c.execute(
            text(
                "UPDATE workflow.attempts SET lease_until=clock_timestamp()-interval '1 second' "
                "WHERE id=:id"
            ),
            {"id": claim.attempt_id},
        )
    h.runtime.recover(research.clock.now())
    assert h.runtime.status(run)["state"] == "SUCCEEDED"
    assert h.cap.result(command["execution_id"]) == original
    assert h.counts(command["execution_id"]) == [1, 1, 1]


def test_unpublished_revoked_execution_policy_and_corrupt_owner_block(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(research)
    command = h.command()
    run = h.admit(command)
    claim = h.runtime.claim(run, research.clock.now())
    assert claim is not None

    def corrupt(*args: Any) -> dict[str, Any]:
        raise IntegrityError("TEST corrupt Owner")

    monkeypatch.setattr(h.approval.cap, "authorize", corrupt)
    with pytest.raises(IntegrityError):
        h.runtime.publish(claim, research.clock.now())
    assert h.counts(command["execution_id"]) == [0, 0, 0]
    monkeypatch.undo()
    head = h.policies.head()
    assert head is not None
    h.policies.revoke_test(h.version, expected_generation=head.generation, **ACTOR)
    with pytest.raises(ValueError):
        h.runtime.publish(claim, research.clock.now())
    assert h.counts(command["execution_id"]) == [0, 0, 0]


def test_cli_records_refusal_and_reads_it_in_a_new_process(
    research: ResearchHarness,
    tmp_path: Path,
) -> None:
    h = Harness(research)
    command = h.command()
    command_file = tmp_path / "synthetic-execution.json"
    command_file.write_text(json.dumps(command), encoding="utf-8")
    args = [
        sys.executable,
        "-c",
        "from trading_system.cli import main; raise SystemExit(main())",
        "execution-assess",
        "--command-file",
        str(command_file),
        "--key",
        str(uuid4()),
        "--max-attempts",
        "3",
        "--elapsed-seconds",
        "600",
        "--lease-seconds",
        "30",
        "--backoff-seconds",
        "0",
        "--limit",
        "1",
    ]
    recorded = subprocess.run(args, capture_output=True, text=True, check=False)
    assert recorded.returncode == 3, "Recorded refusal must return exit 3, never success 0"
    result = json.loads(recorded.stdout)
    assert not result["execution_success"] and result["fill_count"] == 0
    assert_refusal(result["assessments"][0])
    read = subprocess.run(
        [
            sys.executable,
            "-c",
            "from trading_system.cli import main; raise SystemExit(main())",
            "execution-status",
            "--run-id",
            result["workflow"]["run_id"],
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert read.returncode == 3, "Status must retain refusal semantics"
    assert json.loads(read.stdout)["assessments"] == result["assessments"]
