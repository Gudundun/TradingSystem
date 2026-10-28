"""Local TEST composition root; no real provider, ingestion or follow-up dispatch."""

import argparse
import json
import sys
from pathlib import Path
from threading import Event

from trading_system.de.verified.infrastructure import VerifiedCapability
from trading_system.governance.contracts import METHOD as POLICY_METHOD
from trading_system.governance.evaluator import evaluate_scope
from trading_system.governance.infrastructure import GovernanceStore
from trading_system.model.infrastructure import GatewayCapability
from trading_system.platform.cas import LocalCAS
from trading_system.platform.clock import SystemClock
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine, verify_database
from trading_system.platform.observability import StructuredLogger, TraceContext
from trading_system.platform.secrets import EnvironmentSecrets, SecretRedactor
from trading_system.research.contracts import DEFINITION, OPERATION
from trading_system.research.infrastructure import ResearchStore
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy
from trading_system.workflow.infrastructure import PostgresRuntime


def research_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    if args.command in {"research-prepare", "research-submit"} and args.command_file is None:
        parser.error("--command-file required")
    if args.command == "research-submit" and any(
        v is None
        for v in (
            args.key,
            args.max_attempts,
            args.elapsed_seconds,
            args.lease_seconds,
            args.backoff_seconds,
        )
    ):
        parser.error("research-submit requires key and all execution budgets")
    if args.command in {"research-status", "research-resume"} and args.run_id is None:
        parser.error("--run-id required")
    if args.command in {"research-submit", "research-resume"} and (
        args.limit is None or args.limit < 1
    ):
        parser.error("Explicit positive --limit required")
    engine = None
    clock, secrets, redactor = SystemClock(), EnvironmentSecrets(), SecretRedactor()
    logger = StructuredLogger(sys.stderr, clock, redactor)
    try:
        redactor = SecretRedactor((secrets.get("TS_DB_PASSWORD"),))
        logger = StructuredLogger(sys.stderr, clock, redactor)
        settings = load_settings()
        engine = open_engine(settings, secrets)
        with engine.connect() as c:
            verify_database(c, settings)
        cas = LocalCAS(settings.storage_path / "objects")
        research = ResearchStore(
            engine,
            cas,
            settings.environment.value,
            VerifiedCapability(cas, "TEST"),
            GovernanceStore(engine, cas, "TEST", {POLICY_METHOD: evaluate_scope}, redactor),
            GatewayCapability(engine, cas, "TEST", clock, logger, redactor),
            redactor,
        )
        store = PostgresRuntime(
            engine, "TEST", definitions=frozenset({DEFINITION}), capabilities={OPERATION: research}
        )
        if args.command == "research-prepare":
            data = json.loads(Path(args.command_file).read_bytes())
            if set(data) != {
                "context_ref",
                "policy_evaluation_id",
                "synthetic_proposal",
                "trace_id",
            }:
                raise ValueError("Exact prepare fields required")
            print(research.prepare(**data).model_dump_json())
            return 0
        run = args.run_id
        if args.command == "research-submit":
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
        if store.status(run)["definition"] != DEFINITION:
            raise ValueError("Exact Research definition required")
        if args.command != "research-status":
            for _ in range(args.limit):
                if Runtime(store).tick(run, clock.now(), Event()) is None:
                    break
        status = store.status(run)
        print(json.dumps({**status, "assessments": research.inspect(run)}, default=str))
        return 0 if status["state"] == "SUCCEEDED" else 2
    except Exception:
        logger.emit(
            "research",
            args.command,
            TraceContext("research-cli", args.run_id),
            failure_category="RESEARCH_COMMAND_FAILED",
        )
        print(json.dumps({"ok": False, "failure_category": "RESEARCH_COMMAND_FAILED"}))
        return 1
    finally:
        if engine is not None:
            engine.dispose()
