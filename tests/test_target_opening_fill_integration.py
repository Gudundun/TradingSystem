"""Actual Owner chain, explicit future target and controlled TEST observation clocks."""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, datetime, time, timedelta
from threading import Event
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import event, text

from tests.test_approval_integration import Harness as LegacyApprovalHarness
from tests.test_execution_assessment import parameters
from tests.test_market_integration import Harness as MarketHarness
from tests.test_opening_observation import observation, provenance
from tests.test_pcr_integration import Harness as PlanHarness
from tests.test_research_integration import ACTOR, BUDGET, ResearchHarness
from tests.test_valuation_integration import research as research
from tests.test_valuation_integration import valuation_env as valuation_env
from trading_system.approval.authorization.infrastructure import ApprovalStore
from trading_system.approval.contracts import DEFINITION as APPROVAL_DEF
from trading_system.approval.contracts import OPERATION as APPROVAL_OP
from trading_system.de.application import OpeningObservation
from trading_system.de.market_contracts import DEFINITION as MARKET_DEF
from trading_system.de.market_contracts import OPERATION as MARKET_OP
from trading_system.de.opening.infrastructure import DEFINITION as OPEN_DEF
from trading_system.de.opening.infrastructure import OPERATION as OPEN_OP
from trading_system.de.opening.infrastructure import OpeningStore
from trading_system.execution.fill.infrastructure import FillStore
from trading_system.execution.fill_contracts import DEFINITION, OPERATION
from trading_system.governance.approval.infrastructure import (
    ApprovalPolicyStore,
    TargetApprovalPolicyStore,
)
from trading_system.governance.execution.infrastructure import ExecutionPolicyStore
from trading_system.governance.execution_policy import METHOD as EXEC_METHOD
from trading_system.governance.execution_policy import ExecutionParameters
from trading_system.governance.target_approval_policy import TARGET_METHOD, TargetApprovalParameters
from trading_system.platform.local_operator import local_principal
from trading_system.workflow.application import Runtime
from trading_system.workflow.infrastructure import PostgresRuntime

pytestmark = pytest.mark.integration


