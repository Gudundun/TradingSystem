"""Explicit existing-TEST composition root; no provisioning, migrations or model calls."""

import argparse
import json
import sys
from pathlib import Path
from threading import Event
from typing import cast

from sqlalchemy import Engine

from trading_system.approval.authorization.infrastructure import ApprovalStore
from trading_system.de.market.infrastructure import MarketCapability
from trading_system.de.opening.infrastructure import OpeningStore
from trading_system.decision.infrastructure import DecisionStore
from trading_system.execution.fill.infrastructure import FillStore
from trading_system.governance.approval.infrastructure import ApprovalPolicyStore
from trading_system.governance.execution.infrastructure import ExecutionPolicyStore
from trading_system.learning.infrastructure import OwnerFacts, ReviewArtifacts
from trading_system.learning.publication.infrastructure import LearningStore
from trading_system.learning.workflow_contracts import DEFINITION, OPERATION, OperationCommand
from trading_system.model.infrastructure import GatewayCapability
from trading_system.platform.cas import LocalCAS
from trading_system.platform.clock import SystemClock
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine, verify_database
from trading_system.platform.observability import StructuredLogger
from trading_system.platform.secrets import EnvironmentSecrets, SecretRedactor
from trading_system.portfolio.infrastructure import PortfolioStore
from trading_system.portfolio.ledger.infrastructure import AccountingStore
from trading_system.research.infrastructure import ResearchStore
from trading_system.thesis.infrastructure import ThesisStore
from trading_system.thesis_cli import build_plan_store
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy
from trading_system.workflow.infrastructure import PostgresRuntime


def build_review(
    engine: Engine, cas: LocalCAS, clock: SystemClock, redactor: SecretRedactor
) -> ReviewArtifacts:
    plans = build_plan_store(
        engine, cas, clock, StructuredLogger(sys.stderr, clock, redactor), redactor
    )
    decisions = cast(DecisionStore, plans.candidates)
    theses = cast(ThesisStore, decisions.theses)
    research = cast(ResearchStore, theses.assessments)
    models = cast(GatewayCapability, research.models)
    market = MarketCapability(cas, "TEST")
    states = PortfolioStore(engine, "TEST")
    approvals = ApprovalStore(
        engine,
        cas,
        "TEST",
        plans,
        ApprovalPolicyStore(engine, cas, "TEST", redactor),
        redactor,
        calendars=market,
    )
    fills = FillStore(
        engine,
        "TEST",
        approvals,
        OpeningStore(engine, cas, "TEST"),
        ExecutionPolicyStore(engine, cas, "TEST", redactor),
        redactor,
        corporate_actions=plans.corporate_actions,
    )
    bookings = AccountingStore(
        engine,
        "TEST",
        fills,
        market,
        redactor,
        states,
        plans,
        corporate_actions=plans.corporate_actions,
    )
    return ReviewArtifacts(
        "TEST",
        cas,
        clock,
        OwnerFacts(plans, states, decisions, theses, research, models, fills, bookings, market),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("submit", "status", "resume", "read"))
    parser.add_argument("--input-file", type=Path)
    parser.add_argument("--result-id")
    parser.add_argument("--run-id")
    parser.add_argument("--key")
    parser.add_argument("--max-attempts", type=int)
    parser.add_argument("--elapsed-seconds", type=float)
    parser.add_argument("--lease-seconds", type=float)
    parser.add_argument("--backoff-seconds", type=float)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    if args.operation == "submit" and any(
        v is None
        for v in (
            args.input_file,
            args.key,
            args.max_attempts,
            args.elapsed_seconds,
            args.lease_seconds,
            args.backoff_seconds,
        )
    ):
        parser.error("Explicit input-file, intake key and all technical budgets required")
    if args.operation in {"status", "resume"} and args.run_id is None:
        parser.error("--run-id required")
    if args.operation == "read" and args.result_id is None:
        parser.error("--result-id required")
    if args.operation in {"submit", "resume"} and (args.limit is None or args.limit < 1):
        parser.error("Explicit positive --limit required")
    engine = None
    try:
        settings = load_settings()
        if settings.environment.value != "TEST":
            raise ValueError("Explicit existing TEST environment required")
        secrets = EnvironmentSecrets()
        redactor = SecretRedactor((secrets.get("TS_DB_PASSWORD"),))
        raw = args.input_file.read_bytes() if args.input_file else b""
        if redactor.redact(raw.decode()) != raw.decode():
            raise ValueError("Sensitive input refused")
        engine = open_engine(settings, secrets)
        with engine.connect() as connection:
            verify_database(connection, settings)
        cas, clock = LocalCAS(settings.storage_path / "objects"), SystemClock()
        service = build_review(engine, cas, clock, redactor)
        cap = LearningStore(engine, cas, "TEST", service.facts, redactor)
        if args.operation == "read":
            print(
                json.dumps(
                    {
                        "ok": True,
                        "learning": cap.result({"object_id": args.result_id, "version": "1"}),
                    }
                )
            )
            return 0
        store = PostgresRuntime(
            engine, "TEST", definitions=frozenset({DEFINITION}), capabilities={OPERATION: cap}
        )
        run = args.run_id
        if args.operation == "submit":
            command = OperationCommand.model_validate_json(raw)
            run = store.admit_operation(
                args.key,
                DEFINITION,
                OPERATION,
                command.model_dump(mode="json"),
                ExecutionPolicy(
                    args.max_attempts,
                    args.elapsed_seconds,
                    args.lease_seconds,
                    args.backoff_seconds,
                ),
                clock.now(),
            )
        if run is None or store.status(run)["definition"] != DEFINITION:
            raise ValueError("Exact Learning workflow required")
        if args.operation != "status":
            runtime = Runtime(store)
            for _ in range(args.limit):
                if runtime.tick(run, clock.now(), Event()) is None:
                    break
        status = store.status(run)
        with engine.begin() as connection:
            results = cap.results(connection, run)
        print(
            json.dumps(
                {"ok": status["state"] == "SUCCEEDED", "workflow": status, "learning": results}
            )
        )
        return 0 if status["state"] == "SUCCEEDED" else 2
    except Exception as exc:
        # Raw DB exceptions and input content may contain secrets; emit category only.
        print(
            json.dumps(
                {
                    "ok": False,
                    "failure_category": "T22_REVIEW_FAILED",
                    "error_type": type(exc).__name__,
                }
            )
        )
        return 1
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
