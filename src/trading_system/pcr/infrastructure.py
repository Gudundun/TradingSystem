"""PC&R Plan Owner on the existing T02 admission/lease/atomic publication seam.

Lock order: workflow run/intake -> Portfolio Run fence -> upstream policies ->
PC&R portfolio head -> plan identity. No writes to any upstream Owner tables.
"""

import hashlib
import json
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

from sqlalchemy import Connection, Engine, RowMapping, text

from trading_system.de.application import ExactRef
from trading_system.pcr.application import check_publication_time, construct
from trading_system.pcr.contracts import (
    DEFINITION,
    CandidateReader,
    ConstraintPolicyHistoryReader,
    ConstraintPolicyReader,
    ConstructionCommand,
    HistoricalStateReader,
    MarketReader,
    PlanSuperseded,
    ReplanningCommand,
    StateReader,
)
from trading_system.platform.cas import IntegrityError, LocalCAS
from trading_system.platform.secrets import SecretRedactor
from trading_system.portfolio.application import GuardedCorporateActionWrite
from trading_system.portfolio.contracts import PlanningReader, PlanningSnapshotReader
from trading_system.thesis.contracts import VersionRef
from trading_system.workflow.contracts import Claim, WorkflowConflict


def encoded(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def parse(value: dict[str, Any]) -> ConstructionCommand:
    return (
        ReplanningCommand
        if value.get("contract_version") == "pcr.construct@2"
        else ConstructionCommand
    ).model_validate_json(encoded(value))


class PlanHistoryReader:
    """Rebuild exact Plan history using a caller-owned transaction.

    The reader owns no engine, opens no connection and exposes no write method.
    The production :class:`PlanStore` adds admission, locking and publication
    while sharing this exact historical replay.
    """

    environment = "TEST"
    definition = DEFINITION

    def __init__(
        self,
        cas: LocalCAS,
        environment: str,
        candidates: CandidateReader,
        markets: MarketReader,
        states: HistoricalStateReader,
        policies: ConstraintPolicyHistoryReader,
        redactor: SecretRedactor,
        planning: PlanningSnapshotReader | None = None,
        execution_policies: Any = None,
        *,
        corporate_actions: GuardedCorporateActionWrite | None = None,
    ) -> None:
        if environment != "TEST":
            raise ValueError("PC&R supports adopted SYNTHETIC TEST only")
        self.cas = cas
        self.candidates, self.markets, self.states, self.policies = (
            candidates,
            markets,
            states,
            policies,
        )
        self.redactor = redactor
        self.planning, self.execution_policies = planning, execution_policies
        self.corporate_actions = corporate_actions

    def _resolve(
        self,
        c: Connection,
        command: ConstructionCommand,
        *,
        admission: bool = False,
        historical: bool = False,
    ) -> dict[str, Any]:
        self._fence_resolution(c, command, historical=historical, admission=admission)
        candidate = self.candidates.read_candidate(
            c, command.candidate_ref.model_dump(), historical=historical
        )
        market = self.markets.read_snapshot(c, command.market_ref.model_dump())
        state = self.states.read(c, command.state_ref.model_dump())
        policy = (
            cast(ConstraintPolicyReader, self.policies).freeze_portfolio(
                c, command.policy_snapshot_ref.model_dump()
            )
            if admission
            else self.policies.read_portfolio(
                c, command.policy_snapshot_ref.model_dump(), historical=historical
            )
        )
        if command.expected_base_version.portfolio_state_version != state["state_ref"]["version"]:
            raise WorkflowConflict("Stale ExpectedBaseVersion PortfolioState")
        if any(
            datetime.fromisoformat(value) > command.as_of
            for value in (
                candidate["generated_at"],
                market["published_at"],
                state["as_of"],
                market["snapshot"]["input"]["cutoff_at"],
                market["snapshot"]["input"]["requested_as_of"],
                policy["activated_at"],
            )
        ):
            raise ValueError("Input became available after construction cutoff")
        frozen = {
            "command": command.model_dump(mode="json"),
            "candidate": candidate,
            "market": market,
            "state": state,
            "policy": policy,
        }
        if self.redactor.redact(encoded(frozen).decode()) != encoded(frozen).decode():
            raise ValueError("Secret material refused")
        if isinstance(command, ReplanningCommand):
            if self.planning is None or self.execution_policies is None:
                raise ValueError("Explicit Portfolio Planning and Governance budget ports required")
            snapshot = self.planning.read_snapshot(c, command.planning_snapshot_ref.model_dump())
            if (
                snapshot["state"] != state
                or snapshot["market"] != market
                or datetime.fromisoformat(snapshot["created_at"]) > command.as_of
            ):
                raise ValueError("PlanningSnapshot exact State/Market/cutoff mismatch")
            frozen["planning"] = snapshot
            frozen["execution_policy"] = self.execution_policies.read_execution(
                c,
                command.execution_policy_ref.model_dump(),
                historical=historical,
                admission=admission,
            )
            self.execution_policies.assert_budget_available(
                c, command.execution_policy_ref.model_dump(), command.as_of
            )
        construct(command, frozen)
        return frozen

    def _fence_resolution(
        self, c: Connection, command: ConstructionCommand, *, historical: bool, admission: bool
    ) -> None:
        if not historical or admission:
            raise ValueError("PlanHistoryReader requires exact historical replay")

    def _load(
        self,
        c: Connection,
        inputs: dict[str, Any],
        *,
        historical: bool = False,
    ) -> tuple[str, dict[str, Any]]:
        if set(inputs) != {"input_snapshot_ref"}:
            raise ValueError("Exact PC&R input snapshot required")
        ref = VersionRef.model_validate(inputs["input_snapshot_ref"])
        if ref.version != "1":
            raise ValueError("Exact PC&R input snapshot version required")
        row = (
            c.execute(text("SELECT * FROM pcr.snapshots WHERE id=:id"), {"id": ref.object_id})
            .mappings()
            .one()
        )
        raw = self.cas.read(row["content_key"])
        frozen = json.loads(raw)
        command = parse(frozen["command"])
        if (
            hashlib.sha256(raw).hexdigest() != row["content_hash"]
            or row["plan_id"] != command.plan_id
            or encoded(self._resolve(c, command, historical=historical)) != raw
        ):
            raise IntegrityError("PC&R exact input snapshot mismatch")
        return ref.object_id, frozen

    def _content(
        self,
        snapshot: str,
        frozen: dict[str, Any],
        run: str,
        request: str,
        attempt: str,
        generated: datetime,
    ) -> dict[str, Any]:
        command = parse(frozen["command"])
        if isinstance(command, ReplanningCommand):
            generated = generated.astimezone(UTC)
        version = str(command.expected_base_version.plan_version + 1)
        target = construct(command, frozen)
        target_ref = {"object_id": command.plan_id + ":target", "version": "1"}
        risk_ref = {"object_id": command.plan_id + ":risk", "version": "1"}
        evaluation_ref = {"object_id": command.plan_id + ":evaluation", "version": "1"}
        plan_ref = {"object_id": command.plan_id, "version": version}
        scope = {
            "owner": "pcr",
            "scope_ref": {"object_id": command.plan_id + ":scope", "version": "1"},
            "instrument": target["instrument"],
            "direction": "BUY",
            "shares": target["shares"],
        }
        action = {
            "owner": "pcr",
            "action_ref": {"object_id": command.plan_id + ":action", "version": "1"},
            "plan_ref": plan_ref,
            "scope": scope,
            "economic_target": target,
        }
        return {
            "owner": "pcr",
            "contract_version": "pcr.plan@2"
            if isinstance(command, ReplanningCommand)
            else "pcr.plan@1",
            "applicability": "SYNTHETIC_TEST_ONLY",
            "plan_ref": plan_ref,
            "method": command.method,
            "expected_base_version": command.expected_base_version.model_dump(),
            "state_ref": command.state_ref.model_dump(),
            "candidate_ref": command.candidate_ref.model_dump(),
            "market_ref": command.market_ref.model_dump(),
            "policy": frozen["policy"],
            "input_snapshot_ref": {"object_id": snapshot, "version": "1"},
            "target": {
                "target_ref": target_ref,
                "input_snapshot_ref": {"object_id": snapshot, "version": "1"},
                "economic_target": target,
            },
            "risk_assessment": {
                "assessment_ref": risk_ref,
                "target_ref": target_ref,
                "policy_snapshot_ref": command.policy_snapshot_ref.model_dump(),
                "decision": target["constraint_check"],
            },
            "construction_evaluation": {
                "evaluation_ref": evaluation_ref,
                "assessment_ref": risk_ref,
                "outcome": "PASS",
            },
            "actions": [action],
            "declaration": command.declaration.model_dump(),
            "upstream_status": frozen["candidate"]["upstream_status"],
            "real_investment_eligibility": "UNKNOWN",
            "investment_value": "UNKNOWN",
            "execution_authority": False,
            "workflow_run_id": run,
            "request_id": request,
            "attempt_id": attempt,
            "generated_at": generated.isoformat(),
        }

    def read(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        c = cast(Connection, transaction)
        exact = VersionRef.model_validate(ref)
        row = (
            c.execute(
                text("SELECT * FROM pcr.plans WHERE id=:id AND version=:v"),
                {"id": exact.object_id, "v": int(exact.version)},
            )
            .mappings()
            .one()
        )
        snapshot, frozen = self._load(
            c,
            {"input_snapshot_ref": {"object_id": row["snapshot_id"], "version": "1"}},
            historical=True,
        )
        expected = self._content(
            snapshot,
            frozen,
            row["run_id"],
            row["request_id"],
            row["attempt_id"],
            row["generated_at"],
        )
        command = parse(frozen["command"])
        if (
            row["content"] != expected
            or expected["plan_ref"] != ref
            or row["portfolio_run_id"] != command.state_ref.object_id
            or row["base_state_version"] != command.state_ref.version
        ):
            raise IntegrityError("Plan exact replay mismatch")
        for table, item, identity in (
            ("targets", expected["target"], command.plan_id + ":target"),
            ("assessments", expected["risk_assessment"], command.plan_id + ":risk"),
            ("evaluations", expected["construction_evaluation"], command.plan_id + ":evaluation"),
            ("actions", expected["actions"][0], command.plan_id + ":action"),
        ):
            if (
                c.scalar(text(f"SELECT content FROM pcr.{table} WHERE id=:id"), {"id": identity})
                != item
            ):
                raise IntegrityError("Incomplete Plan construction DAG/actions")
        receipt = (
            c.execute(
                text("""SELECT pub.*,q.specification,a.request_id AS attempt_request
            FROM pcr.publications pub JOIN pcr.outbox o ON o.id=pub.id AND o.plan_id=pub.plan_id
            JOIN workflow.requests q ON q.id=:request AND q.completion_id=pub.completion_id
            JOIN workflow.attempts a ON a.id=pub.attempt_id
            WHERE pub.plan_id=:plan"""),
                {"request": row["request_id"], "plan": row["id"]},
            )
            .mappings()
            .one()
        )
        if (
            receipt["completion_id"] != row["completion_id"]
            or receipt["attempt_id"] != row["attempt_id"]
            or receipt["attempt_request"] != row["request_id"]
            or receipt["published_at"] != row["generated_at"]
            or receipt["specification"]["inputs"]
            != {"input_snapshot_ref": {"object_id": snapshot, "version": "1"}}
            or parse(receipt["specification"]["admission_specification"]["inputs"]).model_dump(
                mode="json"
            )
            != command.model_dump(mode="json")
        ):
            raise IntegrityError("Plan publication provenance mismatch")
        return expected


class PlanStore(PlanHistoryReader):
    """Production PC&R writer sharing the exact history read path."""

    states: StateReader
    planning: PlanningReader | None

    def __init__(
        self,
        engine: Engine,
        cas: LocalCAS,
        environment: str,
        candidates: CandidateReader,
        markets: MarketReader,
        states: StateReader,
        policies: ConstraintPolicyReader,
        redactor: SecretRedactor,
        planning: PlanningReader | None = None,
        execution_policies: Any = None,
    ) -> None:
        super().__init__(
            cas,
            environment,
            candidates,
            markets,
            states,
            policies,
            redactor,
            planning,
            execution_policies,
        )
        with engine.connect() as c:
            if tuple(c.execute(text("SELECT current_database(),current_user")).one()) != (
                "ai_investment_test",
                "ts_test",
            ):
                raise ValueError("PC&R database identity mismatch")
        self.engine = engine

    def _fence_resolution(
        self, c: Connection, command: ConstructionCommand, *, historical: bool, admission: bool
    ) -> None:
        self.fence(c, command.state_ref.model_dump())

    def fence(
        self, transaction: object, ref: dict[str, Any], *, plan_ref: dict[str, Any] | None = None
    ) -> None:
        if plan_ref is not None:
            exact = VersionRef.model_validate(plan_ref)
            row = (
                cast(Connection, transaction)
                .execute(
                    text("SELECT version,content FROM pcr.plans WHERE id=:id"),
                    {"id": exact.object_id},
                )
                .mappings()
                .one_or_none()
            )
            if (
                row is None
                or str(row["version"]) != exact.version
                or row["content"]["state_ref"] != ref
            ):
                raise ValueError("Exact Plan/State binding required before Run fence")
        self.states.fence(transaction, ref)

    def _head(self, c: Connection, portfolio_run_id: str) -> RowMapping:
        c.execute(
            text("""INSERT INTO pcr.heads(portfolio_run_id,version)
            VALUES (:id,0) ON CONFLICT DO NOTHING"""),
            {"id": portfolio_run_id},
        )
        return (
            c.execute(
                text("SELECT * FROM pcr.heads WHERE portfolio_run_id=:id FOR UPDATE"),
                {"id": portfolio_run_id},
            )
            .mappings()
            .one()
        )

    def _expected(self, c: Connection, command: ConstructionCommand) -> None:
        if isinstance(command, ReplanningCommand):
            assert self.planning is not None
            self.planning.assert_current(c, command.planning_snapshot_ref.model_dump())
        else:
            self.states.assert_current(c, command.state_ref.model_dump())
        head = self._head(c, command.state_ref.object_id)
        if head["version"] != command.expected_base_version.plan_version:
            raise WorkflowConflict("Stale ExpectedBaseVersion Plan head")
        # Serialize globally unique plan identity before stamping actual publication time.
        c.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:id, 12))"), {"id": command.plan_id}
        )
        if c.scalar(text("SELECT id FROM pcr.plans WHERE id=:id"), {"id": command.plan_id}):
            raise WorkflowConflict("Plan identity already published")

    def _now(self, c: Connection) -> datetime:
        return cast(datetime, c.scalar(text("SELECT clock_timestamp()")))

    def assert_unused(self, transaction: object, identity: str) -> None:
        """Read-only enrollment check under Portfolio's shared qualification lock."""
        c = cast(Connection, transaction)
        if c.scalar(
            text("SELECT id FROM pcr.plans WHERE portfolio_run_id=:id LIMIT 1"), {"id": identity}
        ):
            raise WorkflowConflict("Previously planned/shared Run cannot enter T16 accounting")

    def _time(
        self, c: Connection, command: ConstructionCommand, frozen: dict[str, Any]
    ) -> datetime:
        now = self._now(c)
        check_publication_time(command, frozen, now)
        return now

    def _check_company_actions(
        self, c: Connection, command: ConstructionCommand, frozen: dict[str, Any]
    ) -> None:
        if self.corporate_actions is not None:
            market_input = frozen["market"]["snapshot"]["input"]
            self.corporate_actions.check(
                c,
                stage="PLAN",
                portfolio_run_id=command.state_ref.object_id,
                instrument_ref=ExactRef.model_validate(market_input["instrument_ref"]),
                calendar_ref=ExactRef.model_validate(market_input["calendar_ref"]),
            )

    def freeze(self, transaction: object, inputs: dict[str, Any]) -> dict[str, Any]:
        c = cast(Connection, transaction)
        command = parse(inputs)
        c.execute(text("LOCK TABLE pcr.snapshots IN ROW EXCLUSIVE MODE"))
        frozen = self._resolve(c, command, admission=True)
        self._expected(c, command)
        self._check_company_actions(c, command, frozen)
        now = self._time(c, command, frozen)
        raw, identity = encoded(frozen), str(uuid4())
        c.execute(
            text("INSERT INTO pcr.snapshots VALUES (:id,:plan,:key,:hash,:now)"),
            {
                "id": identity,
                "plan": command.plan_id,
                "key": self.cas.put_bytes(raw),
                "hash": hashlib.sha256(raw).hexdigest(),
                "now": now,
            },
        )
        return {"input_snapshot_ref": {"object_id": identity, "version": "1"}}

    def validate(self, transaction: object, inputs: dict[str, Any]) -> None:
        c = cast(Connection, transaction)
        ref = inputs.get("input_snapshot_ref", {})
        published = c.scalar(
            text("""SELECT p.id FROM pcr.plans p
            JOIN pcr.publications pub ON pub.plan_id=p.id AND pub.completion_id=p.completion_id
            WHERE p.snapshot_id=:id"""),
            {"id": ref.get("object_id")},
        )
        _, frozen = self._load(c, inputs, historical=published is not None)
        command = parse(frozen["command"])
        if published is not None:
            self.read(
                c,
                {
                    "object_id": str(published),
                    "version": str(command.expected_base_version.plan_version + 1),
                },
            )
        else:
            self._expected(c, command)
            self._time(c, command, frozen)

    def publish(
        self,
        transaction: object,
        inputs: dict[str, Any],
        claim: Claim,
        now: datetime,
    ) -> str:
        c = cast(Connection, transaction)
        for table in (
            "targets",
            "assessments",
            "evaluations",
            "plans",
            "actions",
            "publications",
            "outbox",
        ):
            c.execute(text(f"LOCK TABLE pcr.{table} IN ROW EXCLUSIVE MODE"))
        previous = self.publication(c, claim.completion_id)
        if previous is not None:
            return previous
        snapshot, frozen = self._load(c, inputs)
        command = parse(frozen["command"])
        self._expected(c, command)
        self._check_company_actions(c, command, frozen)
        generated = self._time(c, command, frozen)
        content = self._content(
            snapshot, frozen, claim.run_id, claim.request_id, claim.attempt_id, generated
        )
        target, risk, evaluation = (
            content["target"],
            content["risk_assessment"],
            content["construction_evaluation"],
        )
        for table, item, identity, parent in (
            ("targets", target, target["target_ref"]["object_id"], snapshot),
            (
                "assessments",
                risk,
                risk["assessment_ref"]["object_id"],
                target["target_ref"]["object_id"],
            ),
            (
                "evaluations",
                evaluation,
                evaluation["evaluation_ref"]["object_id"],
                risk["assessment_ref"]["object_id"],
            ),
        ):
            c.execute(
                text(f"INSERT INTO pcr.{table} VALUES (:id,:parent,CAST(:content AS jsonb))"),
                {"id": identity, "parent": parent, "content": encoded(item).decode()},
            )
        c.execute(
            text("""INSERT INTO pcr.plans VALUES
            (:id,:portfolio,:version,:base_state,:snapshot,:evaluation,:completion,
             CAST(:content AS jsonb),
             :request,:run,:attempt,:now)"""),
            {
                "id": command.plan_id,
                "portfolio": command.state_ref.object_id,
                "base_state": command.state_ref.version,
                "version": command.expected_base_version.plan_version + 1,
                "snapshot": snapshot,
                "evaluation": evaluation["evaluation_ref"]["object_id"],
                "completion": claim.completion_id,
                "content": encoded(content).decode(),
                "request": claim.request_id,
                "run": claim.run_id,
                "attempt": claim.attempt_id,
                "now": generated,
            },
        )
        action = content["actions"][0]
        c.execute(
            text("INSERT INTO pcr.actions VALUES (:id,:plan,CAST(:content AS jsonb))"),
            {
                "id": action["action_ref"]["object_id"],
                "plan": command.plan_id,
                "content": encoded(action).decode(),
            },
        )
        publication = str(uuid4())
        c.execute(
            text("INSERT INTO pcr.publications VALUES (:id,:completion,:plan,:attempt,:now)"),
            {
                "id": publication,
                "completion": claim.completion_id,
                "plan": command.plan_id,
                "attempt": claim.attempt_id,
                "now": generated,
            },
        )
        c.execute(
            text("INSERT INTO pcr.outbox VALUES (:id,:plan)"),
            {"id": publication, "plan": command.plan_id},
        )
        c.execute(
            text("""UPDATE pcr.heads SET version=:version,plan_id=:plan
            WHERE portfolio_run_id=:id"""),
            {
                "version": command.expected_base_version.plan_version + 1,
                "plan": command.plan_id,
                "id": command.state_ref.object_id,
            },
        )
        return command.plan_id

    def publication(self, transaction: object, completion_id: str) -> str | None:
        c = cast(Connection, transaction)
        row = (
            c.execute(
                text("""SELECT p.id,p.version FROM pcr.plans p JOIN pcr.publications pub
            ON pub.plan_id=p.id AND pub.completion_id=p.completion_id
            WHERE pub.completion_id=:id"""),
                {"id": completion_id},
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            return None
        self.read(c, {"object_id": row["id"], "version": str(row["version"])})
        return str(row["id"])

    def approval_input(
        self, transaction: object, ref: dict[str, Any], *, historical: bool = False
    ) -> dict[str, Any]:
        """Owner-verified Plan DAG and validity; this port grants no permission.

        Current consumers serialize against the PC&R head. Historical reads retain
        exact provenance without conferring today's eligibility or changing history.
        """
        c = cast(Connection, transaction)
        plan = self.read(c, ref)
        _, frozen = self._load(
            c, {"input_snapshot_ref": plan["input_snapshot_ref"]}, historical=historical
        )
        command = parse(frozen["command"])
        state = self.states.read(c, command.state_ref.model_dump())
        if not historical:
            if isinstance(command, ReplanningCommand):
                self.states.assert_planning_current(c, command.state_ref.model_dump())
            else:
                self.states.assert_current(c, command.state_ref.model_dump())
            head = self._head(c, command.state_ref.object_id)
            if head["plan_id"] != ref["object_id"] or str(head["version"]) != ref["version"]:
                raise PlanSuperseded(
                    "Approval requires current exact Plan version",
                    {"object_id": str(head["plan_id"]), "version": str(head["version"])},
                )
            self._time(c, command, frozen)
        result = {
            "plan": plan,
            "expires_at": frozen["candidate"]["expires_at"],
            "environment": state["environment"],
            "portfolio_mode": state["portfolio_mode"],
            "state_ref": state["state_ref"],
        }
        path = self.states.approval_path(c, command.state_ref.model_dump())
        if path is not None:
            result["approval_path"] = path
        return result

    def result(self, ref: dict[str, Any]) -> dict[str, Any]:
        with self.engine.begin() as c:
            return self.read(c, ref)

    def inspect(self, run_id: str) -> list[dict[str, Any]]:
        with self.engine.begin() as c:
            rows = c.execute(
                text("SELECT id,version FROM pcr.plans WHERE run_id=:id"), {"id": run_id}
            ).mappings()
            return [
                self.read(c, {"object_id": row["id"], "version": str(row["version"])})
                for row in rows
            ]
