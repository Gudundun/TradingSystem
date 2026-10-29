"""Formal T12 Plan -> actual output -> immutable display, with no approval authority."""

import io
import json
import subprocess
from copy import deepcopy
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError, NoResultFound

from tests.private_process import require_private_result
from tests.test_pcr_integration import Harness
from tests.test_research_integration import ACTOR, ResearchHarness
from tests.test_valuation_integration import research as research
from tests.test_valuation_integration import valuation_env as valuation_env
from trading_system.approval.infrastructure import DisplayStore
from trading_system.platform.cas import IntegrityError
from trading_system.platform.local_operator import local_principal
from trading_system.workflow.contracts import WorkflowConflict

pytestmark = pytest.mark.integration


def setup(h: ResearchHarness) -> tuple[Harness, dict[str, Any], str, DisplayStore]:
    pcr = Harness(h)
    command, version = pcr.command()
    plan = pcr.finish(pcr.admit(command))
    return pcr, plan, version, DisplayStore(h.engine, h.cas, "TEST", pcr.cap, h.redactor)


def test_formal_owner_display_exact_bytes_and_restart(research: ResearchHarness) -> None:
    pcr, plan, _, cap = setup(research)
    output = io.StringIO()

    def emit(value: str) -> None:
        output.write(value)

    receipt = cap.display(plan["plan_ref"], emit)
    assert receipt["manifest"]["text"] == output.getvalue()
    assert receipt["manifest"]["plan_hash"]
    assert receipt["local_principal"] == local_principal()
    assert receipt["human_perception"] == "UNKNOWN"
    assert receipt["approval_authority"] is False
    assert receipt["transport"] == "CLI_STDOUT_FLUSHED"
    assert receipt["manifest"]["text"].count('"version": 0') >= 1
    assert cap.read(receipt["display_ref"]["object_id"]) == receipt
    restarted = DisplayStore(research.engine, research.cas, "TEST", pcr.cap, research.redactor)
    assert restarted.read(receipt["display_ref"]["object_id"]) == receipt
    assert pcr.cap.result(plan["plan_ref"]) == plan


def test_failed_output_and_failed_commit_create_no_receipt(research: ResearchHarness) -> None:
    _, plan, _, cap = setup(research)
    with research.engine.connect() as c:
        before = c.scalar(text("SELECT count(*) FROM approval.displays"))

    def failed(_: str) -> None:
        raise BrokenPipeError("synthetic broken output")

    with pytest.raises(BrokenPipeError):
        cap.display(plan["plan_ref"], failed)
    output = io.StringIO()

    def fail_insert(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        if "INSERT INTO approval.displays" in statement:
            raise RuntimeError("injected before display commit")

    event.listen(research.engine, "before_cursor_execute", fail_insert)
    try:
        with pytest.raises(RuntimeError):

            def emit(value: str) -> None:
                output.write(value)

            cap.display(plan["plan_ref"], emit)
    finally:
        event.remove(research.engine, "before_cursor_execute", fail_insert)
    assert output.getvalue()
    with research.engine.connect() as c:
        assert c.scalar(text("SELECT count(*) FROM approval.displays")) == before
    assert cap.display(plan["plan_ref"], lambda value: None)["approval_authority"] is False


def test_revoked_policy_blocks_new_display_but_history_replays(research: ResearchHarness) -> None:
    pcr, plan, version, cap = setup(research)
    receipt = cap.display(plan["plan_ref"], lambda value: None)
    head = pcr.policies.head()
    assert head is not None
    pcr.policies.revoke_test(version, expected_generation=head.generation, **ACTOR)
    with pytest.raises(ValueError):
        cap.display(plan["plan_ref"], lambda value: pytest.fail("must not emit"))
    assert cap.read(receipt["display_ref"]["object_id"]) == receipt


def test_exact_version_and_display_cas_integrity(research: ResearchHarness) -> None:
    _, plan, _, cap = setup(research)
    with pytest.raises(NoResultFound):
        cap.display({**plan["plan_ref"], "version": "999"}, lambda value: None)
    receipt = cap.display(plan["plan_ref"], lambda value: None)
    with research.engine.connect() as c:
        key = c.scalar(
            text("SELECT content_key FROM approval.displays WHERE id=:id"),
            {"id": receipt["display_ref"]["object_id"]},
        )
    assert isinstance(key, str)
    # Owner CAS rejects a corrupted receipt rather than accepting a caller DTO.
    path = research.cas.root / key
    raw = path.read_bytes()
    try:
        path.write_bytes(b"tampered")
        with pytest.raises((IntegrityError, ValueError)):
            cap.read(receipt["display_ref"]["object_id"])
    finally:
        path.write_bytes(raw)


def test_display_history_append_only(research: ResearchHarness) -> None:
    _, plan, _, cap = setup(research)
    receipt = cap.display(plan["plan_ref"], lambda value: None)
    for operation in ("DELETE FROM", "UPDATE"):
        with pytest.raises(DBAPIError), research.engine.begin() as c:
            sql = (
                "DELETE FROM approval.displays WHERE id=:id"
                if operation == "DELETE FROM"
                else "UPDATE approval.displays SET local_principal='forged' WHERE id=:id"
            )
            c.execute(text(sql), {"id": receipt["display_ref"]["object_id"]})
    assert cap.read(receipt["display_ref"]["object_id"]) == receipt


def test_new_plan_version_invalidates_current_read_without_rewriting_history(
    research: ResearchHarness,
) -> None:
    pcr = Harness(research)
    command, _ = pcr.command()
    first = pcr.finish(pcr.admit(command))
    cap = DisplayStore(research.engine, research.cas, "TEST", pcr.cap, research.redactor)
    receipt = cap.display(first["plan_ref"], lambda value: None)
    next_command = deepcopy(command)
    next_command["plan_id"] = str(uuid4())
    next_command["expected_base_version"]["plan_version"] = 1
    next_command["as_of"] = research.clock.now().isoformat()
    second = pcr.finish(pcr.admit(next_command))
    assert second["plan_ref"]["version"] == "2"
    with pytest.raises(WorkflowConflict):
        cap.display(first["plan_ref"], lambda value: pytest.fail("stale plan must not emit"))
    assert cap.read(receipt["display_ref"]["object_id"]) == receipt
    assert cap.display(second["plan_ref"], lambda value: None)["plan_ref"] == second["plan_ref"]


def test_cli_actual_output_and_cross_process_read(
    research: ResearchHarness, tmp_path: Path
) -> None:
    _, plan, _, cap = setup(research)
    path = tmp_path / "plan.json"
    path.write_text(json.dumps({"plan_ref": plan["plan_ref"]}), encoding="utf-8")
    result = subprocess.run(
        ["uv", "run", "--locked", "system", "approval-display", "--command-file", str(path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    output = require_private_result(result)
    rendered, receipt_json = output.rsplit("\n", 2)[:2]
    receipt = json.loads(receipt_json)["receipt"]
    assert rendered == receipt["manifest"]["text"]
    assert cap.read(receipt["display_ref"]["object_id"]) == receipt
    path.write_text(json.dumps({"display_ref": receipt["display_ref"]}), encoding="utf-8")
    status = subprocess.run(
        ["uv", "run", "--locked", "system", "approval-display-status", "--command-file", str(path)],
        capture_output=True,
        text=True,
    )
    assert json.loads(require_private_result(status)) == receipt
