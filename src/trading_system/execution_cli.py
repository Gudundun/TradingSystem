"""TEST-only refusal-stage CLI. Exit 3 means recorded refusal, never a Fill."""

import argparse
import json
import sys
from pathlib import Path
from threading import Event

from trading_system.approval.authorization.infrastructure import ApprovalStore
from trading_system.de.market.infrastructure import MarketCapability
from trading_system.execution.contracts import DEFINITION, OPERATION
from trading_system.execution.infrastructure import ExecutionStore
from trading_system.governance.approval.infrastructure import ApprovalPolicyStore
from trading_system.governance.execution.infrastructure import ExecutionPolicyStore
from trading_system.governance.execution_policy import METHOD, ExecutionParameters
from trading_system.platform.cas import LocalCAS
from trading_system.platform.clock import SystemClock
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine, verify_database
from trading_system.platform.local_operator import local_principal
from trading_system.platform.observability import StructuredLogger, TraceContext
from trading_system.platform.secrets import EnvironmentSecrets, SecretRedactor
from trading_system.thesis_cli import build_plan_store
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy
from trading_system.workflow.infrastructure import PostgresRuntime


def execution_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    if args.command.startswith(("execution-fill", "execution-opening")):
        from trading_system.fill_cli import fill_command

        return fill_command(args, parser)
    if args.command in {"execution-policy", "execution-assess"} and args.command_file is None:
        parser.error("Explicit scenario command file required")
    engine = None
    clock, secrets = SystemClock(), EnvironmentSecrets()
    logger = StructuredLogger(sys.stderr, clock, SecretRedactor())
    try:
        settings = load_settings()
        if settings.environment.value != "TEST":
            raise ValueError("Execution stage requires TEST")
        redactor = SecretRedactor((secrets.get("TS_DB_PASSWORD"),))
        logger = StructuredLogger(sys.stderr, clock, redactor)
        engine = open_engine(settings, secrets)
        with engine.connect() as c:
            verify_database(c, settings)
        cas = LocalCAS(settings.storage_path / "objects")
        policies = ExecutionPolicyStore(engine, cas, "TEST", redactor)
        value = (
            {} if args.command_file is None else json.loads(Path(args.command_file).read_bytes())
        )
        if args.command == "execution-policy":
            action = value["action"]
            actor = {"actor": local_principal(), "reason": value["reason"]}
            if action == "register":
                if set(value) != {"action", "version", "parameters", "reason"}:
                    raise ValueError("Exact explicit policy registration required")
                parameters = ExecutionParameters.model_validate(value["parameters"])
                policies.register(value["version"], parameters, method=METHOD, **actor)
            elif action == "approve_test":
                if set(value) != {"action", "version", "reason"}:
                    raise ValueError("Exact policy action required")
                policies.approve_test(value["version"], **actor)
            else:
                if set(value) != {"action", "version", "reason", "expected_generation"}:
                    raise ValueError("Exact lifecycle generation required")
                if action == "activate_test":
                    policies.activate_test(
                        value["version"], expected_generation=value["expected_generation"], **actor
                    )
                elif action == "revoke_test":
                    policies.revoke_test(
                        value["version"], expected_generation=value["expected_generation"], **actor
                    )
                else:
                    raise ValueError("Unknown policy lifecycle action")
            head = policies.head()
            print(json.dumps({"head": None if head is None else head.model_dump(mode="json")}))
            return 0
        plans = build_plan_store(engine, cas, clock, logger, redactor)
        approvals = ApprovalStore(
            engine, cas, "TEST", plans, ApprovalPolicyStore(engine, cas, "TEST", redactor), redactor
        )
        cap = ExecutionStore(
            engine, "TEST", approvals, MarketCapability(cas, "TEST"), policies, redactor
        )
        runtime = PostgresRuntime(
            engine, "TEST", definitions=frozenset({DEFINITION}), capabilities={OPERATION: cap}
        )
        run = args.run_id
        if args.command == "execution-assess":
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
                raise ValueError("Explicit intake key and technical budgets required")
            run = runtime.admit_operation(
                args.key,
                DEFINITION,
                OPERATION,
                value,
                ExecutionPolicy(
                    args.max_attempts,
                    args.elapsed_seconds,
                    args.lease_seconds,
                    args.backoff_seconds,
                ),
                clock.now(),
            )
        if run is None or runtime.status(run)["definition"] != DEFINITION:
            raise ValueError("Exact rejection-stage run required")
        if args.command != "execution-status":
            if args.limit is None or args.limit < 1:
                raise ValueError("Explicit positive limit required")
            for _ in range(args.limit):
                if Runtime(runtime).tick(run, clock.now(), Event()) is None:
                    break
        status = runtime.status(run)
        results = cap.inspect(run)
        print(
            json.dumps(
                {
                    "workflow": status,
                    "execution_success": False,
                    "fill_count": 0,
                    "assessments": results,
                },
                default=str,
            )
        )
        return 3 if status["state"] == "SUCCEEDED" else 2
    except Exception:
        logger.emit(
            "execution",
            args.command,
            TraceContext("execution-cli"),
            failure_category="EXECUTION_STAGE_COMMAND_FAILED",
            details={"next_step": "Check exact TEST inputs; no Fill is authorized"},
        )
        print(
            json.dumps(
                {
                    "ok": False,
                    "execution_success": False,
                    "failure_category": "EXECUTION_STAGE_COMMAND_FAILED",
                }
            )
        )
        return 1
    finally:
        if engine is not None:
            engine.dispose()
