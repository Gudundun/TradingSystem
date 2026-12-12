"""TEST-only refusal-stage CLI. Exit 3 means recorded refusal, never a Fill."""

import argparse
import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from typing import Any

from sqlalchemy import Connection

from trading_system.approval.authorization.infrastructure import ApprovalStore
from trading_system.de.market.infrastructure import MarketCapability
from trading_system.execution.contracts import DEFINITION, OPERATION
from trading_system.execution.infrastructure import ExecutionStore
from trading_system.governance.approval.infrastructure import ApprovalPolicyStore
from trading_system.governance.execution.infrastructure import ExecutionPolicyStore
from trading_system.governance.execution_policy import METHOD, ExecutionParameters
from trading_system.maintenance_evidence import (
    EvidenceMaintenanceProfile,
    MaintenanceReadOnlyCAS,
    advance_managed_owner,
    evidence_write_permit,
    run_managed_owner,
)
from trading_system.platform.cas import LocalCAS
from trading_system.platform.clock import SystemClock
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine, verify_database, verify_database_identity
from trading_system.platform.local_operator import local_principal
from trading_system.platform.maintenance_io import MaintenanceFiles
from trading_system.platform.maintenance_lifecycle import ActiveSession
from trading_system.platform.observability import StructuredLogger, TraceContext
from trading_system.platform.secrets import EnvironmentSecrets, SecretRedactor
from trading_system.thesis_cli import build_plan_store
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy
from trading_system.workflow.infrastructure import PostgresRuntime


def execution_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    profile_path = getattr(args, "maintenance_profile", None)
    if args.command.startswith(("execution-fill", "execution-opening")):
        if profile_path:
            parser.error("Fill and opening commands do not support T18 maintenance admission")
        from trading_system.fill_cli import fill_command

        return fill_command(args, parser)
    if profile_path and args.command not in {"execution-assess", "execution-resume"}:
        parser.error("Only execution assess and resume support T18 maintenance admission")
    if args.command in {"execution-policy", "execution-assess"} and args.command_file is None:
        parser.error("Explicit scenario command file required")
    engine = None
    clock, secrets = SystemClock(), EnvironmentSecrets()
    logger = StructuredLogger(sys.stderr, clock, SecretRedactor())
    try:
        if args.command == "execution-assess" and any(
            getattr(args, name) is None
            for name in (
                "key",
                "max_attempts",
                "elapsed_seconds",
                "lease_seconds",
                "backoff_seconds",
            )
        ):
            raise ValueError("Explicit intake key and technical budgets required")
        if args.command in {"execution-status", "execution-resume"} and args.run_id is None:
            raise ValueError("Explicit workflow --run-id required")
        if args.command in {"execution-assess", "execution-resume"} and (
            args.limit is None or args.limit < 1
        ):
            raise ValueError("Explicit positive limit required")
        settings = load_settings()
        if settings.environment.value != "TEST":
            raise ValueError("Execution stage requires TEST")
        redactor = SecretRedactor((secrets.get("TS_DB_PASSWORD"),))
        logger = StructuredLogger(sys.stderr, clock, redactor)
        engine = open_engine(settings, secrets)
        profile = (
            EvidenceMaintenanceProfile.model_validate_json(Path(profile_path).read_bytes())
            if profile_path
            else None
        )
        with engine.connect() as c:
            if profile is None:
                verify_database(c, settings)
            else:
                verify_database_identity(c, settings)
        value = (
            {} if args.command_file is None else json.loads(Path(args.command_file).read_bytes())
        )
        if args.command == "execution-policy":
            cas = LocalCAS(settings.storage_path / "objects")
            policies = ExecutionPolicyStore(engine, cas, "TEST", redactor)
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
        run = args.run_id

        def execute(
            session: ActiveSession | None = None, files: MaintenanceFiles | None = None
        ) -> dict[str, Any]:
            nonlocal run

            @contextmanager
            def transaction() -> Iterator[Connection]:
                if profile is None or session is None:
                    raise ValueError("Managed execution transaction needs a verified session")
                with evidence_write_permit(engine, profile, session) as permit:
                    yield permit.connection

            cas = (
                MaintenanceReadOnlyCAS(settings.storage_path / "objects")
                if profile is not None
                else LocalCAS(settings.storage_path / "objects")
            )
            policies = ExecutionPolicyStore(engine, cas, "TEST", redactor)
            plans = build_plan_store(engine, cas, clock, logger, redactor)
            approvals = ApprovalStore(
                engine,
                cas,
                "TEST",
                plans,
                ApprovalPolicyStore(engine, cas, "TEST", redactor),
                redactor,
            )
            cap = ExecutionStore(
                engine, "TEST", approvals, MarketCapability(cas, "TEST"), policies, redactor
            )
            store = PostgresRuntime(
                engine,
                "TEST",
                definitions=frozenset({DEFINITION}),
                capabilities={OPERATION: cap},
                write_transaction=transaction if profile is not None else None,
            )
            if args.command == "execution-assess":
                run = store.admit_operation(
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
            if run is None or store.status(run)["definition"] != DEFINITION:
                raise ValueError("Exact rejection-stage run required")
            if args.command != "execution-status":
                runtime = Runtime(store)
                if profile is not None:
                    status = advance_managed_owner(runtime, store, run, clock, args.limit)
                else:
                    for _ in range(args.limit):
                        if runtime.tick(run, clock.now(), Event()) is None:
                            break
                    status = store.status(run)
            else:
                status = store.status(run)
            results = cap.inspect(run)
            return {
                "workflow": status,
                "execution_success": False,
                "fill_count": 0,
                "assessments": results,
            }

        output = (
            execute()
            if profile is None
            else run_managed_owner(
                engine, settings, secrets, profile, DEFINITION, OPERATION, execute
            )
        )
        print(json.dumps(output, default=str))
        return 3 if output["workflow"]["state"] == "SUCCEEDED" else 2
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
