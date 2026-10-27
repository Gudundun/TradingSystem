"""Composition root for the explicitly synthetic local Model Gateway."""

import argparse
import json
import sys
from pathlib import Path
from threading import Event

from trading_system.model.application import FAKE_ROUTING, Command
from trading_system.model.contracts import DEFINITION, OPERATION
from trading_system.model.infrastructure import GatewayCapability, stage
from trading_system.platform.cas import LocalCAS
from trading_system.platform.clock import SystemClock
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine, verify_database
from trading_system.platform.observability import StructuredLogger, TraceContext
from trading_system.platform.secrets import EnvironmentSecrets, SecretRedactor
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy, LeaseLost
from trading_system.workflow.infrastructure import PostgresRuntime


def model_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    if args.command == "model-submit" and any(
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
        parser.error("model-submit requires command-file, key and all execution budget options")
    if args.command != "model-submit" and args.run_id is None:
        parser.error("--run-id is required")
    if args.command != "model-status" and (args.limit is None or args.limit < 1):
        parser.error("--limit must be explicit and positive")
    clock, secrets = SystemClock(), EnvironmentSecrets()
    redactor = SecretRedactor()
    logger = StructuredLogger(sys.stderr, clock, redactor)
    engine = None
    run_id = args.run_id
    try:
        redactor = SecretRedactor((secrets.get("TS_DB_PASSWORD"),))
        logger = StructuredLogger(sys.stderr, clock, redactor)
        settings = load_settings()
        engine = open_engine(settings, secrets)
        with engine.connect() as c:
            verify_database(c, settings)
        capability = GatewayCapability(
            engine,
            LocalCAS(settings.storage_path / "objects"),
            settings.environment.value,
            clock,
            logger,
            redactor,
        )
        store = PostgresRuntime(
            engine,
            settings.environment.value,
            definitions=frozenset({DEFINITION}),
            capabilities={OPERATION: capability},
        )
        if args.command == "model-submit":
            command = Command.model_validate_json(Path(args.command_file).read_bytes())
            inputs = stage(
                engine,
                capability.cas,
                command,
                settings.environment.value,
                redactor,
                routing=FAKE_ROUTING,
            )
            run_id = store.admit_operation(
                args.key,
                DEFINITION,
                OPERATION,
                inputs,
                ExecutionPolicy(
                    args.max_attempts,
                    args.elapsed_seconds,
                    args.lease_seconds,
                    args.backoff_seconds,
                ),
                clock.now(),
            )
        if store.status(run_id)["definition"] != DEFINITION:
            raise ValueError("Exact T06 Workflow definition required")
        if args.command != "model-status":
            runtime = Runtime(store)
            for _ in range(args.limit):
                try:
                    if runtime.tick(run_id, clock.now(), Event()) is None:
                        break
                except ValueError:
                    if runtime.active_claim is None:
                        raise
                    # Only a registered local Fake handler is installed. Known failures
                    # have a committed journal; fail never blindly republishes a result.
                    try:
                        store.fail(runtime.active_claim, clock.now())
                    except LeaseLost:
                        store.recover(clock.now())
        status = store.status(run_id)
        print(json.dumps({**status, **capability.inspect(run_id)}, default=str))
        return 0 if status["state"] == "SUCCEEDED" else 2
    except Exception:
        # Fixed category: Pydantic/driver exception strings and field values stay private.
        logger.emit(
            "model",
            args.command,
            TraceContext("model-cli", run_id),
            failure_category="MODEL_COMMAND_FAILED",
        )
        print(
            json.dumps({"ok": False, "run_id": run_id, "failure_category": "MODEL_COMMAND_FAILED"})
        )
        return 1
    finally:
        if engine is not None:
            engine.dispose()
