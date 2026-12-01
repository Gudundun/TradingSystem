"""Composition root for explicit TEST Fill delivery intake, status and bounded resume.

Platform stores only transport delivery/acknowledgement. Execution remains the
Fill publication authority and Portfolio remains the only economic writer; this
root installs those formal Owners and never touches the Ledger itself.
"""

import argparse
import json
import sys
from time import perf_counter
from typing import cast
from uuid import uuid4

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
from trading_system.platform.observability import StructuredLogger, TraceContext
from trading_system.platform.secrets import EnvironmentSecrets, SecretRedactor
from trading_system.portfolio.accounting_contracts import DEFINITION, OPERATION
from trading_system.portfolio.infrastructure import PortfolioStore
from trading_system.portfolio.ledger.infrastructure import AccountingStore
from trading_system.thesis_cli import build_plan_store
from trading_system.workflow.contracts import ExecutionPolicy
from trading_system.workflow.fill_delivery.infrastructure import FillDeliveryStore
from trading_system.workflow.infrastructure import PostgresRuntime

BUDGETS = ("max_attempts", "elapsed_seconds", "lease_seconds", "backoff_seconds")


def fill_delivery_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    submitting = args.command == "fill-delivery-submit"
    resuming = args.command == "fill-delivery-resume"
    given_budget = any(getattr(args, key) is not None for key in BUDGETS)
    if submitting:
        if (
            args.event_id is None
            or not given_budget
            or any(getattr(args, key) is None for key in BUDGETS)
        ):
            parser.error("fill-delivery-submit requires --event-id and explicit execution budgets")
        if args.delivery_id is not None or args.limit is not None:
            parser.error("fill-delivery-submit accepts no --delivery-id or --limit")
    elif resuming:
        if args.delivery_id is None or args.limit is None or args.limit < 1:
            parser.error(
                "fill-delivery-resume requires --delivery-id and an explicit positive --limit"
            )
        if args.event_id is not None or given_budget:
            parser.error("fill-delivery-resume accepts no --event-id or execution budgets")
    else:
        if args.delivery_id is None:
            parser.error("fill-delivery-status requires --delivery-id")
        if args.event_id is not None or args.limit is not None or given_budget:
            parser.error("fill-delivery-status is read-only and takes no budgets")

    engine = None
    started, trace_id = perf_counter(), str(uuid4())
    delivery_id: str | None = args.delivery_id
    clock, secrets = SystemClock(), EnvironmentSecrets()
    logger = StructuredLogger(sys.stderr, clock, SecretRedactor())
    try:
        settings = load_settings()
        if settings.environment.value != "TEST":
            raise ValueError("SYNTHETIC TEST only")
        try:
            redactor = SecretRedactor((secrets.get("TS_DB_PASSWORD"),))
        except ValueError:
            redactor = SecretRedactor()
        logger = StructuredLogger(sys.stderr, clock, redactor)
        engine = open_engine(settings, secrets)
        with engine.connect() as connection:
            verify_database(connection, settings)
        cas = LocalCAS(settings.storage_path / "objects")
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
        accounting = AccountingStore(
            engine,
            "TEST",
            fills,
            market,
            redactor,
            PortfolioStore(engine, "TEST"),
            plans,
            corporate_actions=plans.corporate_actions,
        )
        runtime = PostgresRuntime(
            engine,
            "TEST",
            definitions=frozenset({DEFINITION}),
            capabilities={OPERATION: accounting},
        )
        store = FillDeliveryStore(
            engine,
            "TEST",
            fills,
            accounting,
            runtime,
            require_holds=plans.corporate_actions is not None,
        )
        if submitting:
            event_id = cast(str, args.event_id)
            delivery_id = store.intake(
                event_id,
                ExecutionPolicy(
                    args.max_attempts,
                    args.elapsed_seconds,
                    args.lease_seconds,
                    args.backoff_seconds,
                ),
                clock.now(),
            )
            output = store.status(delivery_id)
        elif resuming:
            assert delivery_id is not None
            limit = cast(int, args.limit)
            output = store.status(delivery_id)
            for _ in range(limit):
                if output["state"] == "ACKED":
                    break
                output = store.advance(delivery_id, clock.now())
                if output["state"] == "HELD":
                    break
        else:
            assert delivery_id is not None
            output = store.status(delivery_id)
        print(json.dumps(output, default=str))
        logger.emit(
            "platform",
            args.command,
            TraceContext(trace_id, delivery_id),
            duration=perf_counter() - started,
            details={"phase": "COMMAND_COMPLETED", "state": output["state"]},
        )
        return 0 if output["state"] == "ACKED" else 2
    except Exception as exc:
        logger.emit(
            "platform",
            args.command,
            TraceContext(trace_id, delivery_id),
            failure_category="FILL_DELIVERY_FAILED",
            duration=perf_counter() - started,
            details={"error_type": type(exc).__name__},
        )
        print(
            json.dumps(
                {
                    "ok": False,
                    "failure_category": "FILL_DELIVERY_FAILED",
                    "error_type": type(exc).__name__,
                    "trace_id": trace_id,
                    "delivery_id": delivery_id,
                }
            )
        )
        return 1
    finally:
        if engine is not None:
            engine.dispose()
