"""T13-owned times, real PG, with previously Owner-verified Plan held stable.

The stable upstream read port isolates T13 from the separately recorded legacy
Research timezone issue. It is not cross-timezone acceptance of the whole chain.
"""

from copy import deepcopy
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Connection, text

from tests.test_approval_integration import Harness
from tests.test_research_integration import ResearchHarness
from tests.test_valuation_integration import research as research
from tests.test_valuation_integration import valuation_env as valuation_env
from trading_system.approval.contracts import PlanReader
from trading_system.platform.cas import IntegrityError

pytestmark = pytest.mark.integration


class StableVerifiedPlan:
    def __init__(self, value: dict[str, Any], owner: PlanReader) -> None:
        self.value, self.owner = value, owner

    def fence(
        self, transaction: object, ref: dict[str, Any], *, plan_ref: dict[str, Any] | None = None
    ) -> None:
        self.owner.fence(transaction, ref, plan_ref=plan_ref)

    def approval_input(
        self, transaction: object, ref: dict[str, Any], *, historical: bool = False
    ) -> dict[str, Any]:
        assert ref == self.value["plan"]["plan_ref"]
        return deepcopy(self.value)


@pytest.mark.parametrize("legacy", [False, True])
def test_t13_times_replay_across_offsets_without_rewriting_history(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
    legacy: bool,
) -> None:
    h = Harness(research)
    with research.engine.begin() as c:
        verified = h.pcr.cap.approval_input(c, h.plan["plan_ref"])
    upstream = StableVerifiedPlan(verified, h.pcr.cap)
    h.cap.plans = upstream
    h.cap.displays.plans = upstream
    original_resolve = h.cap._resolve

    def old_writer(
        c: Connection, cmd: Any, *, historical: bool = False, admission: bool = False
    ) -> dict[str, Any]:
        frozen = original_resolve(c, cmd, historical=historical, admission=admission)
        if admission:
            for owner, field in (("policy", "activated_at"), ("display", "emitted_at")):
                frozen[owner][field] = (
                    datetime.fromisoformat(frozen[owner][field])
                    .astimezone(timezone(timedelta(hours=8)))
                    .isoformat()
                )
        return frozen

    if legacy:
        # Simulate the old writer at initial INSERT, never UPDATE stored history.
        monkeypatch.setattr(h.cap, "_resolve", old_writer)
    command = h.command()
    run = h.admit(command)
    monkeypatch.setattr(h.cap, "_resolve", original_resolve)
    result = h.finish(run)
    identity = command["decision_id"]
    with research.engine.begin() as c:
        before = dict(
            c.execute(text("SELECT * FROM approval.actions WHERE id=:id"), {"id": identity})
            .mappings()
            .one()
        )
    if legacy:
        assert before["content"]["policy"]["activated_at"].endswith("+08:00")
    else:
        assert before["content"]["policy"]["activated_at"].endswith("+00:00")
    for zone in ("UTC", "Asia/Shanghai"):
        with research.engine.begin() as c:
            c.execute(text("SELECT set_config('TimeZone',:zone,true)"), {"zone": zone})
            assert h.cap.read_in(c, identity) == result
            h.cap.validate(c, {"action_ref": {"object_id": identity, "version": "1"}})
            assert (
                h.cap.authorize(c, identity, h.expected(result["authorization"]))
                == result["authorization"]
            )
    # Compatibility admits equivalent representation only, never a changed
    # instant, a naive timestamp or extra fields.
    for owner, field in (("policy", "activated_at"), ("display", "emitted_at")):
        for mutation in ("changed_instant", "naive", "extra_field"):

            def changed(
                c: Connection,
                cmd: Any,
                *,
                historical: bool = False,
                admission: bool = False,
                owner: str = owner,
                field: str = field,
                mutation: str = mutation,
            ) -> dict[str, Any]:
                value = original_resolve(c, cmd, historical=historical, admission=admission)
                instant = datetime.fromisoformat(value[owner][field])
                if mutation == "changed_instant":
                    value[owner][field] = (instant + timedelta(microseconds=1)).isoformat()
                elif mutation == "naive":
                    value[owner][field] = instant.replace(tzinfo=None).isoformat()
                else:
                    value[owner]["untrusted_extra"] = "must not be ignored"
                return value

            monkeypatch.setattr(h.cap, "_resolve", changed)
            with pytest.raises(IntegrityError):
                h.cap.result(identity)
    monkeypatch.setattr(h.cap, "_resolve", original_resolve)
    audit = h.cap.revoke(identity, str(uuid4()), "timezone representation synthetic revocation")
    assert datetime.fromisoformat(audit["revoked_at"]).utcoffset() == UTC.utcoffset(None)
    assert h.cap.audit(identity)["decision"] == result
    with research.engine.begin() as c:
        after = dict(
            c.execute(text("SELECT * FROM approval.actions WHERE id=:id"), {"id": identity})
            .mappings()
            .one()
        )
    assert after == before
