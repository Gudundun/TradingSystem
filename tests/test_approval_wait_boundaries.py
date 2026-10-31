"""Real-PG wait/action closure boundary; no mocks stand in for waiting."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Barrier
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import event, text

from tests.test_research_integration import BUDGET, ResearchHarness
from tests.test_t17a_wait_integration import _dispose, _v1_case, _worker
from tests.test_t17a_wait_integration import research as research
from tests.test_t17a_wait_integration import wait_env as wait_env
from trading_system.approval.authorization.infrastructure import ApprovalStore
from trading_system.approval.contracts import DEFINITION, OPERATION
from trading_system.workflow.infrastructure import PostgresRuntime

pytestmark = pytest.mark.integration


def test_simultaneous_process_approve_cancel_has_one_closure_and_at_most_one_authorization(
    research: ResearchHarness, wait_env: dict[str, str]
) -> None:
    case = _v1_case(research)
    case.waits.submit(case.command)
    gate = Barrier(2)
    cancel = {
        "wait_id": case.command["wait_id"],
        "cancellation_id": str(uuid4()),
        "reason": "Simultaneous process race",
    }

    def race(operation: str, payload: dict[str, Any]) -> Any:
        gate.wait(timeout=20)
        return _worker(wait_env, operation, payload, case.now, label="simultaneous-" + operation)

    with ThreadPoolExecutor(2) as pool:
        approved = pool.submit(race, "DISPOSE", _dispose(case, "APPROVE"))
        cancelled = pool.submit(race, "CANCEL", cancel)
        approve_result, _ = approved.result(timeout=180)
        cancel_result, _ = cancelled.result(timeout=180)
    assert sorted([approve_result.returncode, cancel_result.returncode]) == [0, 1]
    status = case.waits.status(case.command["wait_id"])
    if status["state"] == "SUBMITTED":
        resumed, receipt = _worker(
            wait_env,
            "RESUME",
            {"run_id": status["workflow_run_id"]},
            case.now,
            label="simultaneous-winner-resume",
        )
        assert resumed.returncode == 0 and receipt is not None
        assert receipt["result"]["state"] == "SUCCEEDED"
        assert case.waits.status(case.command["wait_id"])["decision"]["authorization"] is not None
    else:
        assert status["state"] == "CANCELLED"
    with research.engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT count(*) FROM approval.wait_closures WHERE wait_id=:id"),
                {"id": case.command["wait_id"]},
            )
            == 1
        )
        assert c.scalar(
            text("SELECT count(*) FROM approval.envelopes WHERE decision_id=:id"),
            {"id": case.command["wait_id"]},
        ) == int(approve_result.returncode == 0)


def test_deadline_crossed_during_original_action_freeze_rolls_back_atomic_admission(
    research: ResearchHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _v1_case(research)
    submitted = case.waits.submit(case.command)
    deadline = datetime.fromisoformat(submitted["request"]["expires_at"])
    instant = case.now
    monkeypatch.setattr(case.approvals, "_now", lambda _c: instant)

    def after_insert(_c: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        nonlocal instant
        if "INSERT INTO approval.actions " in statement:
            instant = deadline

    def admit(adapter: ApprovalStore, command: dict[str, Any]) -> str:
        store = PostgresRuntime(
            research.engine,
            "TEST",
            definitions=frozenset({DEFINITION}),
            capabilities={OPERATION: adapter},
        )
        return store.admit_operation(
            "approval-wait:" + case.command["wait_id"],
            DEFINITION,
            OPERATION,
            command,
            BUDGET,
            case.now,
        )

    event.listen(research.engine, "after_cursor_execute", after_insert)
    try:
        with pytest.raises(ValueError, match="WAIT_DEADLINE_EXPIRED"):
            case.waits.dispose(
                {"wait_id": case.command["wait_id"], "disposition": "APPROVE"}, admit
            )
    finally:
        event.remove(research.engine, "after_cursor_execute", after_insert)
    status = case.waits.status(case.command["wait_id"])
    assert status["state"] == "INVALIDATED"
    assert "WAIT_DEADLINE_EXPIRED" in status["closure"]["detail"]["reason"]
    with research.engine.connect() as c:
        for table in ("actions", "decisions"):
            assert (
                c.scalar(
                    text(f"SELECT count(*) FROM approval.{table} WHERE id=:id"),
                    {"id": case.command["wait_id"]},
                )
                == 0
            )
        assert (
            c.scalar(
                text("SELECT count(*) FROM approval.envelopes WHERE decision_id=:id"),
                {"id": case.command["wait_id"]},
            )
            == 0
        )
        assert (
            c.scalar(
                text("SELECT count(*) FROM workflow.runs WHERE intake_key=:key"),
                {"key": "approval-wait:" + case.command["wait_id"]},
            )
            == 0
        )
