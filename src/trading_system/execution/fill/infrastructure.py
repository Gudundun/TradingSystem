"""Positive facts/consumption. Fence the exact parent Run before any Policy locks."""

import hashlib
from datetime import UTC, date, datetime
from typing import Any, cast

from sqlalchemy import Connection, Engine, text

from trading_system.de.application import ExactRef
from trading_system.execution.contracts import AuthorizationReader, ExecutionPolicyReader
from trading_system.execution.fill_application import evaluate_fill
from trading_system.execution.fill_contracts import (
    DEFINITION,
    FillCommand,
    OpeningReader,
    ReplanningFillCommand,
)
from trading_system.execution.infrastructure import encoded
from trading_system.pcr.contracts import PlanSuperseded
from trading_system.platform.cas import IntegrityError
from trading_system.platform.secrets import SecretRedactor
from trading_system.portfolio.application import GuardedCorporateActionWrite
from trading_system.thesis.contracts import AssessmentRef
from trading_system.workflow.contracts import Claim, WorkflowConflict


def parse(value: dict[str, Any]) -> FillCommand:
    return (
        ReplanningFillCommand
        if value.get("contract_version") == "execution.target-opening-fill@2"
        else FillCommand
    ).model_validate_json(encoded(value))


def effect_identity(auth: dict[str, Any]) -> str:
    value = {k: auth[k] for k in ("plan_ref", "action_ref", "state_ref")}
    value["mode"] = {k: auth["mode"][k] for k in ("environment", "portfolio_mode")}
    return hashlib.sha256(encoded(value)).hexdigest()


def first_stale(c: Connection, auth: dict[str, Any]) -> str | None:
    """The existing immutable fact is the barrier, including pre-T15 history.

    Called under the same effect lock as Fill publication. Approval path and
    Envelope identity cannot bypass the Plan/Action/State/Mode effect identity.
    """
    identity = c.scalar(
        text("""SELECT r.id FROM execution.fill_results r
        JOIN execution.fill_inputs i ON i.id=r.id
        WHERE r.content->>'outcome'='REJECTED'
        AND COALESCE((r.content->>'stale_action')::boolean,false)=false
        AND r.content->'reasons' @> '["STALE_REQUIRES_REEVALUATION"]'::jsonb
        AND r.content->'reasons' <@ '["STALE_REQUIRES_REEVALUATION"]'::jsonb
        AND i.content->'authorization'->'plan_ref'=CAST(:plan AS jsonb)
        AND i.content->'authorization'->'action_ref'=CAST(:action AS jsonb)
        AND i.content->'authorization'->'state_ref'=CAST(:state AS jsonb)
        AND i.content->'authorization'->'mode'->>'environment'=:env
        AND i.content->'authorization'->'mode'->>'portfolio_mode'=:mode
        ORDER BY r.published_at,r.id LIMIT 1"""),
        {
            "plan": encoded(auth["plan_ref"]).decode(),
            "action": encoded(auth["action_ref"]).decode(),
            "state": encoded(auth["state_ref"]).decode(),
            "env": auth["mode"]["environment"],
            "mode": auth["mode"]["portfolio_mode"],
        },
    )
    return None if identity is None else str(identity)


