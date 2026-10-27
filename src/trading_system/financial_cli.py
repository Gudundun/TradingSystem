"""T04 CLI composition helper; control execution stays in the T02 Runtime."""

import argparse
import json
from pathlib import Path
from threading import Event
from typing import Any

from trading_system.de.verified.infrastructure import VerifiedCapability
from trading_system.de.verified_contracts import DEFINITION, OPERATION, parse_command
from trading_system.platform.cas import LocalCAS
from trading_system.platform.clock import SystemClock
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine, verify_database
from trading_system.platform.secrets import EnvironmentSecrets
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy
from trading_system.workflow.infrastructure import PostgresRuntime


def financial_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    if args.command == "financial-submit" and any(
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
        parser.error("financial-submit requires command-file, key and explicit execution budget")
    if args.command != "financial-submit" and args.run_id is None:
        parser.error("--run-id required")
    if args.command != "financial-status" and (args.limit is None or args.limit < 1):
        parser.error("--limit must be explicit and positive")
    engine = None
    run_id = args.run_id
    try:
        settings, secrets, clock = load_settings(), EnvironmentSecrets(), SystemClock()
        engine = open_engine(settings, secrets)
        with engine.connect() as c:
            verify_database(c, settings)
        cap = VerifiedCapability(
            LocalCAS(settings.storage_path / "objects"), settings.environment.value
        )
        store = PostgresRuntime(
            engine,
            settings.environment.value,
            definitions=frozenset({DEFINITION}),
            capabilities={OPERATION: cap},
        )
        if args.command == "financial-submit":
            # The file describes an action/ref, never manually supplied financial values.
            payload = json.loads(Path(args.command_file).read_bytes())
            if args.usage_basis is not None:
                if payload.get("action") != "extract":
                    raise ValueError("Parse usage evidence applies only to extraction")
                payload["usage"]["basis_key"] = cap.cas.put_file(Path(args.usage_basis))
            if args.availability_basis is not None:
                if payload.get("action") != "verify":
                    raise ValueError("Availability evidence applies only to verification")
                payload["availability_basis_key"] = cap.cas.put_file(Path(args.availability_basis))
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
            raise ValueError("Exact T04 definition required")
        if args.command != "financial-status":
            runtime = Runtime(store)
            for _ in range(args.limit):
                if runtime.tick(run_id, clock.now(), Event()) is None:
                    break
        output: dict[str, Any] = {**store.status(run_id), **cap.inspect(engine, run_id)}
        print(json.dumps(output, default=str, ensure_ascii=True))
        return 0 if output["state"] == "SUCCEEDED" else 2
    except Exception as exc:
        # Only error category/control identity; PDF/usage/driver messages never leave here.
        print(json.dumps({"ok": False, "run_id": run_id, "failure_category": type(exc).__name__}))
        return 1
    finally:
        if engine is not None:
            engine.dispose()
