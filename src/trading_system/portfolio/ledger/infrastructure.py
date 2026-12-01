"""Portfolio-only TEST authority on T02's atomic publication/recovery boundary."""

import hashlib
import json
from datetime import UTC, datetime
from typing import Any, Protocol, cast
from uuid import uuid4

from sqlalchemy import Connection, Engine, text

from trading_system.de.application import ExactRef
from trading_system.execution.contracts import FillFactReader
from trading_system.platform.cas import IntegrityError
from trading_system.platform.fill_delivery_hold import (
    fill_delivery_is_held,
    has_fill_delivery_holds,
)
from trading_system.platform.secrets import SecretRedactor
from trading_system.portfolio.accounting import settlement
from trading_system.portfolio.accounting_contracts import (
    DEFINITION,
    AccountingCommand,
    PortfolioStateRef,
)
from trading_system.portfolio.application import rebuild_genesis
from trading_system.portfolio.contracts import GenesisFact
from trading_system.portfolio.corporate_action.infrastructure import (
    CorporateActionBlocked,
    GuardedCorporateActionWrite,
    market_session,
)
from trading_system.portfolio.projection import (
    canonical_postings,
    instant,
    posting_components,
    rebuild,
    replacements,
)
from trading_system.thesis.contracts import AssessmentRef
from trading_system.workflow.contracts import Claim, WorkflowConflict