class FillStore:
    environment = "TEST"
    definition = DEFINITION

    def __init__(
        self,
        engine: Engine,
        environment: str,
        approvals: AuthorizationReader,
        openings: OpeningReader,
        policies: ExecutionPolicyReader,
        redactor: SecretRedactor,
        *,
        corporate_actions: GuardedCorporateActionWrite | None = None,
    ) -> None:
        if environment != "TEST":
            raise ValueError("Target opening Fill requires TEST")
        with engine.connect() as c:
            if c.execute(text("SELECT current_database(),current_user")).one() != (
                "ai_investment_test",
                "ts_test",
            ):
                raise ValueError("Fill database identity mismatch")
        self.engine, self.approvals, self.openings = engine, approvals, openings
        self.policies, self.redactor = policies, redactor
        self.corporate_actions = corporate_actions

    def _now(self, c: Connection) -> datetime:
        return cast(datetime, c.scalar(text("SELECT clock_timestamp()"))).astimezone(UTC)

    def _resolve(
        self,
        c: Connection,
        command: FillCommand,
        *,
        historical: bool = False,
        admission: bool = False,
    ) -> dict[str, Any]:
        self.approvals.fence(
            c,
            command.expected.state_ref.model_dump(),
            decision_ref=command.decision_ref.model_dump(),
        )
        policy = self.policies.read_execution(
            c, command.execution_policy_ref.model_dump(), historical=historical, admission=admission
        )
        decision = self.approvals.read_in(c, command.decision_ref.object_id)
        auth = decision["authorization"]
        if (
            command.decision_ref.version != "1"
            or auth is None
            or command.authorization_ref.model_dump() != auth["authorization_ref"]
            or command.expected.model_dump()
            != {k: auth[k] for k in type(command.expected).model_fields}
        ):
            raise ValueError("Exact Authorization/Plan/Action/State/Policy/Mode required")
        if auth["mode"]["environment"] != "TEST" or auth["mode"]["portfolio_mode"] != "SHADOW":
            raise ValueError("Only TEST SHADOW authorization may be consumed")
        if (
            auth["contract_version"] == "approval.replanning-opening-authorization@3"
        ) != isinstance(command, ReplanningFillCommand):
            raise ValueError("Explicit matching Execution/Authorization versions required")
        opening = self.openings.read_opening(c, command.opening_ref.model_dump())
        # The observed instrument/rule must be the exact Plan market basis, not
        # an unrelated synthetic record with the same symbol.
        return {
            "command": command.model_dump(mode="json"),
            "authorization": auth,
            "policy": policy,
            "opening": opening,
        }

    def freeze(self, transaction: object, inputs: dict[str, Any]) -> dict[str, Any]:
        c = cast(Connection, transaction)
        command = parse(inputs)
        frozen = self._resolve(c, command, admission=True)
        c.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:id,18))"),
            {"id": command.execution_id},
        )
        if c.scalar(
            text("SELECT id FROM execution.fill_inputs WHERE id=:id"), {"id": command.execution_id}
        ):
            raise WorkflowConflict("Fill request identity already admitted")
        raw = encoded(frozen)
        if self.redactor.redact(raw.decode()) != raw.decode():
            raise ValueError("Secret material refused")
        c.execute(
            text("INSERT INTO execution.fill_inputs VALUES (:id,CAST(:v AS jsonb),:hash)"),
            {
                "id": command.execution_id,
                "v": raw.decode(),
                "hash": hashlib.sha256(raw).hexdigest(),
            },
        )
        return {"fill_request_ref": {"object_id": command.execution_id, "version": "1"}}

    def _load(
        self, c: Connection, inputs: dict[str, Any], *, historical: bool = False
    ) -> dict[str, Any]:
        if set(inputs) != {"fill_request_ref"} or inputs["fill_request_ref"].get("version") != "1":
            raise ValueError("Exact Fill request required")
        row = (
            c.execute(
                text("SELECT * FROM execution.fill_inputs WHERE id=:id"),
                {"id": inputs["fill_request_ref"]["object_id"]},
            )
            .mappings()
            .one()
        )
        frozen = cast(dict[str, Any], row["content"])
        command = parse(frozen["command"])
        if (
            command.execution_id != row["id"]
            or hashlib.sha256(encoded(frozen)).hexdigest() != row["content_hash"]
            or encoded(self._resolve(c, command, historical=historical)) != encoded(frozen)
        ):
            raise IntegrityError("Frozen Fill input/source mismatch")
        return frozen

    def validate(self, transaction: object, inputs: dict[str, Any]) -> None:
        c = cast(Connection, transaction)
        identity = inputs.get("fill_request_ref", {}).get("object_id")
        old = c.scalar(text("SELECT id FROM execution.fill_results WHERE id=:id"), {"id": identity})
        self._load(c, inputs, historical=old is not None)
        if old is not None:
            self.read_in(c, str(old))

    def publish(self, transaction: object, inputs: dict[str, Any], claim: Claim, now: Any) -> str:
        c = cast(Connection, transaction)
        old = self.publication(c, claim.completion_id)
        identity = inputs["fill_request_ref"]["object_id"]
        if old is not None:
            if old != identity:
                raise IntegrityError("Completion identity mismatch")
            return old
        for table in ("fill_results", "fills", "fill_outbox"):
            c.execute(text(f"LOCK TABLE execution.{table} IN ROW EXCLUSIVE MODE"))
        frozen = self._load(c, inputs)
        command = parse(frozen["command"])
        auth = frozen["authorization"]
        effect = effect_identity(auth)
        c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:id,19))"), {"id": effect})
        consumed = c.scalar(
            text("SELECT id FROM execution.fills WHERE action_identity=:id"), {"id": effect}
        )
        current = False
        stale_base = False
        stale_base_ref = None
        try:
            self.approvals.authorize(
                c, command.decision_ref.object_id, command.expected.model_dump()
            )
            current = True
        except PlanSuperseded as exc:
            stale_base = True
            stale_base_ref = exc.current_plan_ref
        except IntegrityError:
            raise
        except ValueError:
            pass
        actual = self._now(c)  # after every relevant lock/current-authority check
        stale_action = first_stale(c, auth) is not None
        result = evaluate_fill(
            frozen, actual, current, consumed, stale_base=stale_base, stale_action=stale_action
        )
        if self.corporate_actions is not None and result["fill"] is not None:
            fill = result["fill"]
            self.corporate_actions.check(
                c,
                stage="FILL",
                portfolio_run_id=command.expected.state_ref.object_id,
                instrument_ref=ExactRef.model_validate(fill["instrument_ref"]),
                calendar_ref=ExactRef.model_validate(fill["calendar_ref"]),
                target=date.fromisoformat(auth["target_opening"]["trade_date"]),
            )
            # The instrument fence can wait past the exclusive authorization window.
            actual = self._now(c)
            result = evaluate_fill(
                frozen, actual, current, consumed, stale_base=stale_base, stale_action=stale_action
            )
        if stale_base or stale_action:
            result.update(stale_base=stale_base, stale_action=stale_action)
        if stale_base_ref is not None:
            result["stale_base_ref"] = stale_base_ref
        result.update(
            execution_ref={"object_id": identity, "version": "1"},
            completion_id=claim.completion_id,
            current_authorization_check=current,
            workflow_run_id=claim.run_id,
            request_id=claim.request_id,
            attempt_id=claim.attempt_id,
        )
        c.execute(
            text("""INSERT INTO execution.fill_results VALUES
            (:id,CAST(:v AS jsonb),:completion,:request,:run,:attempt,:now)"""),
            {
                "id": identity,
                "v": encoded(result).decode(),
                "completion": claim.completion_id,
                "request": claim.request_id,
                "run": claim.run_id,
                "attempt": claim.attempt_id,
                "now": actual,
            },
        )
        if result["fill"] is not None:
            c.execute(
                text("INSERT INTO execution.fills VALUES (:id,:auth,:effect,CAST(:v AS jsonb))"),
                {
                    "id": identity,
                    "auth": auth["authorization_ref"]["object_id"],
                    "effect": effect,
                    "v": encoded(result["fill"]).decode(),
                },
            )
        c.execute(
            text("INSERT INTO execution.fill_outbox VALUES (:id,:result)"),
            {"id": claim.completion_id, "result": identity},
        )
        if result["execution_success"]:
            final = evaluate_fill(frozen, self._now(c), current, consumed)
            if not final["execution_success"]:
                raise ValueError("Fill publication crossed its actual validity/freshness boundary")
        return str(identity)

    def read_in(self, c: Connection, identity: str) -> dict[str, Any]:
        row = (
            c.execute(text("SELECT * FROM execution.fill_results WHERE id=:id"), {"id": identity})
            .mappings()
            .one()
        )
        frozen = self._load(
            c, {"fill_request_ref": {"object_id": identity, "version": "1"}}, historical=True
        )
        stored = row["content"]
        expected = evaluate_fill(
            frozen,
            row["published_at"],
            stored["current_authorization_check"],
            stored["already_filled_ref"],
            stale_base=stored.get("stale_base", False),
            stale_action=stored.get("stale_action", False),
        )
        if "stale_base" in stored or "stale_action" in stored:
            expected.update(stale_base=stored["stale_base"], stale_action=stored["stale_action"])
        if stored.get("stale_base", False):
            ref = stored["stale_base_ref"]
            if set(ref) != {"object_id", "version"} or int(ref["version"]) <= int(
                frozen["authorization"]["plan_ref"]["version"]
            ):
                raise IntegrityError("Superseding Plan reference mismatch")
            expected["stale_base_ref"] = ref
        expected.update(
            execution_ref={"object_id": identity, "version": "1"},
            completion_id=row["completion_id"],
            current_authorization_check=stored["current_authorization_check"],
            workflow_run_id=row["run_id"],
            request_id=row["request_id"],
            attempt_id=row["attempt_id"],
        )
        receipt = (
            c.execute(
                text("""SELECT q.specification,q.run_id,a.request_id,o.result_id
            FROM workflow.requests q JOIN workflow.attempts a ON a.id=:attempt
            JOIN execution.fill_outbox o ON o.id=q.completion_id
            WHERE q.id=:request AND q.completion_id=:completion"""),
                {
                    "attempt": row["attempt_id"],
                    "request": row["request_id"],
                    "completion": row["completion_id"],
                },
            )
            .mappings()
            .one()
        )
        fill_row = (
            c.execute(text("SELECT * FROM execution.fills WHERE id=:id"), {"id": identity})
            .mappings()
            .one_or_none()
        )
        fill = None if fill_row is None else fill_row["content"]
        if fill_row is not None and (
            fill_row["authorization_id"]
            != frozen["authorization"]["authorization_ref"]["object_id"]
            or fill_row["action_identity"] != effect_identity(frozen["authorization"])
        ):
            raise IntegrityError("Fill authorization consumption metadata mismatch")
        if (
            expected != stored
            or fill != expected["fill"]
            or receipt["run_id"] != row["run_id"]
            or receipt["request_id"] != row["request_id"]
            or receipt["result_id"] != identity
            or receipt["specification"]["definition"] != DEFINITION
            or receipt["specification"]["inputs"]
            != {"fill_request_ref": {"object_id": identity, "version": "1"}}
            or receipt["specification"]["admission_specification"]["inputs"] != frozen["command"]
        ):
            raise IntegrityError("Fill fact/publication/recovery mismatch")
        return expected

    def publication(self, transaction: object, completion_id: str) -> str | None:
        c = cast(Connection, transaction)
        identity = c.scalar(
            text("SELECT id FROM execution.fill_results WHERE completion_id=:id"),
            {"id": completion_id},
        )
        if identity is not None:
            self.read_in(c, str(identity))
        return None if identity is None else str(identity)

    def result(self, identity: str) -> dict[str, Any]:
        with self.engine.begin() as c:
            return self.read_in(c, identity)

    def read_fill(
        self, transaction: object, ref: dict[str, Any], *, portfolio_run_id: str | None = None
    ) -> dict[str, Any]:
        """Owner-authenticated historical Fill for Portfolio, independent of current eligibility.

        Reuse the full frozen-source/publication/consumption reconciliation. A
        refusal result is an Execution fact but cannot be booked as a Fill.
        This read grants neither a new execution right nor a PortfolioRun binding.
        """
        exact = AssessmentRef.model_validate(ref)
        if portfolio_run_id is not None:
            stored = cast(Connection, transaction).scalar(
                text("SELECT content FROM execution.fill_results WHERE id=:id"),
                {"id": exact.object_id},
            )
            fill = None if stored is None else stored["fill"]
            if fill is None:
                raise ValueError("Exact published Fill with confirmed cost facts required")
            if fill["state_ref"]["object_id"] != portfolio_run_id:
                raise ValueError("Fill belongs to another Run; source fence refused")
        result = self.read_in(cast(Connection, transaction), exact.object_id)
        if (
            result["execution_ref"] != exact.model_dump()
            or result["outcome"] != "FILLED"
            or result["fill_count"] != 1
            or result["fill"] is None
            or not result["fill"]["costs"]["is_fill_cost_fact"]
        ):
            raise ValueError("Exact published Fill with confirmed cost facts required")
        return result

    def reevaluation_source(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        c = cast(Connection, transaction)
        if set(ref) != {"object_id", "version"} or ref["version"] != "1":
            raise ValueError("Exact execution result required")
        result = self.read_in(c, ref["object_id"])
        frozen = self._load(c, {"fill_request_ref": ref}, historical=True)
        canonical = first_stale(c, frozen["authorization"])
        if canonical != ref["object_id"]:
            raise ValueError("Only the first durable stale Action fact may trigger reevaluation")
        return {"execution": result, "authorization": frozen["authorization"]}

    def read_event(self, transaction: object, event_id: str) -> dict[str, Any]:
        """Authenticate one immutable successful Fill publication, never an inferred result."""
        c = cast(Connection, transaction)
        identity = c.scalar(
            text("SELECT result_id FROM execution.fill_outbox WHERE id=:id"), {"id": event_id}
        )
        if identity is None:
            raise ValueError("Unknown exact Execution Fill event")
        ref = {"object_id": str(identity), "version": "1"}
        result = self.read_fill(c, ref)
        if result["completion_id"] != event_id:
            raise IntegrityError("Fill event/publication identity mismatch")
        return {"event_id": event_id, "execution_ref": ref, "fill_result": result}

    def operational(self, transaction: object, identity: str) -> dict[str, Any]:
        """Synchronous TEST effect inventory; never infer no exposure from an error.

        Positive fills are conservatively counted regardless of eligibility.
        Portfolio alone reconciles this inventory with its immutable receipts.
        No re-authorization or recursive current-policy evaluation occurs here.
        """
        c = cast(Connection, transaction)
        rows = list(
            c.execute(
                text("""SELECT f.id,f.authorization_id,f.content,r.content AS result
            FROM execution.fills f JOIN execution.fill_results r ON r.id=f.id
            JOIN execution.fill_outbox o ON o.result_id=r.id AND o.id=r.completion_id
            WHERE f.content->'state_ref'->>'object_id'=:id"""),
                {"id": identity},
            ).mappings()
        )
        total = c.scalar(
            text(
                "SELECT count(*) FROM execution.fills WHERE content->'state_ref'->>'object_id'=:id"
            ),
            {"id": identity},
        )
        if total != len(rows):
            raise IntegrityError("Incomplete operational Fill publication")
        fills, consumed = [], set()
        for row in rows:
            if row["content"] != row["result"]["fill"] or row["result"]["outcome"] != "FILLED":
                raise IntegrityError("Operational confirmed effect inventory mismatch")
            fills.append(row["result"])
            consumed.add(row["authorization_id"])
        grants = self.approvals.operational_grants(c, identity)
        now = self._now(c)
        pending = [
            a["authorization_ref"]
            for a in grants
            if a["authorization_ref"]["object_id"] not in consumed
            and datetime.fromisoformat(a["expires_at"]) > now
        ]
        return {"status": "KNOWN", "fills": fills, "pending_authorizations": pending}
