"""Composition root for explicit TEST Portfolio accounting, status and original rebuild."""

import argparse
import json
import sys
from pathlib import Path
from threading import Event

from sqlalchemy import text

from trading_system.approval.authorization.infrastructure import ApprovalStore
from trading_system.de.market.infrastructure import MarketCapability
from trading_system.de.opening.infrastructure import OpeningStore
from trading_system.execution.fill.infrastructure import FillStore
from trading_system.governance.approval.infrastructure import ApprovalPolicyStore
from trading_system.governance.execution.infrastructure import ExecutionPolicyStore
from trading_system.platform.cas import LocalCAS
from trading_system.platform.clock import SystemClock
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine, verify_database
from trading_system.platform.observability import StructuredLogger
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
    if not readonly and (args.limit is None or args.limit < 1):
        parser.error("Explicit positive limit required")
    engine = None
    try:
        settings, secrets, clock = load_settings(), EnvironmentSecrets(), SystemClock()
        if settings.environment.value != "TEST":
            raise ValueError("SYNTHETIC TEST only")
        redactor = SecretRedactor((secrets.get("TS_DB_PASSWORD"),))
        engine = open_engine(settings, secrets)
        with engine.connect() as c:
            verify_database(c, settings)
        cas = LocalCAS(settings.storage_path / "objects")
        market = MarketCapability(cas, "TEST")
        plans = build_plan_store(
            engine, cas, clock, StructuredLogger(sys.stderr, clock, redactor), redactor
        )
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
        )
        cap = AccountingStore(
            engine, "TEST", fills, market, redactor, PortfolioStore(engine, "TEST"), plans
        )
        store = PostgresRuntime(
            engine, "TEST", definitions=frozenset({DEFINITION}), capabilities={OPERATION: cap}
        )
        run = args.run_id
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
            for _ in range(args.limit):
                if Runtime(store).tick(run, clock.now(), Event()) is None:
                    break
        status = store.status(run)
        with engine.begin() as c:
            identities = c.scalars(
                text("SELECT id FROM portfolio.accounting_publications WHERE workflow_run_id=:run"),
                {"run": run},
            ).all()
            results = [cap.result_in(c, identity) for identity in identities]
        print(json.dumps({"workflow": status, "accounting": results}, default=str))
        return 0 if status["state"] == "SUCCEEDED" else 2
    except Exception as exc:
        print(
            json.dumps(
                {
                    "ok": False,
                    "failure_category": "PORTFOLIO_ACCOUNTING_FAILED",
                    "error_type": type(exc).__name__,
                }
            )
        )
        return 1
    finally:
        if engine is not None:
            engine.dispose()
