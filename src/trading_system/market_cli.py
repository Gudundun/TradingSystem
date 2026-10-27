"""T05 CLI composition helper; control execution stays in the T02 Runtime."""

import argparse
import json
import sys
from pathlib import Path
from threading import Event
from time import perf_counter
from typing import Any
from uuid import uuid4

from trading_system.de.market.infrastructure import MarketCapability
from trading_system.de.market_contracts import DEFINITION, OPERATION, parse_command
from trading_system.platform.cas import LocalCAS
from trading_system.platform.clock import SystemClock
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine, verify_database
from trading_system.platform.observability import StructuredLogger, TraceContext
from trading_system.platform.secrets import EnvironmentSecrets, SecretRedactor
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy
from trading_system.workflow.infrastructure import PostgresRuntime


def market_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    if args.command == "market-submit" and any(
        v is None
        for v in (
            args.command_file,
            args.key,
            args.max_attempts,
            args.elapsed_seconds,
            args.lease_seconds,
            args.backoff_seconds,
        )
    ):
        parser.error("market-submit requires command-file, key and explicit execution budget")
    if args.command != "market-submit" and args.run_id is None:
        parser.error("--run-id required")
    if args.command != "market-status" and (args.limit is None or args.limit < 1):
        parser.error("--limit must be explicit and positive")
    engine = None
    run_id = args.run_id
    started = perf_counter()
    clock, secrets = SystemClock(), EnvironmentSecrets()
    try:
        redactor = SecretRedactor((secrets.get("TS_DB_PASSWORD"),))
    except ValueError:
        redactor = SecretRedactor()
    logger = StructuredLogger(sys.stderr, clock, redactor)
    trace = str(uuid4())
    runtime = None

    def diagnostic(phase: str, failure: str | None = None) -> None:
        claim = runtime.active_claim if runtime is not None else None
        logger.emit(
            "de",
            args.command,
            TraceContext(
                trace,
                run_id,
                claim.request_id if claim else None,
                claim.attempt_id if claim else None,
            ),
            failure_category=failure,
            duration=perf_counter() - started,
            details={"phase": phase},
        )

    try:
        settings = load_settings()
        engine = open_engine(settings, secrets)
        with engine.connect() as c:
            verify_database(c, settings)
        cap = MarketCapability(
            LocalCAS(settings.storage_path / "objects"), settings.environment.value
        )
        store = PostgresRuntime(
            engine,
            settings.environment.value,
            definitions=frozenset({DEFINITION}),
            capabilities={OPERATION: cap},
        )
        if args.command == "market-submit":
            # Ingest points to staged CAS output; freeze uses exact published refs.
            payload = json.loads(Path(args.command_file).read_bytes())
            command = parse_command(payload)
            run_id = store.admit_operation(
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
        if store.status(run_id)["definition"] != DEFINITION:
            raise ValueError("Exact T05 definition required")
        if args.command != "market-status":
            runtime = Runtime(store)
            for _ in range(args.limit):
                if runtime.tick(run_id, clock.now(), Event()) is None:
                    break
        output: dict[str, Any] = {**store.status(run_id), **cap.inspect(engine, run_id)}
        diagnostic("COMMAND_COMPLETED")
        print(json.dumps(output, default=str, ensure_ascii=True))
        return 0 if output["state"] == "SUCCEEDED" else 2
    except Exception as exc:
        # Only category/control identity; command values, CAS/usage/driver text stay private.
        diagnostic("COMMAND_FAILED", type(exc).__name__)
        print(json.dumps({"ok": False, "run_id": run_id, "failure_category": type(exc).__name__}))
        return 1
    finally:
        if engine is not None:
            engine.dispose()
