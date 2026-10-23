"""CLI composition root for the synthetic DEV/TEST operation."""

import argparse
import json
import signal
from threading import Event

from trading_system.platform.clock import SystemClock
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine, verify_database
from trading_system.platform.secrets import EnvironmentSecrets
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
    engine = None
    stop = Event()
    previous = signal.signal(signal.SIGINT, lambda *_: stop.set())
    try:
        settings = load_settings()
        engine = open_engine(settings, EnvironmentSecrets())
        with engine.connect() as c:
            verify_database(c, settings)
        store = PostgresRuntime(engine, settings.environment.value)
        clock = SystemClock()
        blocked = store.recover(clock.now())
        if args.command == "workflow-recover":
            print(json.dumps({"blocked_runs": blocked}))
            return 0 if not blocked else 2
        if args.command == "workflow-deliver":
            print(json.dumps({"delivered": store.deliver(args.limit, clock.now())}))
            return 0
        run_id = args.run_id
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
        status = store.status(run_id)
        print(json.dumps(status, default=str))
        return 0 if status["state"] == "SUCCEEDED" else 2
    except Exception as exc:
        # Never print driver text or arbitrary payloads, even under malformed configuration.
        print(json.dumps({"ok": False, "failure_category": type(exc).__name__}))
        return 1
    finally:
        signal.signal(signal.SIGINT, previous)
        if engine is not None:
            engine.dispose()
