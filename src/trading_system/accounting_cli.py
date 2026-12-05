"""Composition root for explicit TEST Portfolio accounting, status and original rebuild."""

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

from sqlalchemy import Connection, text

from trading_system.approval.authorization.infrastructure import ApprovalStore
from trading_system.de.market.infrastructure import MarketCapability
from trading_system.de.opening.infrastructure import OpeningStore
from trading_system.execution.fill.infrastructure import FillStore
from trading_system.governance.approval.infrastructure import ApprovalPolicyStore
from trading_system.governance.execution.infrastructure import ExecutionPolicyStore
from trading_system.maintenance_evidence import (
    EvidenceMaintenanceProfile,
    MaintenanceReadOnlyCAS,
    advance_managed_owner,
    evidence_write_permit,
    run_managed_owner,
)
from trading_system.platform.cas import LocalCAS
from trading_system.platform.clock import SystemClock
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine, verify_database, verify_database_identity
from trading_system.platform.maintenance_io import MaintenanceFiles
from trading_system.platform.maintenance_lifecycle import ActiveSession
from trading_system.platform.observability import StructuredLogger, TraceContext
from trading_system.platform.secrets import EnvironmentSecrets, SecretRedactor
from trading_system.portfolio.accounting_contracts import DEFINITION, OPERATION
from trading_system.portfolio.infrastructure import PortfolioStore
from trading_system.portfolio.ledger.infrastructure import AccountingStore
from trading_system.thesis_cli import build_plan_store
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy
from trading_system.workflow.infrastructure import PostgresRuntime


def accounting_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    submitting = args.command == "portfolio-accounting"
    readonly = args.command in {"portfolio-accounting-status", "portfolio-accounting-rebuild"}
    profile_path = getattr(args, "maintenance_profile", None)
    if profile_path and readonly:
        parser.error("Accounting status and rebuild are read-only and refuse maintenance admission")
    if submitting and any(
        getattr(args, key) is None
        for key in (
            "command_file",
            "key",
            "max_attempts",
            "elapsed_seconds",
            "lease_seconds",
            "backoff_seconds",
        )
    ):
        parser.error("Explicit command-file, key and technical budgets required")
    if not submitting and args.run_id is None:
        parser.error("Explicit workflow --run-id required")
    if not readonly and (args.limit is None or args.limit < 1):
        parser.error("Explicit positive limit required")
    engine = None
    started, trace_id = perf_counter(), str(uuid4())
    run = args.run_id
    runtime: Runtime | None = None
    clock, secrets = SystemClock(), EnvironmentSecrets()
    logger = StructuredLogger(sys.stderr, clock, SecretRedactor())
    try:
        settings = load_settings()
        if settings.environment.value != "TEST":
            raise ValueError("SYNTHETIC TEST only")
        redactor = SecretRedactor((secrets.get("TS_DB_PASSWORD"),))
        logger = StructuredLogger(sys.stderr, clock, redactor)
        engine = open_engine(settings, secrets)
        profile = (
            EvidenceMaintenanceProfile.model_validate_json(Path(profile_path).read_bytes())
            if profile_path
            else None
        )
        with engine.connect() as c:
            if profile is None:
                verify_database(c, settings)
            else:
                verify_database_identity(c, settings)

        def execute(
            session: ActiveSession | None = None, files: MaintenanceFiles | None = None
        ) -> dict[str, Any]:
            nonlocal run, runtime

            @contextmanager
            def transaction() -> Iterator[Connection]:
                if profile is None or session is None:
                    raise ValueError("Managed Accounting transaction needs a verified session")
                with evidence_write_permit(engine, profile, session) as permit:
                    yield permit.connection

            cas = (
                MaintenanceReadOnlyCAS(settings.storage_path / "objects")
                if profile is not None
                else LocalCAS(settings.storage_path / "objects")
            )
            market = MarketCapability(cas, "TEST")
            plans = build_plan_store(engine, cas, clock, logger, redactor)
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
            cap = AccountingStore(
                engine,
                "TEST",
                fills,
                market,
                redactor,
                PortfolioStore(engine, "TEST"),
                plans,
                corporate_actions=plans.corporate_actions,
            )
            store = PostgresRuntime(
                engine,
                "TEST",
                definitions=frozenset({DEFINITION}),
                capabilities={OPERATION: cap},
                write_transaction=transaction if profile is not None else None,
            )
            if submitting:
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
                raise ValueError("Exact accounting workflow required")
            if not readonly:
                runtime = Runtime(store)
                if profile is not None:
                    status = advance_managed_owner(runtime, store, run, clock, args.limit)
                else:
                    for _ in range(args.limit):
                        if runtime.tick(run, clock.now(), Event()) is None:
                            break
                    status = store.status(run)
            else:
                status = store.status(run)
            with engine.begin() as c:
                identities = c.scalars(
                    text(
                        "SELECT id FROM portfolio.accounting_publications "
                        "WHERE workflow_run_id=:run"
                    ),
                    {"run": run},
                ).all()
                results = [cap.result_in(c, identity) for identity in identities]
            return {"workflow": status, "accounting": results}

        output = (
            execute()
            if profile is None
            else run_managed_owner(
                engine, settings, secrets, profile, DEFINITION, OPERATION, execute
            )
        )
        print(json.dumps(output, default=str))
        return 0 if output["workflow"]["state"] == "SUCCEEDED" else 2
    except Exception as exc:
        claim = runtime.active_claim if runtime is not None else None
        context = TraceContext(
            trace_id, run, claim.request_id if claim else None, claim.attempt_id if claim else None
        )
        logger.emit(
            "portfolio",
            args.command,
            context,
            failure_category="PORTFOLIO_ACCOUNTING_FAILED",
            duration=perf_counter() - started,
            details={"error_type": type(exc).__name__},
        )
        print(
            json.dumps(
                {
                    "ok": False,
                    "failure_category": "PORTFOLIO_ACCOUNTING_FAILED",
                    "error_type": type(exc).__name__,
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
