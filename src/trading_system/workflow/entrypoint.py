"""CLI composition root for the synthetic DEV/TEST operation."""

import argparse
import json
import signal
import sys
from threading import Event
from time import perf_counter
from uuid import uuid4

from trading_system.platform.clock import SystemClock
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine, verify_database
from trading_system.platform.observability import StructuredLogger, TraceContext
from trading_system.platform.secrets import EnvironmentSecrets, SecretRedactor
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy
from trading_system.workflow.infrastructure import PostgresRuntime


def workflow_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    if args.command == "workflow-test" and any(
        x is None
        for x in (
            args.key,
            args.value,
            args.max_attempts,
            args.elapsed_seconds,
            args.lease_seconds,
            args.backoff_seconds,
        )
    ):
        parser.error("workflow-test requires key, value and all four execution budget options")
    if args.command in {"workflow-resume", "workflow-status"} and args.run_id is None:
        parser.error("--run-id is required")
    if args.command in {"workflow-resume", "workflow-test", "workflow-deliver"} and (
        args.limit is None or args.limit < 1
    ):
        parser.error("--limit must be explicit and positive")
    started = perf_counter()
    clock = SystemClock()
    secrets = EnvironmentSecrets()
    try:
        redactor = SecretRedactor((secrets.get("TS_DB_PASSWORD"),))
    except ValueError:
        redactor = SecretRedactor()
    logger = StructuredLogger(sys.stderr, clock, redactor)
    trace_id = str(uuid4())
    run_id = args.run_id
    runtime: Runtime | None = None

    def diagnostic(phase: str, failure: str | None = None) -> None:
        claim = runtime.active_claim if runtime is not None else None
        logger.emit(
            "workflow",
            args.command,
            TraceContext(
                trace_id,
                run_id,
                claim.request_id if claim else None,
                claim.attempt_id if claim else None,
            ),
            failure_category=failure,
            duration=perf_counter() - started,
            details={"phase": phase},
        )

    engine = None
    stop = Event()
    previous = signal.signal(signal.SIGINT, lambda *_: stop.set())
    try:
        settings = load_settings()
        engine = open_engine(settings, secrets)
        with engine.connect() as c:
            verify_database(c, settings)
        store = PostgresRuntime(engine, settings.environment.value)
        blocked = store.recover(clock.now())
        if args.command == "workflow-recover":
            diagnostic("RECOVERY_COMPLETED")
            print(json.dumps({"blocked_runs": blocked}))
            return 0 if not blocked else 2
        if args.command == "workflow-deliver":
            delivered = store.deliver(args.limit, clock.now())
            diagnostic("DELIVERY_COMPLETED")
            print(json.dumps({"delivered": delivered}))
            return 0
        if args.command == "workflow-test":
            policy = ExecutionPolicy(
                args.max_attempts, args.elapsed_seconds, args.lease_seconds, args.backoff_seconds
            )
            run_id = store.admit(args.key, args.value, policy, clock.now())
        if args.command != "workflow-status":
            runtime = Runtime(store)
            for _ in range(args.limit):
                if runtime.tick(run_id, clock.now(), stop) is None:
                    break
                diagnostic("ATTEMPT_COMPLETED")
        status = store.status(run_id)
        diagnostic("COMMAND_COMPLETED")
        print(json.dumps(status, default=str))
        return 0 if status["state"] == "SUCCEEDED" else 2
    except Exception as exc:
        # Never print driver text or arbitrary payloads, even under malformed configuration.
        diagnostic("COMMAND_FAILED", type(exc).__name__)
        print(json.dumps({"ok": False, "failure_category": type(exc).__name__}))
        return 1
    finally:
        signal.signal(signal.SIGINT, previous)
        if engine is not None:
            engine.dispose()