class CalendarReader(Protocol):
    def read_calendar(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...


class GenesisReader(Protocol):
    def read_genesis(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...


class RunUsageReader(Protocol):
    def assert_unused(self, transaction: object, identity: str) -> None: ...


def encoded(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def digest(value: Any) -> str:
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def checked(row: Any) -> dict[str, Any]:
    content = cast(dict[str, Any], row["content"])
    if digest(content) != row["content_hash"]:
        raise IntegrityError("Portfolio immutable content hash mismatch")
    return content


def has_run(c: Connection, identity: str) -> bool:
    # Legacy readers also operate during historical migration shield tests.
    if c.scalar(text("SELECT to_regclass('portfolio.accounting_runs')")) is None:
        return False
    return (
        c.scalar(text("SELECT id FROM portfolio.accounting_runs WHERE id=:id"), {"id": identity})
        is not None
    )


def _run(c: Connection, identity: str) -> dict[str, Any]:
    row = (
        c.execute(text("SELECT * FROM portfolio.accounting_runs WHERE id=:id"), {"id": identity})
        .mappings()
        .one()
    )
    run = checked(row)
    if run["portfolio_run_id"] != row["id"] or run["command_id"] != row["command_id"]:
        raise IntegrityError("Portfolio Run identity mismatch")
    frozen = checked(
        c.execute(
            text("SELECT * FROM portfolio.accounting_inputs WHERE id=:id"),
            {"id": row["command_id"]},
        )
        .mappings()
        .one()
    )
    if (
        any(
            run[k] != frozen["command"][k]
            for k in (
                "portfolio_run_id",
                "command_id",
                "approval_path",
                "accounting_policy",
                "settlement_policy",
            )
        )
        or run["genesis_state"] != frozen["genesis_state"]
    ):
        raise IntegrityError("Portfolio Run differs from original enrollment")
    return run


def _events(c: Connection, identity: str, version: int | None = None) -> list[dict[str, Any]]:
    rows = c.execute(
        text("""SELECT * FROM portfolio.accounting_events
        WHERE run_id=:id AND (CAST(:version AS integer) IS NULL OR sequence<=:version)
        ORDER BY sequence"""),
        {"id": identity, "version": version},
    ).mappings()
    events = []
    for row in rows:
        event = checked(row)
        if (
            event["id"] != row["id"]
            or event["run_id"] != row["run_id"]
            or event["sequence"] != row["sequence"]
            or event["command_id"] != row["command_id"]
            or instant(event["recorded_at"]) != row["recorded_at"]
        ):
            raise IntegrityError("Portfolio Ledger identity mismatch")
        receipt = (
            c.execute(
                text("""SELECT p.*, o.command_id AS outbox_command,
            q.specification, q.run_id AS workflow_identity, a.request_id AS attempt_request,
            q.completion_id AS workflow_completion
            FROM portfolio.accounting_publications p
            JOIN portfolio.accounting_outbox o ON o.id=p.completion_id
            JOIN workflow.requests q ON q.id=p.request_id
            JOIN workflow.attempts a ON a.id=p.attempt_id WHERE p.id=:id"""),
                {"id": row["command_id"]},
            )
            .mappings()
            .one()
        )
        frozen = checked(
            c.execute(
                text("SELECT * FROM portfolio.accounting_inputs WHERE id=:id"),
                {"id": row["command_id"]},
            )
            .mappings()
            .one()
        )
        specification = receipt["specification"]
        if (
            receipt["outbox_command"] != event["command_id"]
            or receipt["event_id"] != event["id"]
            or receipt["run_id"] != identity
            or receipt["version"] != event["sequence"]
            or receipt["workflow_identity"] != receipt["workflow_run_id"]
            or receipt["attempt_request"] != receipt["request_id"]
            or specification["definition"] != DEFINITION
            or specification["inputs"]
            != {"accounting_ref": {"object_id": event["command_id"], "version": "1"}}
            or specification["admission_specification"]["inputs"] != frozen["command"]
            or receipt["completion_id"] != event["completion_id"]
            or receipt["workflow_completion"] != event["completion_id"]
            or receipt["published_at"] != row["recorded_at"]
        ):
            raise IntegrityError("Portfolio publication/provenance mismatch")
        if event["kind"] == "FILL":
            fill_receipt = (
                c.execute(
                    text("SELECT * FROM portfolio.accounting_receipts WHERE fill_id=:id"),
                    {"id": event["fill_ref"]["object_id"]},
                )
                .mappings()
                .one()
            )
            if (
                fill_receipt["run_id"] != identity
                or fill_receipt["event_id"] != event["id"]
                or fill_receipt["fill_version"] != event["fill_ref"]["version"]
                or frozen["fill_result"]["fill"] != event["fill"]
                or frozen["calendar"] != event["calendar"]
                or frozen["command"]["fill_ref"] != event["fill_ref"]
                or frozen["fill_result"]["execution_ref"] != event["fill_ref"]
                or event["postings"] != posting_components(event["fill"], event["posting"])
            ):
                raise IntegrityError("Fill unique ownership/frozen input mismatch")
            if event["settlement"] != settlement(event["fill"], event["calendar"]):
                raise IntegrityError("Original SettlementPolicy projection mismatch")
        events.append(event)
    return events


def read_state(c: Connection, ref: dict[str, Any]) -> dict[str, Any]:
    exact = PortfolioStateRef.model_validate(ref)
    run = _run(c, exact.object_id)
    events = _events(c, exact.object_id, exact.version)
    if len(events) != exact.version + 1:
        raise IntegrityError("Missing exact PortfolioState version")
    projected = rebuild(run, events)
    if exact.version == 0:
        # New Run's formal Genesis uses the original closed consumer DTO shape.
        fact = GenesisFact.model_validate_json(encoded(events[0]["genesis"]))
        projected = rebuild_genesis(exact.object_id, "TEST", (fact,)).model_dump(mode="json")
    row = (
        c.execute(
            text("SELECT * FROM portfolio.accounting_states WHERE run_id=:id AND version=:v"),
            {"id": exact.object_id, "v": exact.version},
        )
        .mappings()
        .one()
    )
    if checked(row) != projected or row["event_id"] != events[-1]["id"]:
        raise IntegrityError("PortfolioState differs from original Ledger/Policy rebuild")
    return projected


def current(
    c: Connection, ref: dict[str, Any], path: str | None = None, *, planning: bool = False
) -> None:
    exact = PortfolioStateRef.model_validate(ref)
    c.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:id,23))"), {"id": exact.object_id}
    )
    if not has_run(c, exact.object_id):
        return  # legacy V0 remains historical behavior; never T16-bookable
    run = _run(c, exact.object_id)
    version = c.scalar(
        text("SELECT version FROM portfolio.accounting_heads WHERE run_id=:id FOR UPDATE"),
        {"id": exact.object_id},
    )
    latest = c.scalar(
        text("SELECT max(sequence) FROM portfolio.accounting_events WHERE run_id=:id"),
        {"id": exact.object_id},
    )
    if version != latest:
        raise IntegrityError("CurrentState head does not identify latest immutable Ledger version")
    read_state(c, exact.model_dump())
    if version != exact.version or (exact.version != 0 and not planning):
        raise WorkflowConflict(
            "Current PortfolioState advanced; downstream nonzero trading unsupported"
        )
    if path is not None and path != run["approval_path"]:
        raise ValueError("Authorization path does not match immutable PortfolioRun path")


