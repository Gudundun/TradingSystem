"""Local DEV/TEST SHADOW Genesis via the formal Portfolio Owner and T02 runtime."""

import argparse
import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from time import perf_counter
from typing import Any
from uuid import uuid4

from sqlalchemy import Connection

from trading_system.maintenance_evidence import (
    EvidenceMaintenanceProfile,
    evidence_write_permit,
    run_managed_owner,
)
from trading_system.platform.clock import SystemClock
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine, verify_database, verify_database_identity
from trading_system.platform.maintenance_io import MaintenanceFiles
from trading_system.platform.maintenance_lifecycle import ActiveSession
from trading_system.platform.observability import StructuredLogger, TraceContext
from trading_system.platform.secrets import EnvironmentSecrets, SecretRedactor
from trading_system.portfolio.contracts import DEFINITION, OPERATION
from trading_system.portfolio.infrastructure import PortfolioStore
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy
from trading_system.workflow.infrastructure import PostgresRuntime


def portfolio_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    submission = args.command == "portfolio-genesis"
    readonly = args.command in {"portfolio-status", "portfolio-rebuild"}
    profile_path = getattr(args, "maintenance_profile", None)
    if profile_path and readonly:
        parser.error("Portfolio status and rebuild are read-only and refuse maintenance admission")
    if submission and any(
        value is None
        for value in (
            args.command_file,
            args.key,
            args.max_attempts,
            args.elapsed_seconds,
            args.lease_seconds,
            args.backoff_seconds,
        )
    ):
        parser.error("portfolio-genesis requires command-file, key and explicit execution budgets")
    if not submission and args.run_id is None:
        parser.error("Explicit workflow --run-id required")
    if not readonly and (args.limit is None or args.limit < 1):
        parser.error("Explicit positive --limit required")
    engine = None
    started, trace_id = perf_counter(), str(uuid4())
    run = args.run_id
    runtime: Runtime | None = None
    clock, secrets = SystemClock(), EnvironmentSecrets()
    logger = StructuredLogger(sys.stderr, clock, SecretRedactor())
    try:
        settings = load_settings()
        redactor = SecretRedactor((secrets.get("TS_DB_PASSWORD"),))
        logger = StructuredLogger(sys.stderr, clock, redactor)
        engine = open_engine(settings, secrets)
        profile = (
            EvidenceMaintenanceProfile.model_validate_json(Path(profile_path).read_bytes())
            if profile_path
            else None
        )
        with engine.connect() as connection:
            if profile is None:
                verify_database(connection, settings)
            else:
                verify_database_identity(connection, settings)

        def execute(
            session: ActiveSession | None = None, files: MaintenanceFiles | None = None
        ) -> dict[str, Any]:
            nonlocal run, runtime

            @contextmanager
            def transaction() -> Iterator[Connection]:
                if profile is None or session is None:
                    raise ValueError("Managed Portfolio transaction needs a verified session")
                with evidence_write_permit(engine, profile, session) as permit:
                    yield permit.connection

            capability = PortfolioStore(engine, settings.environment.value)
            store = PostgresRuntime(
                engine,
                settings.environment.value,
                definitions=frozenset({DEFINITION}),
                capabilities={OPERATION: capability},
                write_transaction=transaction if profile is not None else None,
            )
            if submission:
                run = store.admit_operation(
                    args.key,
                    DEFINITION,
                    OPERATION,
                    json.loads(Path(args.command_file).read_bytes()),
                    ExecutionPolicy(
                        args.max_attempts,
                        args.elapsed_seconds,
                        args.lease_seconds,
                        args.backoff_seconds,
                    ),
                    clock.now(),
                )
            if run is None or store.status(run)["definition"] != DEFINITION:
                raise ValueError("Exact Portfolio Genesis workflow required")
            if not readonly:
                runtime = Runtime(store)
                for _ in range(args.limit):
                    if profile is None:
                        if runtime.tick(run, clock.now(), Event()) is None:
                            break
                    else:
                        if store.recover(clock.now(), run_id=run):
                            raise ValueError("Managed Portfolio reconciliation remains blocked")
                        claim = store.claim(run, clock.now())
                        runtime.active_claim = claim
                        if claim is None:
                            break
                        store.publish(claim, clock.now())
                        store.complete(claim, clock.now())
            status = store.status(run)
            if profile is not None and (
                status["blocked_reason"] is not None
                or status["state"] == "RUNNING"
                or any(request["state"] == "RUNNING" for request in status["requests"])
            ):
                raise ValueError("Managed Portfolio has an unresolved publication attempt")
            return {
                **status,
                "artifacts": capability.inspect(run),
                "ledger_rebuild_verified": status["state"] == "SUCCEEDED",
            }

        output = (
            execute()
            if profile is None
            else run_managed_owner(
                engine, settings, secrets, profile, DEFINITION, OPERATION, execute
            )
        )
        print(json.dumps(output, default=str))
        return 0 if output["state"] == "SUCCEEDED" else 2
    except Exception as exc:
        claim = runtime.active_claim if runtime is not None else None
        context = TraceContext(
            trace_id, run, claim.request_id if claim else None, claim.attempt_id if claim else None
        )
        logger.emit(
            "portfolio",
            args.command,
            context,
            failure_category="PORTFOLIO_COMMAND_FAILED",
            duration=perf_counter() - started,
            details={"error_type": type(exc).__name__},
        )
        print(
            json.dumps(
                {
                    "ok": False,
                    "failure_category": "PORTFOLIO_COMMAND_FAILED",
                    "trace_id": trace_id,
                    "workflow_run_id": run,
                    "request_id": context.request_id,
                    "attempt_id": context.attempt_id,
                }
            )
        )
        return 1
    finally:
        if engine is not None:
            engine.dispose()