class Harness:
    def __init__(
        self,
        h: ResearchHarness,
        patch: pytest.MonkeyPatch,
        *,
        portfolio_ref: dict[str, Any] | None = None,
        path: str = "AUTO",
        calendar_tail: int = 0,
        execution_parameters: dict[str, Any] | None = None,
    ) -> None:
        self.h, self.patch = h, patch
        today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
        target = today + timedelta(days=1)
        while target.weekday() >= 5:
            target += timedelta(days=1)
        self.target = datetime.combine(target, time(9, 30), ZoneInfo("Asia/Shanghai")).astimezone(
            UTC
        )
        self.cutoff = self.target + timedelta(minutes=5)
        self.pcr = PlanHarness(h)
        original = self.pcr.decision.command

        def fresh_candidate(*args: Any, **kwargs: Any) -> Any:
            command, version = original(*args, **kwargs)
            expiry = (self.cutoff + timedelta(hours=1)).isoformat()
            command["expires_at"] = expiry
            command["candidate"]["expires_at"] = expiry
            return command, version

        patch.setattr(self.pcr.decision, "command", fresh_candidate)
        pc, _ = self.pcr.command()
        if portfolio_ref is not None:
            pc["state_ref"] = portfolio_ref
        self.plan_command = pc
        self.plan = self.pcr.finish(self.pcr.admit(pc))
        mr = PostgresRuntime(
            h.engine,
            "TEST",
            definitions=frozenset({MARKET_DEF}),
            capabilities={MARKET_OP: self.pcr.market},
        )
        market = MarketHarness(h.engine, self.pcr.market, mr)
        days = (target - today).days + calendar_tail
        calendar = {
            "kind": "CALENDAR",
            "venue": "SYNTHETIC",
            "timezone": "Asia/Shanghai",
            "start": today.isoformat(),
            "end": (target + timedelta(days=calendar_tail)).isoformat(),
            "sessions": [
                {
                    "day": (today + timedelta(days=i)).isoformat(),
                    "status": "OPEN" if (today + timedelta(days=i)).weekday() < 5 else "CLOSED",
                }
                for i in range(days + 1)
            ],
        }
        self.calendar_ref = market.ingest(market.record("CALENDAR", data=calendar))
        self.registration = TargetApprovalPolicyStore(h.engine, h.cas, "TEST", h.redactor)
        self.version = str(uuid4())
        self.binding = {
            "plan_ref": self.plan["plan_ref"],
            "action_ref": self.plan["actions"][0]["action_ref"],
            "state_ref": self.plan["state_ref"],
        }
        params = TargetApprovalParameters.model_validate_json(
            json.dumps(
                {
                    "provenance": "SYNTHETIC_TEST",
                    "declaration": "ADOPTED_T13_TEST_PERMISSIONS_NOT_REAL_AUTHORITY",
                    "local_principal": local_principal(),
                    "auto_allowlist": [self.binding],
                    "authorization_model": "approval.target-opening-authorization@2",
                    "calendar_ref": self.calendar_ref,
                    "timezone": "Asia/Shanghai",
                    "opening_time": "09:30:00",
                    "exclusive_cutoff_time": "09:35:00",
                }
            )
        )
        self.registration.register(self.version, params, method=TARGET_METHOD, **ACTOR)
        self.registration.approve_test(self.version, **ACTOR)
        head = self.registration.head()
        assert head is not None
        ref = self.registration.activate_test(
            self.version, expected_generation=head.generation, **ACTOR
        )
        self.approvals = ApprovalStore(
            h.engine,
            h.cas,
            "TEST",
            self.pcr.cap,
            ApprovalPolicyStore(h.engine, h.cas, "TEST", h.redactor),
            h.redactor,
            calendars=self.pcr.market,
        )
        self.ar = PostgresRuntime(
            h.engine,
            "TEST",
            definitions=frozenset({APPROVAL_DEF}),
            capabilities={APPROVAL_OP: self.approvals},
        )
        self.ac = {
            "contract_version": APPROVAL_DEF,
            "applicability": "SYNTHETIC_TEST_ONLY",
            "decision_id": str(uuid4()),
            "path": path,
            **self.binding,
            "policy_snapshot_ref": ref,
            "display_ref": None,
            "disposition": None,
        }
        if path == "HUMAN":
            self.ac["display_ref"] = self.approvals.displays.display(
                self.plan["plan_ref"], lambda value: None
            )["display_ref"]
            self.ac["disposition"] = "APPROVE"
        run = self.ar.admit_operation(
            str(uuid4()), APPROVAL_DEF, APPROVAL_OP, self.ac, BUDGET, h.clock.now()
        )
        Runtime(self.ar).tick(run, h.clock.now(), Event())
        assert self.ar.status(run)["state"] == "SUCCEEDED"
        self.decision = self.approvals.result(self.ac["decision_id"])
        self.auth = self.decision["authorization"]
        self.openings = OpeningStore(h.engine, h.cas, "TEST")
        self.oruntime = PostgresRuntime(
            h.engine,
            "TEST",
            definitions=frozenset({OPEN_DEF}),
            capabilities={OPEN_OP: self.openings},
        )
        self.policies = ExecutionPolicyStore(h.engine, h.cas, "TEST", h.redactor)
        ev = str(uuid4())
        self.policies.register(
            ev,
            ExecutionParameters.model_validate(
                execution_parameters
                or parameters(
                    scenario_version="SYNTHETIC:T14:positive@1", max_data_age_seconds="300"
                )
            ),
            method=EXEC_METHOD,
            **ACTOR,
        )
        self.policies.approve_test(ev, **ACTOR)
        eh = self.policies.head()
        assert eh is not None
        self.execution_policy = self.policies.activate_test(
            ev, expected_generation=eh.generation, **ACTOR
        )
        self.fills = FillStore(
            h.engine, "TEST", self.approvals, self.openings, self.policies, h.redactor
        )
        self.runtime = PostgresRuntime(
            h.engine,
            "TEST",
            definitions=frozenset({DEFINITION}),
            capabilities={OPERATION: self.fills},
        )

    def source(self, *, delay: int = 2, status: str = "TRADED") -> dict[str, Any]:
        key = self.h.cas.put_bytes(b"SYNTHETIC explicit opening source/usage/availability evidence")
        p = provenance(
            raw_key=key,
            usage_basis_key=key,
            availability_basis_key=key,
            published_at=(self.target + timedelta(seconds=1)).isoformat(),
            available_at=(self.target + timedelta(seconds=delay)).isoformat(),
            first_observed_at=(self.target + timedelta(seconds=delay)).isoformat(),
        )
        return observation(
            identity="SYNTHETIC:opening:" + str(uuid4()),
            instrument_ref=self.auth["market_basis"]["instrument_ref"],
            rule_ref=self.auth["market_basis"]["rule_ref"],
            calendar_ref=self.calendar_ref,
            trade_date=self.target.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat(),
            market_at=self.target.isoformat(),
            price="12.005" if status == "TRADED" else None,
            status=status,
            status_reason=None if status == "TRADED" else "SYNTHETIC missing price",
            provenance=p,
        )

    def publish_source(self, *, delay: int = 2, status: str = "TRADED") -> dict[str, str]:
        source = self.source(delay=delay, status=status)
        self.patch.setattr(self.openings, "_now", lambda c: self.target + timedelta(seconds=delay))
        run = self.oruntime.admit_operation(
            str(uuid4()),
            OPEN_DEF,
            OPEN_OP,
            {"record_key": self.h.cas.put_bytes(json.dumps(source).encode())},
            BUDGET,
            self.h.clock.now(),
        )
        Runtime(self.oruntime).tick(run, self.h.clock.now(), Event())
        assert self.oruntime.status(run)["state"] == "SUCCEEDED"
        return {"object_id": source["identity"], "version": "1"}

    def command(self, ref: dict[str, str]) -> dict[str, Any]:
        return {
            "contract_version": DEFINITION,
            "applicability": "SYNTHETIC_TEST_ONLY",
            "execution_id": str(uuid4()),
            "decision_ref": self.decision["decision_ref"],
            "authorization_ref": self.auth["authorization_ref"],
            "expected": {
                k: self.auth[k]
                for k in ("plan_ref", "action_ref", "state_ref", "policy_snapshot_ref", "mode")
            },
            "execution_policy_ref": self.execution_policy,
            "opening_ref": ref,
        }

    def clock(self, when: datetime) -> None:
        self.patch.setattr(self.approvals, "_now", lambda c: when)
        self.patch.setattr(self.fills, "_now", lambda c: when)

    def admit(self, command: dict[str, Any], key: str | None = None) -> str:
        return self.runtime.admit_operation(
            key or str(uuid4()), DEFINITION, OPERATION, command, BUDGET, self.h.clock.now()
        )

    def finish(self, command: dict[str, Any]) -> dict[str, Any]:
        run = self.admit(command)
        Runtime(self.runtime).tick(run, self.h.clock.now(), Event())
        assert self.runtime.status(run)["state"] == "SUCCEEDED"
        return self.fills.result(command["execution_id"])