class AccountingStore:
    definition = DEFINITION
    environment = "TEST"

    def __init__(
        self,
        engine: Engine,
        environment: str,
        fills: FillFactReader,
        calendars: CalendarReader,
        redactor: SecretRedactor,
        genesis: GenesisReader,
        plans: RunUsageReader,
        *,
        corporate_actions: GuardedCorporateActionWrite | None = None,
    ) -> None:
        if environment != "TEST":
            raise ValueError("Accounting implementation is SYNTHETIC TEST only")
        with engine.connect() as c:
            if c.execute(text("SELECT current_database(),current_user")).one() != (
                "ai_investment_test",
                "ts_test",
            ):
                raise ValueError("Accounting database identity mismatch")
        self.engine, self.fills, self.calendars, self.redactor = engine, fills, calendars, redactor
        self.genesis, self.plans = genesis, plans
        self.corporate_actions = corporate_actions

    def _now(self, c: Connection) -> datetime:
        return cast(datetime, c.scalar(text("SELECT clock_timestamp()"))).astimezone(UTC)

    def _resolve(self, c: Connection, command: AccountingCommand) -> dict[str, Any]:
        # Match PC&R/Approval/Execution: Run fence precedes all source Policy reads.
        c.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:id,23))"),
            {"id": command.portfolio_run_id},
        )
        result: dict[str, Any] = {
            "command": command.model_dump(mode="json"),
            "fill_result": None,
            "calendar": None,
        }
        if command.kind == "OPEN":
            if (
                command.expected_version != -1
                or command.fill_ref is not None
                or command.target_event_id is not None
            ):
                raise ValueError("OPEN requires new Run and no Fill/Correction target")
            result["genesis_state"] = self.genesis.read_genesis(
                c, {"object_id": command.portfolio_run_id, "version": 0}
            )
            result["genesis"] = c.scalar(
                text("SELECT content FROM portfolio.ledger WHERE id=:id"),
                {"id": result["genesis_state"]["ledger_event_ids"][0]},
            )
            return result
        if command.expected_version < 0:
            raise ValueError("Exact nonnegative expected State version required")
        run = _run(c, command.portfolio_run_id)
        for field in ("approval_path", "accounting_policy", "settlement_policy"):
            if command.model_dump()[field] != run[field]:
                raise ValueError("Immutable PortfolioRun/Policy/path mismatch")
        if command.kind == "BOOK_FILL":
            if command.fill_ref is None or command.target_event_id is not None:
                raise ValueError("BOOK_FILL requires exact Fill only")
            result["fill_result"] = self.fills.read_fill(
                c, command.fill_ref.model_dump(), portfolio_run_id=command.portfolio_run_id
            )
            fill = result["fill_result"]["fill"]
            if fill["state_ref"]["object_id"] != command.portfolio_run_id or fill["mode"] != {
                "environment": "TEST",
                "portfolio_mode": "SHADOW",
                "approval_path": command.approval_path,
            }:
                raise ValueError("Fill belongs to another Run/path/mode; legacy migration refused")
            if (
                fill["authorization_ref"]["version"] == "3"
                and fill["state_ref"]["version"] != command.expected_version
            ):
                raise ValueError("Fill base State does not match exact accounting expected version")
            result["calendar"] = self.calendars.read_calendar(c, fill["calendar_ref"])
            settlement(fill, result["calendar"])
        elif command.fill_ref is not None or command.target_event_id is None:
            raise ValueError("CORRECT requires original Posting; caller amounts forbidden")
        return result

    def freeze(self, transaction: object, inputs: dict[str, Any]) -> dict[str, Any]:
        c = cast(Connection, transaction)
        command = AccountingCommand.model_validate(inputs)
        frozen = self._resolve(c, command)
        if self.redactor.redact(encoded(frozen)) != encoded(frozen):
            raise ValueError("Secret material refused")
        c.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:id,22))"),
            {"id": command.command_id},
        )
        if c.scalar(
            text("SELECT id FROM portfolio.accounting_inputs WHERE id=:id"),
            {"id": command.command_id},
        ):
            raise WorkflowConflict("Accounting command already admitted under another key")
        c.execute(
            text("INSERT INTO portfolio.accounting_inputs VALUES (:id,CAST(:v AS jsonb),:h)"),
            {"id": command.command_id, "v": encoded(frozen), "h": digest(frozen)},
        )
        return {"accounting_ref": {"object_id": command.command_id, "version": "1"}}

    def _load(
        self, c: Connection, inputs: dict[str, Any], *, published: bool = False
    ) -> dict[str, Any]:
        if set(inputs) != {"accounting_ref"}:
            raise ValueError("Exact Owner accounting reference required")
        ref = inputs["accounting_ref"]
        if set(ref) != {"object_id", "version"} or ref["version"] != "1":
            raise ValueError("Exact accounting reference required")
        row = (
            c.execute(
                text("SELECT * FROM portfolio.accounting_inputs WHERE id=:id"),
                {"id": ref["object_id"]},
            )
            .mappings()
            .one()
        )
        frozen = checked(row)
        command = AccountingCommand.model_validate_json(encoded(frozen["command"]))
        if command.command_id != row["id"] or (
            not published and self._resolve(c, command) != frozen
        ):
            raise IntegrityError("Accounting frozen Owner sources mismatch")
        return frozen

    def validate(self, transaction: object, inputs: dict[str, Any]) -> None:
        c = cast(Connection, transaction)
        frozen = self._load(c, inputs, published=True)
        identity = frozen["command"]["command_id"]
        if c.scalar(
            text("SELECT id FROM portfolio.accounting_publications WHERE id=:id"), {"id": identity}
        ):
            self.result_in(c, identity)
        else:
            self._load(c, inputs)  # No committed authority: re-authenticate Owner sources.

    def publication(self, transaction: object, completion_id: str) -> str | None:
        c = cast(Connection, transaction)
        identity = c.scalar(
            text("SELECT id FROM portfolio.accounting_publications WHERE completion_id=:id"),
            {"id": completion_id},
        )
        if identity is not None:
            self.result_in(c, str(identity))
        return None if identity is None else str(identity)

    def publish(self, transaction: object, inputs: dict[str, Any], claim: Claim, now: Any) -> str:
        c = cast(Connection, transaction)
        old = self.publication(c, claim.completion_id)
        if old is not None:
            return old
        frozen = self._load(c, inputs)
        cmd = AccountingCommand.model_validate_json(encoded(frozen["command"]))
        c.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:id,23))"),
            {"id": cmd.portfolio_run_id},
        )
        if cmd.kind == "OPEN":
            if has_run(c, cmd.portfolio_run_id):
                raise WorkflowConflict(
                    "PortfolioRun identity already exists; legacy upgrade refused"
                )
            self.plans.assert_unused(c, cmd.portfolio_run_id)
            run = {
                k: frozen["command"][k]
                for k in (
                    "portfolio_run_id",
                    "approval_path",
                    "accounting_policy",
                    "settlement_policy",
                    "command_id",
                )
            }
            run.update(environment="TEST", portfolio_mode="SHADOW")
            run["genesis_state"] = frozen["genesis_state"]
            c.execute(
                text(
                    "INSERT INTO portfolio.accounting_runs VALUES (:id,:cmd,CAST(:v AS jsonb),:h)"
                ),
                {
                    "id": cmd.portfolio_run_id,
                    "cmd": cmd.command_id,
                    "v": encoded(run),
                    "h": digest(run),
                },
            )
            version = -1
            events: list[dict[str, Any]] = []
        else:
            run = _run(c, cmd.portfolio_run_id)
            version = c.scalar(
                text("SELECT version FROM portfolio.accounting_heads WHERE run_id=:id FOR UPDATE"),
                {"id": cmd.portfolio_run_id},
            )
            assert isinstance(version, int)
            read_state(c, {"object_id": cmd.portfolio_run_id, "version": version})
            events = _events(c, cmd.portfolio_run_id)
        duplicate = None
        if cmd.fill_ref is not None:
            c.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:id,24))"),
                {"id": cmd.fill_ref.object_id},
            )
            duplicate = (
                c.execute(
                    text("""SELECT r.*,e.sequence FROM portfolio.accounting_receipts r
                JOIN portfolio.accounting_events e ON e.id=r.event_id WHERE fill_id=:id"""),
                    {"id": cmd.fill_ref.object_id},
                )
                .mappings()
                .one_or_none()
            )
            if duplicate is not None and duplicate["run_id"] != cmd.portfolio_run_id:
                raise WorkflowConflict("Fill already has another unique PortfolioRun owner")
            if self.corporate_actions is not None and not has_fill_delivery_holds(c):
                raise IntegrityError("Required SYNTHETIC TEST Fill hold schema is missing")
            if duplicate is None and fill_delivery_is_held(c, cmd.fill_ref.object_id):
                raise CorporateActionBlocked("UNKNOWN", "BOOK_FILL")
            if (
                duplicate is not None
                and self.corporate_actions is not None
                and self.reconcile_fill(c, cmd.model_dump(mode="json")) is None
            ):
                raise IntegrityError("Duplicate Fill has no verified original BOOK_FILL receipt")
        generated = self._now(c)
        if duplicate is None:
            if version != cmd.expected_version:
                raise WorkflowConflict("CurrentState CAS expected version conflict")
            event: dict[str, Any] = {
                "id": str(uuid4()),
                "run_id": cmd.portfolio_run_id,
                "sequence": version + 1,
                "command_id": cmd.command_id,
                "completion_id": claim.completion_id,
                "recorded_at": generated.isoformat(),
                "effective_at": generated.isoformat(),
                "corrections": [],
            }
            if cmd.kind == "OPEN":
                fact = GenesisFact.model_validate_json(encoded(frozen["genesis"]))
                # This is an index/enrollment envelope for the original opening
                # authority, not a second economic cash posting or new cash ID.
                event["id"] = fact.ledger_event_id
                event["effective_at"] = fact.recorded_at.isoformat()
                event.update(
                    kind="OPENING_CASH",
                    cash_delta="1000000.00",
                    genesis=fact.model_dump(mode="json"),
                )
                state = rebuild_genesis(cmd.portfolio_run_id, "TEST", (fact,)).model_dump(
                    mode="json"
                )
            elif cmd.kind == "BOOK_FILL":
                fill = frozen["fill_result"]["fill"]
                event.update(
                    kind="FILL",
                    fill_ref=cmd.fill_ref.model_dump() if cmd.fill_ref else None,
                    fill=fill,
                    calendar=frozen["calendar"],
                    settlement=settlement(fill, frozen["calendar"]),
                    effective_at=fill["market_at"],
                )
                if instant(fill["published_at"]) > generated:
                    raise ValueError(
                        "Fill not yet actually published at accounting observation time"
                    )
                event["posting"] = canonical_postings(events + [event])[event["id"]]
                event["postings"] = posting_components(fill, event["posting"])
                event["corrections"] = replacements(events + [event])
                if self.corporate_actions is not None:
                    self.corporate_actions.check(
                        c,
                        stage="BOOK_FILL",
                        portfolio_run_id=cmd.portfolio_run_id,
                        instrument_ref=ExactRef.model_validate(fill["instrument_ref"]),
                        calendar_ref=ExactRef.model_validate(fill["calendar_ref"]),
                        target=market_session(fill["market_at"]),
                        new_ledger_event=event,
                    )
                    generated = self._now(c)
                    event["recorded_at"] = generated.isoformat()
                state = rebuild(run, events + [event])
            else:
                event.update(kind="CORRECTION", target_event_id=cmd.target_event_id)
                event["corrections"] = replacements(events, cmd.target_event_id)
                if not event["corrections"]:
                    raise ValueError("Original Posting already canonical; no adjustment required")
                event["effective_at"] = next(
                    e["effective_at"] for e in events if e["id"] == cmd.target_event_id
                )
                state = rebuild(run, events + [event])
            c.execute(
                text(
                    """INSERT INTO portfolio.accounting_events
                    VALUES (:id,:run,:seq,:cmd,CAST(:v AS jsonb),:h,:now)"""
                ),
                {
                    "id": event["id"],
                    "run": cmd.portfolio_run_id,
                    "seq": version + 1,
                    "cmd": cmd.command_id,
                    "v": encoded(event),
                    "h": digest(event),
                    "now": generated,
                },
            )
            c.execute(
                text(
                    """INSERT INTO portfolio.accounting_states
                    VALUES (:run,:seq,:event,CAST(:v AS jsonb),:h)"""
                ),
                {
                    "run": cmd.portfolio_run_id,
                    "seq": version + 1,
                    "event": event["id"],
                    "v": encoded(state),
                    "h": digest(state),
                },
            )
            if cmd.kind == "OPEN":
                c.execute(
                    text("INSERT INTO portfolio.accounting_heads VALUES (:id,0)"),
                    {"id": cmd.portfolio_run_id},
                )
            else:
                changed = c.execute(
                    text(
                        """UPDATE portfolio.accounting_heads SET version=:new
                        WHERE run_id=:id AND version=:old"""
                    ),
                    {"new": version + 1, "id": cmd.portfolio_run_id, "old": version},
                ).rowcount
                if changed != 1:
                    raise WorkflowConflict("CurrentState CAS lost")
            if cmd.fill_ref is not None:
                c.execute(
                    text(
                        "INSERT INTO portfolio.accounting_receipts VALUES (:fill,'1',:run,:event)"
                    ),
                    {
                        "fill": cmd.fill_ref.object_id,
                        "run": cmd.portfolio_run_id,
                        "event": event["id"],
                    },
                )
            event_id, result_version = event["id"], version + 1
        else:
            event_id, result_version = duplicate["event_id"], duplicate["sequence"]
        c.execute(
            text("""INSERT INTO portfolio.accounting_publications VALUES
            (:id,:completion,:run,:version,:event,:workflow,:request,:attempt,:now)"""),
            {
                "id": cmd.command_id,
                "completion": claim.completion_id,
                "run": cmd.portfolio_run_id,
                "version": result_version,
                "event": event_id,
                "workflow": claim.run_id,
                "request": claim.request_id,
                "attempt": claim.attempt_id,
                "now": generated,
            },
        )
        c.execute(
            text("INSERT INTO portfolio.accounting_outbox VALUES (:id,:cmd)"),
            {"id": claim.completion_id, "cmd": cmd.command_id},
        )
        return cmd.command_id

    def result_in(self, c: Connection, identity: str) -> dict[str, Any]:
        # A published Ledger is authority. Reconcile its frozen attestation and
        # own publication chain; do not rerun upstream research or grant rights.
        frozen = self._load(
            c, {"accounting_ref": {"object_id": identity, "version": "1"}}, published=True
        )
        pub = (
            c.execute(
                text("""SELECT p.*,o.command_id AS outbox_command,
            q.specification,q.run_id AS workflow_identity,a.request_id AS attempt_request,
            q.completion_id AS workflow_completion
            FROM portfolio.accounting_publications p
            JOIN portfolio.accounting_outbox o ON o.id=p.completion_id
            JOIN workflow.requests q ON q.id=p.request_id
            JOIN workflow.attempts a ON a.id=p.attempt_id
            WHERE p.id=:id"""),
                {"id": identity},
            )
            .mappings()
            .one()
        )
        if (
            pub["outbox_command"] != identity
            or pub["workflow_completion"] != pub["completion_id"]
            or pub["attempt_request"] != pub["request_id"]
            or pub["workflow_identity"] != pub["workflow_run_id"]
            or pub["specification"]["definition"] != DEFINITION
            or pub["specification"]["admission_specification"]["inputs"] != frozen["command"]
            or pub["specification"]["inputs"]
            != {"accounting_ref": {"object_id": identity, "version": "1"}}
        ):
            raise IntegrityError("Accounting receipt/provenance mismatch")
        cmd = frozen["command"]
        run = _run(c, pub["run_id"])
        event = checked(
            c.execute(
                text("SELECT * FROM portfolio.accounting_events WHERE id=:id"),
                {"id": pub["event_id"]},
            )
            .mappings()
            .one()
        )
        if (
            pub["run_id"] != cmd["portfolio_run_id"]
            or event["sequence"] != pub["version"]
            or any(
                cmd[k] != run[k]
                for k in ("approval_path", "accounting_policy", "settlement_policy")
            )
            or (
                cmd["kind"] == "BOOK_FILL"
                and (event["kind"] != "FILL" or event["fill_ref"] != cmd["fill_ref"])
            )
            or (
                cmd["kind"] == "CORRECT"
                and (
                    event["kind"] != "CORRECTION"
                    or event["target_event_id"] != cmd["target_event_id"]
                )
            )
            or (cmd["kind"] == "OPEN" and event["kind"] != "OPENING_CASH")
        ):
            raise IntegrityError("Accounting command/Run/unique Posting binding mismatch")
        ref = {"object_id": pub["run_id"], "version": pub["version"]}
        state = read_state(c, ref)
        return {
            "command_ref": {"object_id": identity, "version": "1"},
            "state_ref": ref,
            "event_id": pub["event_id"],
            "state": state,
            "workflow_run_id": pub["workflow_run_id"],
            "completion_id": pub["completion_id"],
        }

    def result(self, identity: str) -> dict[str, Any]:
        with self.engine.begin() as c:
            return self.result_in(c, identity)

    def review_receipt(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        """Read-only exact booked Fill receipt for T22; no current trading eligibility."""
        exact = AssessmentRef.model_validate(ref)
        if exact.version != "1":
            raise ValueError("Exact accounting receipt version 1 required")
        c = cast(Connection, transaction)
        result = self.result_in(c, exact.object_id)
        frozen = self._load(c, {"accounting_ref": exact.model_dump()}, published=True)
        if frozen["command"]["kind"] != "BOOK_FILL":
            raise ValueError("Review requires a BOOK_FILL receipt")
        return {**result, "fill_ref": frozen["command"]["fill_ref"]}

    def delivery_command(
        self, transaction: object, fill_ref: dict[str, Any], command_id: str
    ) -> dict[str, Any]:
        """Freeze the causal State and enrolled Run policies; never select current head."""
        c = cast(Connection, transaction)
        # Fill's Owner acquires its causal Run fence before Policy reads. The
        # subsequent _resolve uses that same Run, never an inferred legacy Run.
        result = self.fills.read_fill(c, fill_ref)
        fill = result["fill"]
        state_ref = PortfolioStateRef.model_validate(fill["state_ref"])
        c.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:id,23))"),
            {"id": state_ref.object_id},
        )
        run = _run(c, state_ref.object_id)
        if run["environment"] != "TEST" or run["portfolio_mode"] != "SHADOW":
            raise ValueError("Only an enrolled TEST SHADOW PortfolioRun is bookable")
        read_state(c, state_ref.model_dump())
        command = AccountingCommand.model_validate(
            {
                "contract_version": DEFINITION,
                "applicability": "SYNTHETIC_TEST_ONLY",
                "command_id": command_id,
                "kind": "BOOK_FILL",
                "portfolio_run_id": state_ref.object_id,
                "approval_path": run["approval_path"],
                "accounting_policy": run["accounting_policy"],
                "settlement_policy": run["settlement_policy"],
                "expected_version": state_ref.version,
                "fill_ref": fill_ref,
                "target_event_id": None,
                "reason": "Explicit SYNTHETIC TEST Fill delivery portfolio.book-fill@1",
            }
        )
        self._resolve(c, command)
        return command.model_dump(mode="json")

    def fence_fill_receipt(self, transaction: object, command: dict[str, Any]) -> None:
        cmd = AccountingCommand.model_validate(command)
        if cmd.kind != "BOOK_FILL" or cmd.fill_ref is None:
            raise ValueError("Only exact BOOK_FILL receipt fencing is supported")
        c = cast(Connection, transaction)
        c.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:id,23))"),
            {"id": cmd.portfolio_run_id},
        )

    def review_held_fill(self, transaction: object, command: dict[str, Any]) -> str:
        """Check current company-action facts without authorizing a new Ledger write."""
        if self.corporate_actions is None:
            return "UNKNOWN"
        c = cast(Connection, transaction)
        cmd = AccountingCommand.model_validate(command)
        if cmd.kind != "BOOK_FILL" or cmd.fill_ref is None:
            raise ValueError("Exact held BOOK_FILL required")
        frozen = self._resolve(c, cmd)
        fill = frozen["fill_result"]["fill"]
        try:
            self.corporate_actions.check(
                c,
                stage="BOOK_FILL",
                portfolio_run_id=cmd.portfolio_run_id,
                instrument_ref=ExactRef.model_validate(fill["instrument_ref"]),
                calendar_ref=ExactRef.model_validate(fill["calendar_ref"]),
            )
        except CorporateActionBlocked as error:
            return error.outcome
        return "CLEAR_ON_CURRENT_LEDGER"

    def reconcile_fill(self, transaction: object, command: dict[str, Any]) -> dict[str, Any] | None:
        """Return verified economic authority, including a matching manual original command.

        This grants no new execution right. A missing receipt means pending;
        malformed or mismatched history is an error, never absence or an ack.
        """
        c = cast(Connection, transaction)
        cmd = AccountingCommand.model_validate(command)
        if cmd.kind != "BOOK_FILL" or cmd.fill_ref is None:
            raise ValueError("Only exact BOOK_FILL reconciliation is supported")
        frozen = self._resolve(c, cmd)
        fill = frozen["fill_result"]["fill"]
        if fill["state_ref"] != {
            "object_id": cmd.portfolio_run_id,
            "version": cmd.expected_version,
        }:
            raise ValueError("Exact causal Fill State binding required")
        # Match publication's Run -> head -> Fill lock order; no technical
        # delivery/workflow lock is acquired from this Owner method.
        head = c.scalar(
            text("SELECT version FROM portfolio.accounting_heads WHERE run_id=:id FOR UPDATE"),
            {"id": cmd.portfolio_run_id},
        )
        c.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:id,24))"),
            {"id": cmd.fill_ref.object_id},
        )
        receipt = (
            c.execute(
                text("SELECT * FROM portfolio.accounting_receipts WHERE fill_id=:id"),
                {"id": cmd.fill_ref.object_id},
            )
            .mappings()
            .one_or_none()
        )
        events = _events(c, cmd.portfolio_run_id)
        if head is None or head != len(events) - 1:
            raise IntegrityError("Portfolio head differs from immutable Ledger")
        read_state(c, {"object_id": cmd.portfolio_run_id, "version": head})
        if receipt is None:
            if any(
                event.get("kind") == "FILL"
                and event["fill_ref"]["object_id"] == cmd.fill_ref.object_id
                for event in events
            ):
                raise IntegrityError("Original Fill Ledger entry lacks its receipt index")
            return None
        if (
            receipt["run_id"] != cmd.portfolio_run_id
            or receipt["fill_version"] != cmd.fill_ref.version
        ):
            raise IntegrityError("Global Fill receipt Run/version mismatch")
        event = next((e for e in events if e["id"] == receipt["event_id"]), None)
        if event is None or (
            event["kind"] != "FILL"
            or event["fill_ref"] != cmd.fill_ref.model_dump()
            or event["fill"] != fill
            or event["calendar"] != frozen["calendar"]
            or event["sequence"] != cmd.expected_version + 1
        ):
            raise IntegrityError("Original economic Fill event mismatch")
        original = self._load(
            c,
            {"accounting_ref": {"object_id": event["command_id"], "version": "1"}},
            published=True,
        )["command"]
        for field in (
            "kind",
            "portfolio_run_id",
            "approval_path",
            "accounting_policy",
            "settlement_policy",
            "expected_version",
            "fill_ref",
            "target_event_id",
        ):
            if original[field] != command[field]:
                raise IntegrityError("Original economic command binding mismatch")
        return self.result_in(c, event["command_id"])
