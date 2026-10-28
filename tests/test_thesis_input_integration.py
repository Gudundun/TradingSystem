"""Real owner port and TEST evidence replay, without a Thesis publication."""

from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import NoResultFound

from tests.test_research_integration import ResearchHarness
from tests.test_research_integration import research as research
from tests.test_research_integration import t04_env as t04_env
from trading_system.platform.cas import IntegrityError
from trading_system.thesis.application import inspect_assessment
from trading_system.thesis.contracts import AssessmentRef

pytestmark = pytest.mark.integration


def published(h: ResearchHarness) -> tuple[dict[str, Any], str]:
    frozen = h.context()
    version, policy = h.policy(frozen)
    model = h.model(frozen, policy)
    return h.finish(h.admit(model)), version


def counts(h: ResearchHarness) -> list[int]:
    with h.engine.connect() as c:
        return [
            int(c.scalar(text(f"SELECT count(*) FROM {table}")) or 0)
            for table in (
                "research.snapshots",
                "research.assessments",
                "research.publications",
                "research.outbox",
                "workflow.runs",
                "model.runs",
            )
        ]


def test_exact_owner_read_survives_revocation_without_new_authority(
    research: ResearchHarness,
) -> None:
    h = research
    result, policy = published(h)
    head = h.gov.head()
    assert head is not None
    h.gov.revoke_test(
        policy,
        expected_generation=head.generation,
        actor="SYNTHETIC_TEST_OPERATOR",
        reason="SYNTHETIC_TEST_ONLY",
    )
    before = counts(h)
    with h.engine.begin() as c:
        inspection = inspect_assessment(
            h.research,
            c,
            AssessmentRef.model_validate(result["assessment_ref"]),
            environment="TEST",
            instrument="002594.SZ",
            period="2026Q1",
            as_of=result["as_of"],
            cutoff_at=result["cutoff_at"],
        )
        assert inspection["actual_consumption"] == result
        assert inspection["authority"] is False
        assert inspection["consumer_acceptance"] == "UNKNOWN"
        assert inspection["dimensions"]["subject_mapping"]["state"] == "UNKNOWN"
        assert h.research.thesis_assessment(c, result["assessment_ref"]) == result
        for ref in (
            {**result["assessment_ref"], "version": "2"},
            {**result["assessment_ref"], "version": "latest"},
            {**result["assessment_ref"], "extra": True},
        ):
            with pytest.raises(ValueError):
                h.research.thesis_assessment(c, ref)
        with pytest.raises(NoResultFound):
            h.research.thesis_assessment(c, {"object_id": "missing", "version": "1"})
    assert counts(h) == before


def test_owner_port_rejects_corrupt_actual_snapshot(research: ResearchHarness) -> None:
    h = research
    result, _ = published(h)
    with h.engine.connect() as c:
        key = c.scalar(
            text("SELECT content_key FROM research.snapshots WHERE id=:id"),
            {"id": result["input_snapshot_ref"]["object_id"]},
        )
    assert isinstance(key, str)
    # Test-owned CAS bytes only, retained in the dedicated external runtime.
    path = h.cas.root / key
    original = path.read_bytes()
    try:
        path.write_bytes(b"corrupt synthetic snapshot")
        with h.engine.begin() as c, pytest.raises(IntegrityError):
            h.research.thesis_assessment(c, result["assessment_ref"])
    finally:
        path.write_bytes(original)
