"""Opt-in target-opening TEST Fill and independent opening evidence entry points."""

import argparse
import json
import sys
from pathlib import Path
from threading import Event

from trading_system.approval.authorization.infrastructure import ApprovalStore
from trading_system.de.market.infrastructure import MarketCapability
from trading_system.de.opening.infrastructure import DEFINITION as OPEN_DEF
from trading_system.de.opening.infrastructure import OPERATION as OPEN_OP
from trading_system.de.opening.infrastructure import OpeningStore
from trading_system.execution.fill.infrastructure import FillStore
from trading_system.execution.fill_contracts import DEFINITION, OPERATION
from trading_system.governance.approval.infrastructure import ApprovalPolicyStore
from trading_system.governance.execution.infrastructure import ExecutionPolicyStore
from trading_system.platform.cas import LocalCAS
from trading_system.platform.clock import SystemClock
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine, verify_database
from trading_system.platform.observability import StructuredLogger, TraceContext
from trading_system.platform.secrets import EnvironmentSecrets, SecretRedactor
from trading_system.thesis_cli import build_plan_store
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy
from trading_system.workflow.infrastructure import PostgresRuntime


def fill_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    submitting = args.command in {"execution-fill", "execution-opening-submit"}
    if submitting and args.command_file is None:
        parser.error("Explicit exact TEST command file required")
    engine = None
    clock, secrets = SystemClock(), EnvironmentSecrets()
    logger = StructuredLogger(sys.stderr, clock, SecretRedactor())
    try:
        settings = load_settings()
        if settings.environment.value != "TEST":
            raise ValueError("Only synthetic TEST SHADOW supported")
        redactor = SecretRedactor((secrets.get("TS_DB_PASSWORD"),))
        logger = StructuredLogger(sys.stderr, clock, redactor)
        engine = open_engine(settings, secrets)
        with engine.connect() as c:
            verify_database(c, settings)
        cas = LocalCAS(settings.storage_path / "objects")
        market, openings = MarketCapability(cas, "TEST"), OpeningStore(engine, cas, "TEST")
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
            openings,
            ExecutionPolicyStore(engine, cas, "TEST", redactor),
            redactor,
            corporate_actions=plans.corporate_actions,
        )
        store = PostgresRuntime(
            engine,
            "TEST",
            definitions=frozenset({DEFINITION, OPEN_DEF}),
            capabilities={OPERATION: fills, OPEN_OP: openings},
        )
        run = args.run_id
        if submitting:
            value = json.loads(Path(args.command_file).read_bytes())
            if any(
                x is None
                for x in (
                    args.key,
                    args.max_attempts,
                    args.elapsed_seconds,
                    args.lease_seconds,
                    args.backoff_seconds,
                )
            ):
                raise ValueError("Explicit identity and technical retry budgets required")
            source = args.command == "execution-opening-submit"
            if source:
                # Persist the exact source envelope, not a derived daily-bar open.
                raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
                value = {"record_key": cas.put_bytes(raw)}
            run = store.admit_operation(
                args.key,
                OPEN_DEF if source else DEFINITION,
                OPEN_OP if source else OPERATION,
                value,
                ExecutionPolicy(
                    args.max_attempts,
                    args.elapsed_seconds,
                    args.lease_seconds,
                    args.backoff_seconds,
                ),
                clock.now(),
            )
        if run is None or store.status(run)["definition"] not in {DEFINITION, OPEN_DEF}:
            raise ValueError("Exact opening/Fill workflow required")
        if args.command != "execution-fill-status":
            if args.limit is None or args.limit < 1:
                raise ValueError("Explicit positive limit required")
            for _ in range(args.limit):
                if Runtime(store).tick(run, clock.now(), Event()) is None:
                    break
        status = store.status(run)
        with engine.begin() as c:
            from sqlalchemy import text

            identities = c.scalars(
                text("SELECT id FROM execution.fill_results WHERE run_id=:id"), {"id": run}
            ).all()
            results = [fills.read_in(c, identity) for identity in identities]
        print(json.dumps({"workflow": status, "executions": results}, default=str))
        if status["state"] != "SUCCEEDED":
            return 2
        return 3 if results and not results[0]["execution_success"] else 0
    except Exception:
        logger.emit(
            "execution",
            args.command,
            TraceContext("fill-cli"),
            failure_category="TARGET_OPENING_COMMAND_FAILED",
        )
        print(json.dumps({"ok": False, "failure_category": "TARGET_OPENING_COMMAND_FAILED"}))
        return 1
    finally:
        if engine is not None:
            engine.dispose()
