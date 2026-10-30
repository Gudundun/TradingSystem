"""Enrollment/qualification/CAS boundaries, distinct from pure accounting vectors."""

from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import text

from tests.test_portfolio_ledger_integration import LedgerHarness, command
from tests.test_research_integration import BUDGET, ResearchHarness
from tests.test_target_opening_fill_integration import Harness
from tests.test_valuation_integration import research as research
from tests.test_valuation_integration import valuation_env as valuation_env
from trading_system.approval.contracts import DEFINITION as APPROVAL_DEF
from trading_system.approval.contracts import OPERATION as APPROVAL_OP
from trading_system.platform.cas import IntegrityError
from trading_system.portfolio.accounting_contracts import DEFINITION, OPERATION
from trading_system.portfolio.ledger.infrastructure import AccountingStore
from trading_system.portfolio.projection import sellability
from trading_system.workflow.contracts import WorkflowConflict
from trading_system.workflow.infrastructure import PostgresRuntime

pytestmark = pytest.mark.integration


def test_old_shared_fill_never_enrolled_or_implicitly_migrated(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = Harness(research, monkeypatch)
    source = old.command(old.publish_source())
    old.clock(old.target + timedelta(seconds=3))
    original = old.finish(source)
    cap = AccountingStore(
        research.engine,
        "TEST",
        old.fills,
        old.pcr.market,
        research.redactor,
        old.pcr.portfolio,
        old.pcr.cap,
    )
    store = PostgresRuntime(
        research.engine, "TEST", definitions=frozenset({DEFINITION}), capabilities={OPERATION: cap}
    )
    value = command(old.plan["state_ref"]["object_id"], "AUTO")
    run = store.admit_operation(
        str(uuid4()), DEFINITION, OPERATION, value, BUDGET, research.clock.now()
    )
    claim = store.claim(run, research.clock.now())
    assert claim is not None
    with pytest.raises(WorkflowConflict, match="Previously planned/shared"):
        store.publish(claim, research.clock.now())
    with research.engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT count(*) FROM portfolio.accounting_runs WHERE id=:id"),
                {"id": value["portfolio_run_id"]},
            )
            == 0
        )
    assert old.fills.result(source["execution_id"]) == original


def test_wrong_path_authorization_wrong_cas_and_head_corruption_rejected(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = LedgerHarness(research, monkeypatch)
    wrong: dict[str, Any] = {
        **h.execution.ac,
        "decision_id": str(uuid4()),
        "path": "HUMAN",
        "disposition": "APPROVE",
        "display_ref": h.execution.approvals.displays.display(
            h.execution.plan["plan_ref"], lambda value: None
        )["display_ref"],
    }
    with pytest.raises(ValueError, match="immutable PortfolioRun path"):
        h.execution.ar.admit_operation(
            str(uuid4()), APPROVAL_DEF, APPROVAL_OP, wrong, BUDGET, research.clock.now()
        )
    fill = h.fill()
    bad = command(h.identity, "AUTO", fill=fill["execution_ref"], kind="BOOK_FILL", version=1)
    run = h.admit(bad)
    claim = h.runtime.claim(run, research.clock.now())
    assert claim is not None
    with pytest.raises(WorkflowConflict, match="CAS expected"):
        h.runtime.publish(claim, research.clock.now())
    bad.update(command_id=str(uuid4()), expected_version=0)
    h.finish(bad)
    with research.engine.begin() as c, pytest.raises(IntegrityError, match="latest immutable"):
        # Reversible TEST corruption; the exception rolls back the head update.
        c.execute(
            text("UPDATE portfolio.accounting_heads SET version=0 WHERE run_id=:id"),
            {"id": h.identity},
        )
        h.genesis.assert_current(c, {"object_id": h.identity, "version": 0})


def test_missing_next_day_coverage_preserves_booked_truth_and_unknown_sellability(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = LedgerHarness(research, monkeypatch, tail=0)
    fill = h.fill()
    result = h.finish(
        command(h.identity, "AUTO", fill=fill["execution_ref"], kind="BOOK_FILL", version=0)
    )
    position = next(iter(result["state"]["positions"].values()))
    assert position["lots"][0]["status"] == "UNKNOWN"
    assert sellability(position, (h.execution.target + timedelta(days=10)).isoformat()) == {
        "status": "UNKNOWN",
        "shares": None,
    }
