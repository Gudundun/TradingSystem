"""Adopted T13 TEST entry points. No real authority, trading or production defaults."""

import argparse
import io
import json
import sys
from pathlib import Path
from threading import Event
from typing import Any

from trading_system.approval.authorization.infrastructure import ApprovalStore
from trading_system.approval.contracts import DEFINITION, OPERATION
from trading_system.approval.infrastructure import DisplayStore
from trading_system.approval.wait.infrastructure import WaitStore
from trading_system.de.market.infrastructure import MarketCapability
from trading_system.governance.approval.infrastructure import (
    ApprovalPolicyStore,
    ReplanningApprovalPolicyStore,
    TargetApprovalPolicyStore,
)
from trading_system.governance.approval_policy import METHOD, ApprovalParameters
from trading_system.governance.target_approval_policy import (
    REPLANNING_METHOD,
    TARGET_METHOD,
    ReplanningApprovalParameters,
    TargetApprovalParameters,
)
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


def approval_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    runtime_command = args.command in {"approval-status", "approval-resume"}
    if not runtime_command and args.command_file is None:
        parser.error("Explicit --command-file with exact plan_ref or display_ref required")
    engine = None
    clock, secrets = SystemClock(), EnvironmentSecrets()
    redactor = SecretRedactor()
    logger = StructuredLogger(sys.stderr, clock, redactor)
    try:
        settings = load_settings()
        if settings.environment.value != "TEST":
            raise ValueError("Synthetic TEST required")
        redactor = SecretRedactor((secrets.get("TS_DB_PASSWORD"),))
        logger = StructuredLogger(sys.stderr, clock, redactor)
        engine = open_engine(settings, secrets)
        with engine.connect() as c:
            verify_database(c, settings)
        cas = LocalCAS(settings.storage_path / "objects")
        plans = build_plan_store(engine, cas, clock, logger, redactor)
        cap = DisplayStore(engine, cas, "TEST", plans, redactor)
        policies = ApprovalPolicyStore(engine, cas, "TEST", redactor)
        authority = ApprovalStore(
            engine, cas, "TEST", plans, policies, redactor, calendars=MarketCapability(cas, "TEST")
        )
        value = {} if runtime_command else json.loads(Path(args.command_file).read_bytes())
        if args.command.startswith("approval-wait-"):
            waits = WaitStore(authority)
            if args.command == "approval-wait-submit":
                result = waits.submit(value)
            elif args.command == "approval-wait-cancel":
                result = waits.cancel(value)
            elif args.command == "approval-wait-status":
                if set(value) != {"wait_id"}:
                    raise ValueError("Exact wait identity required")
                result = waits.status(value["wait_id"])
            else:
                if any(
                    x is None
                    for x in (
                        args.max_attempts,
                        args.elapsed_seconds,
                        args.lease_seconds,
                        args.backoff_seconds,
                    )
                ):
                    raise ValueError("Explicit original Workflow execution budgets required")

                def admit_wait(adapter: ApprovalStore, command: dict[str, Any]) -> str:
                    store = PostgresRuntime(
                        waits.engine,
                        "TEST",
                        definitions=frozenset({DEFINITION}),
                        capabilities={OPERATION: adapter},
                    )
                    return store.admit_operation(
                        "approval-wait:" + value["wait_id"],
                        DEFINITION,
                        OPERATION,
                        command,
                        ExecutionPolicy(
                            args.max_attempts,
                            args.elapsed_seconds,
                            args.lease_seconds,
                            args.backoff_seconds,
                        ),
                        clock.now(),
                    )

                result = waits.dispose(value, admit_wait)
            print(json.dumps(result, default=str))
        elif args.command == "approval-display":
            if set(value) != {"plan_ref"}:
                raise ValueError("Only exact Plan ref accepted")

            def emit(output: str) -> None:
                # Record the exact text without an unbound extra newline.
                if not isinstance(sys.stdout, io.TextIOWrapper):
                    raise ValueError("Verifiable UTF-8 CLI stream required")
                sys.stdout.reconfigure(encoding="utf-8", newline="\n")
                sys.stdout.write(output)
                sys.stdout.flush()

            result = cap.display(value["plan_ref"], emit)
            print("\n" + json.dumps({"receipt": result}, ensure_ascii=True), flush=True)
        elif args.command == "approval-display-status":
            if set(value) != {"display_ref"} or value["display_ref"]["version"] != "1":
                raise ValueError("Exact display ref required")
            print(json.dumps(cap.read(value["display_ref"]["object_id"]), ensure_ascii=True))
        elif args.command in {
            "approval-policy",
            "approval-target-policy",
            "approval-replanning-policy",
        }:
            replanning = args.command == "approval-replanning-policy"
            target = args.command == "approval-target-policy"
            if target:
                policies = TargetApprovalPolicyStore(engine, cas, "TEST", redactor)
            if replanning:
                policies = ReplanningApprovalPolicyStore(engine, cas, "TEST", redactor)
            action = value["action"]
            actor = {"actor": local_principal(), "reason": value["reason"]}
            if action == "register":
                if set(value) != {"action", "version", "parameters", "reason"}:
                    raise ValueError("Exact policy registration required")
                parameter_type = (
                    ReplanningApprovalParameters
                    if replanning
                    else TargetApprovalParameters
                    if target
                    else ApprovalParameters
                )
                parameters = parameter_type.model_validate_json(json.dumps(value["parameters"]))
                if parameters.local_principal != local_principal():
                    raise ValueError("Policy must bind this process OS principal")
                policies.register(
                    value["version"],
                    parameters,
                    method=REPLANNING_METHOD if replanning else TARGET_METHOD if target else METHOD,
                    **actor,
                )
            elif action == "approve_test":
                if set(value) != {"action", "version", "reason"}:
                    raise ValueError("Exact TEST lifecycle action required")
                policies.approve_test(value["version"], **actor)
            else:
                if set(value) != {"action", "version", "reason", "expected_generation"}:
                    raise ValueError("Exact TEST lifecycle action and generation required")
                if action == "activate_test":
                    policies.activate_test(
                        value["version"], expected_generation=value["expected_generation"], **actor
                    )
                elif action == "revoke_test":
                    policies.revoke_test(
                        value["version"], expected_generation=value["expected_generation"], **actor
                    )
                else:
                    raise ValueError("Unknown TEST policy lifecycle action")
            head = policies.head()
            print(json.dumps({"head": None if head is None else head.model_dump(mode="json")}))
        elif args.command in {"approval-revoke", "approval-check", "approval-audit"}:
            required = (
                {"decision_ref", "revocation_id", "reason"}
                if args.command == "approval-revoke"
                else {"decision_ref", "expected"}
            )
            if args.command == "approval-audit":
                required = {"decision_ref"}
            if set(value) != required or value["decision_ref"]["version"] != "1":
                raise ValueError("Exact decision reference and operation fields required")
            identity = value["decision_ref"]["object_id"]
            if args.command == "approval-revoke":
                result = authority.revoke(identity, value["revocation_id"], value["reason"])
            elif args.command == "approval-audit":
                result = authority.audit(identity)
            else:
                with engine.begin() as c:
                    result = authority.authorize(c, identity, value["expected"])
            print(json.dumps(result, default=str))
        else:
            store = PostgresRuntime(
                engine,
                "TEST",
                definitions=frozenset({DEFINITION}),
                capabilities={OPERATION: authority},
            )
            run = args.run_id
            if args.command in {"approval-human", "approval-auto"}:
                expected_path = "HUMAN" if args.command == "approval-human" else "AUTO"
                if value.get("path") != expected_path:
                    raise ValueError("Independent approval entry point path mismatch")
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
                    raise ValueError("Explicit key and execution budgets required")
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
                raise ValueError("Exact approval workflow required")
            if args.command != "approval-status":
                if args.limit is None or args.limit < 1:
                    raise ValueError("Explicit positive --limit required")
                for _ in range(args.limit):
                    if Runtime(store).tick(run, clock.now(), Event()) is None:
                        break
            status = store.status(run)
            print(json.dumps({**status, "artifacts": authority.inspect(run)}, default=str))
            return 0 if status["state"] == "SUCCEEDED" else 2
        return 0
    except Exception:
        logger.emit(
            "approval",
            args.command,
            TraceContext("approval-cli"),
            failure_category="APPROVAL_COMMAND_FAILED",
        )
        print(json.dumps({"ok": False, "failure_category": "APPROVAL_COMMAND_FAILED"}))
        return 1
    finally:
        if engine is not None:
            engine.dispose()
