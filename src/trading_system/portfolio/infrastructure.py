"""Portfolio Owner adapter, using T02's admission/transaction/lease/recovery seam."""

import json
from datetime import datetime
from typing import Any, cast
from uuid import uuid4

from sqlalchemy import Connection, Engine, text

from trading_system.platform.cas import IntegrityError
from trading_system.portfolio.application import rebuild_genesis
from trading_system.portfolio.contracts import DEFINITION, GenesisCommand, GenesisFact, StateRef
from trading_system.portfolio.ledger.infrastructure import (
    _events,
    _run,
    current,
    has_run,
    read_state,
)
from trading_system.workflow.contracts import Claim, WorkflowConflict


class PortfolioHistoryReader:
    """Replay Portfolio history using a caller-owned transaction."""

    def __init__(self, environment: str) -> None:
        if environment not in {"DEV", "TEST"}:
            raise ValueError("Genesis supports isolated DEV/TEST only")
        self.environment = environment

    def _command(self, inputs: dict[str, Any]) -> GenesisCommand:
        command = GenesisCommand.model_validate(inputs)
        if command.environment != self.environment:
            raise ValueError("Cross-environment Genesis refused")
        return command

    def _load(self, c: Connection, inputs: dict[str, Any]) -> GenesisCommand:
        if set(inputs) != {"genesis_ref"}:
            raise ValueError("Owner admission reference required; fixture State refused")
        ref = StateRef.model_validate(inputs["genesis_ref"])
        content = c.scalar(
            text("SELECT content FROM portfolio.commands WHERE id=:id"), {"id": ref.object_id}
        )
        if content is None:
            raise ValueError("Missing Owner Genesis command")
        command = self._command(content)
        if command.portfolio_run_id != ref.object_id:
            raise ValueError("Genesis command identity mismatch")
        return command

    def read(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        """Rebuild from immutable Owner ledger, checking the complete publication chain."""
        c = cast(Connection, transaction)
        if has_run(c, str(ref.get("object_id", ""))):
            return read_state(c, ref)
        return self.read_genesis(c, ref)

    def read_genesis(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        """Original Genesis authority; T16 enrollment never rewrites this chain."""
        c = cast(Connection, transaction)
        identity = StateRef.model_validate(ref).object_id
        command = self._load(c, {"genesis_ref": ref})
        run = (
            c.execute(text("SELECT * FROM portfolio.runs WHERE id=:id"), {"id": identity})
            .mappings()
            .one()
        )
        rows = list(
            c.execute(
                text("SELECT * FROM portfolio.ledger WHERE portfolio_run_id=:id"), {"id": identity}
            ).mappings()
        )
        facts = tuple(GenesisFact.model_validate_json(json.dumps(row["content"])) for row in rows)
        rebuilt = rebuild_genesis(identity, self.environment, facts)
        fact = facts[0]
        row = rows[0]
        publication = (
            c.execute(
                text("""SELECT p.* FROM portfolio.publications p
            JOIN portfolio.outbox o ON o.id=p.id AND o.portfolio_run_id=p.portfolio_run_id
            WHERE p.portfolio_run_id=:id"""),
                {"id": identity},
            )
            .mappings()
            .one()
        )
        state = (
            c.execute(
                text("SELECT * FROM portfolio.states WHERE portfolio_run_id=:id"), {"id": identity}
            )
            .mappings()
            .one()
        )
        request = (
            c.execute(
                text("""SELECT q.*, a.request_id AS attempt_request
            FROM workflow.requests q JOIN workflow.attempts a ON a.id=:attempt
            WHERE q.id=:request"""),
                {"request": run["request_id"], "attempt": run["attempt_id"]},
            )
            .mappings()
            .one()
        )
        if (
            run["environment"] != command.environment
            or run["portfolio_mode"] != "SHADOW"
            or run["workflow_run_id"] != fact.workflow_run_id
            or run["request_id"] != fact.request_id
            or run["attempt_id"] != fact.attempt_id
            or run["created_at"] != fact.recorded_at
            or row["id"] != fact.ledger_event_id
            or row["sequence"] != fact.sequence
            or row["event_type"] != fact.event_type
            or row["currency"] != fact.currency
            or str(row["cash_delta"]) != fact.cash_delta
            or state["version"] != 0
            or state["ledger_event_id"] != fact.ledger_event_id
            or state["content"] != rebuilt.model_dump(mode="json")
            or publication["completion_id"] != run["completion_id"]
            or publication["attempt_id"] != fact.attempt_id
            or publication["published_at"] != fact.recorded_at
            or request["completion_id"] != run["completion_id"]
            or request["run_id"] != fact.workflow_run_id
            or request["attempt_request"] != fact.request_id
            or request["operation"] != "portfolio.genesis"
            or request["specification"]["definition"] != DEFINITION
            or request["specification"]["environment"] != self.environment
            or request["specification"]["inputs"] != {"genesis_ref": ref}
            or request["specification"]["admission_specification"]["inputs"]
            != command.model_dump(mode="json")
        ):
            raise ValueError("Portfolio ledger/projection/provenance mismatch")
        return rebuilt.model_dump(mode="json")


class PortfolioStore(PortfolioHistoryReader):
    definition = DEFINITION

    def __init__(self, engine: Engine, environment: str) -> None:
        super().__init__(environment)
        with engine.connect() as c:
            identity = c.execute(text("SELECT current_database(), current_user")).one()
            if identity != (f"ai_investment_{environment.lower()}", f"ts_{environment.lower()}"):
                raise ValueError("Portfolio database identity mismatch")
        self.engine = engine

    def freeze(self, transaction: object, inputs: dict[str, Any]) -> dict[str, Any]:
        c = cast(Connection, transaction)
        command = self._command(inputs)
        c.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:id, 11))"),
            {"id": command.portfolio_run_id},
        )
        if (
            c.scalar(
                text("SELECT id FROM portfolio.commands WHERE id=:id"),
                {"id": command.portfolio_run_id},
            )
            is not None
        ):
            raise WorkflowConflict("PortfolioRun already reserved by another intake")
        c.execute(
            text("INSERT INTO portfolio.commands (id,content) VALUES (:id,CAST(:c AS jsonb))"),
            {"id": command.portfolio_run_id, "c": command.model_dump_json()},
        )
        return {"genesis_ref": {"object_id": command.portfolio_run_id, "version": 0}}

    def validate(self, transaction: object, inputs: dict[str, Any]) -> None:
        c = cast(Connection, transaction)
        command = self._load(c, inputs)
        if (
            c.scalar(
                text("SELECT id FROM portfolio.runs WHERE id=:id"), {"id": command.portfolio_run_id}
            )
            is not None
        ):
            self.read(c, {"object_id": command.portfolio_run_id, "version": 0})

    def publication(self, transaction: object, completion_id: str) -> str | None:
        c = cast(Connection, transaction)
        identity = c.scalar(
            text("SELECT portfolio_run_id FROM portfolio.publications WHERE completion_id=:id"),
            {"id": completion_id},
        )
        if identity is None:
            return None
        self.read(c, {"object_id": str(identity), "version": 0})
        return str(identity)

    def publish(
        self, transaction: object, inputs: dict[str, Any], claim: Claim, now: datetime
    ) -> str:
        c = cast(Connection, transaction)
        # Take all publication table locks before stamping actual DB time.
        for table in ("runs", "ledger", "states", "publications", "outbox"):
            c.execute(text(f"LOCK TABLE portfolio.{table} IN ROW EXCLUSIVE MODE"))
        command = self._load(c, inputs)
        old = self.publication(c, claim.completion_id)
        if old is not None:
            if old != command.portfolio_run_id:
                raise WorkflowConflict("Completion belongs to another PortfolioRun")
            return old
        generated = cast(datetime, c.scalar(text("SELECT clock_timestamp()")))
        identity, ledger_id, publication_id = command.portfolio_run_id, str(uuid4()), str(uuid4())
        fact = GenesisFact(
            contract_version="portfolio.genesis@1",
            ledger_event_id=ledger_id,
            portfolio_run_id=identity,
            environment=command.environment,
            portfolio_mode="SHADOW",
            owner="PORTFOLIO",
            source="OWNER_GENESIS",
            event_type="OPENING_CASH",
            sequence=0,
            currency="CNY",
            cash_delta="1000000.00",
            workflow_run_id=claim.run_id,
            request_id=claim.request_id,
            attempt_id=claim.attempt_id,
            recorded_at=generated,
        )
        state = rebuild_genesis(identity, self.environment, (fact,))
        params = {
            "id": identity,
            "env": self.environment,
            "completion": claim.completion_id,
            "run": claim.run_id,
            "request": claim.request_id,
            "attempt": claim.attempt_id,
            "now": generated,
            "ledger": ledger_id,
            "publication": publication_id,
        }
        c.execute(
            text("""INSERT INTO portfolio.runs VALUES
            (:id,:env,'SHADOW',:completion,:run,:request,:attempt,:now)"""),
            params,
        )
        c.execute(
            text("""INSERT INTO portfolio.ledger VALUES
            (:ledger,:id,0,'OPENING_CASH','CNY',1000000.00,CAST(:content AS jsonb))"""),
            {**params, "content": fact.model_dump_json()},
        )
        c.execute(
            text("""INSERT INTO portfolio.states VALUES
            (:id,0,:ledger,CAST(:content AS jsonb))"""),
            {**params, "content": state.model_dump_json()},
        )
        c.execute(
            text("""INSERT INTO portfolio.publications VALUES
            (:publication,:completion,:id,:attempt,:now)"""),
            params,
        )
        c.execute(text("INSERT INTO portfolio.outbox VALUES (:publication,:id)"), params)
        return identity

    def corporate_action_ledger(self, c: Connection, identity: str) -> list[dict[str, Any]]:
        """Read Portfolio authority while the caller holds its Run fence."""
        if not has_run(c, identity):
            self.read_genesis(c, {"object_id": identity, "version": 0})
            return [{"kind": "OPENING_CASH", "run_id": identity, "sequence": 0}]
        _run(c, identity)
        head = c.scalar(
            text("SELECT version FROM portfolio.accounting_heads WHERE run_id=:id"),
            {"id": identity},
        )
        events = _events(c, identity)
        if head != len(events) - 1:
            raise IntegrityError("Company-action Ledger does not match the Portfolio head")
        return events

    def fence(self, transaction: object, ref: dict[str, Any]) -> None:
        """Serialize one Run before source Policy locks; this grants no current eligibility."""
        from trading_system.portfolio.contracts import PortfolioStateRef

        exact = PortfolioStateRef.model_validate(ref)
        cast(Connection, transaction).execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:id,23))"), {"id": exact.object_id}
        )

    def assert_current(self, transaction: object, ref: dict[str, Any]) -> None:
        current(cast(Connection, transaction), ref)

    def assert_planning_current(self, transaction: object, ref: dict[str, Any]) -> None:
        current(cast(Connection, transaction), ref, planning=True)

    def approval_path(self, transaction: object, ref: dict[str, Any]) -> str | None:
        c = cast(Connection, transaction)
        identity = str(ref.get("object_id", ""))
        return str(_run(c, identity)["approval_path"]) if has_run(c, identity) else None

    def result(self, ref: dict[str, Any]) -> dict[str, Any]:
        with self.engine.begin() as c:
            return self.read(c, ref)

    def inspect(self, workflow_run_id: str) -> list[dict[str, Any]]:
        with self.engine.begin() as c:
            ids = list(
                c.scalars(
                    text("SELECT id FROM portfolio.runs WHERE workflow_run_id=:id"),
                    {"id": workflow_run_id},
                )
            )
            return [self.read(c, {"object_id": identity, "version": 0}) for identity in ids]