def test_legal_new_grant_fill_exact_fact_and_legacy_unchanged(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    legacy = LegacyApprovalHarness(research)
    lc = legacy.command()
    original = legacy.finish(legacy.admit(lc))
    raw = json.dumps(original, sort_keys=True)
    h = Harness(research, monkeypatch)
    assert h.auth["contract_version"] == "approval.target-opening-authorization@2"
    assert (
        h.auth["valid_from"] == h.target.isoformat()
        and h.auth["expires_at"] == h.cutoff.isoformat()
    )
    assert "price" not in h.auth["target_opening"]
    assert datetime.fromisoformat(h.auth["issued_at"]) < h.target
    ref = h.publish_source()
    h.clock(h.target + timedelta(seconds=3))
    before = h.pcr.portfolio.result(h.plan["state_ref"])
    cmd = h.command(ref)
    result = h.finish(cmd)
    assert result["execution_success"] and result["fill_count"] == 1
    assert result["fill"]["opening_ref"] == ref and result["fill"]["price"] == "12.005"
    assert result["fill"]["costs"]["slippage_model"] == "ZERO_V1"
    assert result["authorization_consumed"]
    with research.engine.begin() as c:
        assert h.fills.read_fill(c, result["execution_ref"]) == result
        for invalid in (
            {**result["execution_ref"], "version": "2"},
            {**result["execution_ref"], "version": 1},
            {**result["execution_ref"], "unexpected": "field"},
            {"object_id": "", "version": "1"},
        ):
            with pytest.raises(ValueError):
                h.fills.read_fill(c, invalid)
    status = subprocess.run(
        [
            sys.executable,
            "-c",
            "from trading_system.cli import main; raise SystemExit(main())",
            "execution-fill-status",
            "--run-id",
            result["workflow_run_id"],
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert status.returncode == 0, "Cross-process exact Fill status must succeed"
    assert json.loads(status.stdout)["executions"] == [result]
    assert h.pcr.portfolio.result(h.plan["state_ref"]) == before
    assert json.dumps(legacy.cap.result(lc["decision_id"]), sort_keys=True) == raw
    assert original["authorization"]["contract_version"] == "approval.authorization@1"


@pytest.mark.parametrize("case", ["cutoff", "late_price", "revoke", "missing", "not_available"])
def test_late_revoked_missing_or_unavailable_price_zero_fill(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    h = Harness(research, monkeypatch)
    ref = h.publish_source(
        delay=301 if case == "late_price" else 2,
        status="NO_DATA" if case == "missing" else "TRADED",
    )
    h.clock(h.cutoff if case in {"cutoff", "late_price"} else h.target + timedelta(seconds=3))
    if case == "not_available":
        h.clock(h.target + timedelta(seconds=1))
    if case == "revoke":
        h.approvals.revoke(h.ac["decision_id"], str(uuid4()), "SYNTHETIC revoke before Fill")
    result = h.finish(h.command(ref))
    assert result["outcome"] == "REJECTED" and result["fill_count"] == 0
    assert not result["authorization_consumed"] and result["fill"] is None
    with research.engine.begin() as c, pytest.raises(ValueError, match="Exact published Fill"):
        h.fills.read_fill(c, result["execution_ref"])


@pytest.mark.parametrize("table", ["fill_results", "fills", "fill_outbox"])
def test_positive_atomic_rollback_recovery_and_no_new_rights(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
    table: str,
) -> None:
    h = Harness(research, monkeypatch)
    command = h.command(h.publish_source())
    h.clock(h.target + timedelta(seconds=3))
    run = h.admit(command)
    claim = h.runtime.claim(run, research.clock.now())
    assert claim is not None

    def fail(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        if "INSERT INTO execution." + table + " " in statement:
            raise RuntimeError("SYNTHETIC positive publication crash")

    event.listen(research.engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RuntimeError):
            h.runtime.publish(claim, research.clock.now())
    finally:
        event.remove(research.engine, "before_cursor_execute", fail)
    with research.engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT count(*) FROM execution.fills WHERE id=:id"),
                {"id": command["execution_id"]},
            )
            == 0
        )
    h.runtime.publish(claim, research.clock.now())
    original = h.fills.result(command["execution_id"])
    h.clock(h.cutoff)
    h.approvals.revoke(h.ac["decision_id"], str(uuid4()), "SYNTHETIC after published Fill")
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
    assert h.fills.result(command["execution_id"]) == original
    second = h.finish(h.command(command["opening_ref"]))
    assert second["fill_count"] == 0


def test_concurrent_distinct_requests_one_consumption_and_same_key_replay(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(research, monkeypatch)
    display = h.approvals.displays.display(h.plan["plan_ref"], lambda value: None)
    human_command = {
        **h.ac,
        "decision_id": str(uuid4()),
        "path": "HUMAN",
        "display_ref": display["display_ref"],
        "disposition": "APPROVE",
    }
    human_run = h.ar.admit_operation(
        str(uuid4()), APPROVAL_DEF, APPROVAL_OP, human_command, BUDGET, research.clock.now()
    )
    Runtime(h.ar).tick(human_run, research.clock.now(), Event())
    human = h.approvals.result(human_command["decision_id"])
    ref = h.publish_source()
    h.clock(h.target + timedelta(seconds=3))
    commands = [h.command(ref), h.command(ref)]
    commands[1].update(
        decision_ref=human["decision_ref"],
        authorization_ref=human["authorization"]["authorization_ref"],
        expected={
            k: human["authorization"][k]
            for k in ("plan_ref", "action_ref", "state_ref", "policy_snapshot_ref", "mode")
        },
    )
    runs = [h.admit(command) for command in commands]
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(
            pool.map(lambda run: Runtime(h.runtime).tick(run, research.clock.now(), Event()), runs)
        )
    results = [h.fills.result(command["execution_id"]) for command in commands]
    assert sum(r["fill_count"] for r in results) == 1
    assert any("ACTION_ALREADY_FILLED" in r["reasons"] for r in results)
    key = str(uuid4())
    command = h.command(ref)
    run = h.admit(command, key)
    assert h.admit(deepcopy(command), key) == run


def test_end_of_publication_deadline_fence_and_plan_conflict(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(research, monkeypatch)
    command = h.command(h.publish_source())
    h.clock(h.target + timedelta(seconds=3))
    run = h.admit(command)
    claim = h.runtime.claim(run, research.clock.now())
    assert claim is not None
    moments = iter([h.target + timedelta(seconds=3), h.cutoff])
    monkeypatch.setattr(h.fills, "_now", lambda c: next(moments))
    with pytest.raises(ValueError, match="crossed"):
        h.runtime.publish(claim, research.clock.now())
    with research.engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT count(*) FROM execution.fills WHERE id=:id"),
                {"id": command["execution_id"]},
            )
            == 0
        )
    h.clock(h.cutoff)
    h.runtime.publish(claim, research.clock.now())
    assert h.fills.result(command["execution_id"])["fill_count"] == 0
    # Changed expected Base/Action is rejected before any new request is frozen.
    wrong = h.command(command["opening_ref"])
    wrong["expected"]["state_ref"]["object_id"] = str(uuid4())
    with pytest.raises(ValueError):
        h.admit(wrong)


@pytest.mark.parametrize("table", ["opening_observations", "opening_outbox"])
def test_opening_source_rollback_and_same_completion_recovery(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
    table: str,
) -> None:
    h = Harness(research, monkeypatch)
    value = h.source()
    source_bytes = json.dumps(value).encode()
    source_key = research.cas.put_bytes(source_bytes)
    monkeypatch.setattr(h.openings, "_now", lambda c: h.target + timedelta(seconds=2))
    run = h.oruntime.admit_operation(
        str(uuid4()),
        OPEN_DEF,
        OPEN_OP,
        {"record_key": source_key},
        BUDGET,
        research.clock.now(),
    )
    claim = h.oruntime.claim(run, research.clock.now())
    assert claim is not None

    def fail(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        if "INSERT INTO de." + table + " " in statement:
            raise RuntimeError("SYNTHETIC source publication crash")

    event.listen(research.engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RuntimeError):
            h.oruntime.publish(claim, research.clock.now())
    finally:
        event.remove(research.engine, "before_cursor_execute", fail)
    h.oruntime.publish(claim, research.clock.now())
    with research.engine.begin() as c:
        read = h.openings.read_opening(c, {"object_id": value["identity"], "version": "1"})
    assert read["observation"] == OpeningObservation.model_validate(value).model_dump(mode="json")
    assert research.cas.read(source_key) == source_bytes


def test_signing_cannot_bind_calendar_not_known_at_actual_issuance(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(research, monkeypatch)
    owner = h.pcr.market.read_calendar

    def future_calendar(c: object, ref: dict[str, Any]) -> dict[str, Any]:
        result = owner(c, ref)
        return {**result, "system_available_at": h.target.isoformat()}

    monkeypatch.setattr(h.pcr.market, "read_calendar", future_calendar)
    command = {**h.ac, "decision_id": str(uuid4())}
    run = h.ar.admit_operation(
        str(uuid4()), APPROVAL_DEF, APPROVAL_OP, command, BUDGET, research.clock.now()
    )
    claim = h.ar.claim(run, research.clock.now())
    assert claim is not None
    with pytest.raises(ValueError, match="known"):
        h.ar.publish(claim, research.clock.now())


@pytest.mark.parametrize("case", ["plan_version", "execution_policy", "source_integrity"])
def test_changed_basis_revoked_policy_or_corrupt_source_blocks_new_fill(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    from trading_system.platform.cas import IntegrityError

    h = Harness(research, monkeypatch)
    command = h.command(h.publish_source())
    h.clock(h.target + timedelta(seconds=3))
    run = h.admit(command)
    claim = h.runtime.claim(run, research.clock.now())
    assert claim is not None
    if case == "plan_version":
        revised = deepcopy(h.plan_command)
        revised["plan_id"] = str(uuid4())
        revised["expected_base_version"]["plan_version"] = 1
        h.pcr.finish(h.pcr.admit(revised))
        h.runtime.publish(claim, research.clock.now())
        assert h.fills.result(command["execution_id"])["fill_count"] == 0
    elif case == "execution_policy":
        head = h.policies.head()
        assert head is not None
        version = h.policies.read_execution
        with research.engine.begin() as c:
            policy = version(c, h.execution_policy)
        h.policies.revoke_test(
            policy["policy_version_ref"]["version"], expected_generation=head.generation, **ACTOR
        )
        with pytest.raises(ValueError):
            h.runtime.publish(claim, research.clock.now())
    else:

        def corrupt(*args: Any) -> dict[str, Any]:
            raise IntegrityError("SYNTHETIC corrupt opening source")

        monkeypatch.setattr(h.openings, "read_opening", corrupt)
        with pytest.raises(IntegrityError):
            h.runtime.publish(claim, research.clock.now())
    with research.engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT count(*) FROM execution.fills WHERE id=:id"),
                {"id": command["execution_id"]},
            )
            == 0
        )
