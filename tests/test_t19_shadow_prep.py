"""Check the four T19 handoffs using one synthetic TEST/SHADOW HUMAN chain."""

from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from tests.test_learning_workflow_integration import existing_research as existing_research
from tests.test_learning_workflow_integration import learning_env as learning_env
from tests.test_portfolio_ledger_integration import LedgerHarness
from tests.test_portfolio_ledger_integration import command as booking_command
from tests.test_research_integration import BUDGET, ResearchHarness
from tests.test_t17c_delivery_integration import ledger_delivery_store

pytestmark = pytest.mark.integration


def test_owner_readbacks_link_verified_evidence_to_the_booked_human_shadow_fill(
    existing_research: ResearchHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = existing_research
    ledger = LedgerHarness(h, monkeypatch, "HUMAN")
    execution = ledger.execution
    decisions = execution.pcr.decision

    with h.engine.begin() as c:
        plan = execution.pcr.cap.read(c, execution.plan["plan_ref"])
        candidate = decisions.cap.read_candidate(c, plan["candidate_ref"], historical=True)
        decision = decisions.cap.read(c, candidate["decision_ref"], historical=True)
        thesis = decisions.v.theses.read(c, decision["thesis_ref"], historical=True)
        assessment = h.research.thesis_assessment(c, thesis["assessment_ref"])
        context = h.de.research_context(c, assessment["context_ref"])

        # Evidence and Research: the exact verified PDF member supports the claims.
        (member,) = context["members"]
        facts = member["content"]["facts"]
        fields = facts["extraction"]["fields"]
        assert facts["fixture"] is True
        assert facts["sources"]
        digest = facts["raw_sha256"]
        assert h.cas.read(f"sha256/{digest[:2]}/{digest}").startswith(b"%PDF-")
        assert set(fields) == {
            "revenue",
            "net_profit",
            "adjusted_profit",
            "operating_cashflow",
            "report_explanation",
            "unaudited",
            "currency",
        }
        assert fields["unaudited"]["value"] is True
        assert context["pit_mode"] == "SYSTEM_AVAILABLE"
        assert datetime.fromisoformat(member["available_at"]) <= datetime.fromisoformat(
            context["cutoff_at"]
        )

        assert thesis["context_ref"] == assessment["context_ref"]
        assert thesis["evidence_refs"] == assessment["evidence_refs"] == [member["ref"]]
        assert [
            (claim["evidence"]["field"], claim["evidence"]["slot"], claim["evidence"]["value"])
            for claim in assessment["claims"]
        ] == [
            ("net_profit", "current", "10.00"),
            ("currency", "value", "CNY"),
        ]
        assert assessment["unknowns"] == []
        for claim in assessment["claims"]:
            citation = claim["evidence"]
            assert citation["evidence_ref"] == member["ref"]
            field = fields[citation["field"]]
            assert (citation["page"], citation["quote"]) == (field["page"], field["quote"])
        assert assessment["contradictions"] == []
        assert assessment["real_strict_pit"] == "UNKNOWN"

        # Decision and Plan: the non-executable proposal supplies the candidate.
        assert decision["decision_ref"] == candidate["decision_ref"]
        assert decision["proposal"]["executable"] is False
        assert decision["proposal"]["proposal_ref"] == plan["candidate_ref"]
        assert candidate["candidate"]["thesis_ref"] == thesis["thesis_ref"]
        assert plan["state_ref"] == ledger.v0["state_ref"]
        risk = plan["risk_assessment"]
        assert risk["policy_snapshot_ref"] == execution.plan_command["policy_snapshot_ref"]
        assert risk["decision"] == plan["target"]["economic_target"]["constraint_check"]
        assert risk["decision"]["outcome"] == "PASS"

    published = ledger.fill()
    fill_ref = published["execution_ref"]
    command = booking_command(ledger.identity, "HUMAN", fill=fill_ref, kind="BOOK_FILL", version=0)
    booked = ledger.finish(command)
    delivery = ledger_delivery_store(h, ledger)
    now = execution.target + timedelta(seconds=5)
    delivery_id = delivery.intake(published["completion_id"], BUDGET, now)
    ack = delivery.advance(delivery_id, now)

    # Action and Ledger: the Execution event acknowledges the original BOOK_FILL.
    with h.engine.begin() as c:
        authorization = execution.approvals.read_in(c, execution.ac["decision_id"])["authorization"]
        fill = execution.fills.read_fill(c, fill_ref, portfolio_run_id=ledger.identity)["fill"]
        opening = execution.openings.read_opening(c, fill["opening_ref"])
        receipt = ledger.cap.review_receipt(c, booked["command_ref"])
        state = ledger.genesis.read(c, receipt["state_ref"])

    assert fill["mode"] == {
        "environment": "TEST",
        "portfolio_mode": "SHADOW",
        "approval_path": "HUMAN",
    }
    assert fill["authorization_ref"] == authorization["authorization_ref"]
    assert fill["plan_ref"] == authorization["plan_ref"] == plan["plan_ref"]
    assert fill["action_ref"] == authorization["action_ref"] == plan["actions"][0]["action_ref"]
    assert fill["state_ref"] == authorization["state_ref"] == plan["state_ref"]
    assert Decimal(fill["price"]) == Decimal(opening["observation"]["price"])
    assert ack["state"] == "ACKED"
    assert ack["binding"]["source"]["execution_ref"] == receipt["fill_ref"] == fill_ref
    assert ack["receipt"] == booked
    assert receipt["state_ref"] == {"object_id": ledger.identity, "version": 1}
    assert state == receipt["state"]
    assert state["ledger_event_ids"] == [*ledger.v0["ledger_event_ids"], receipt["event_id"]]
