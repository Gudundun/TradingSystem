"""Main composition root: explicit stale request -> Decision -> PC&R, never Approval."""

import argparse
import json
import sys
from pathlib import Path
from threading import Event
from typing import Any, cast

from sqlalchemy import text

from trading_system.approval.authorization.infrastructure import ApprovalStore
from trading_system.de.market.infrastructure import MarketCapability
from trading_system.de.opening.infrastructure import OpeningStore
from trading_system.decision.contracts import DEFINITION as DECISION_DEF
from trading_system.decision.contracts import OPERATION as DECISION_OP
from trading_system.decision.infrastructure import DecisionStore
from trading_system.execution.fill.infrastructure import FillStore
from trading_system.governance.approval.infrastructure import ApprovalPolicyStore
from trading_system.governance.execution.infrastructure import ExecutionPolicyStore
from trading_system.pcr.contracts import DEFINITION as PCR_DEF
from trading_system.pcr.contracts import OPERATION as PCR_OP
from trading_system.pcr.infrastructure import PlanStore
from trading_system.platform.cas import LocalCAS
from trading_system.platform.clock import SystemClock
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine, verify_database
from trading_system.platform.observability import StructuredLogger
from trading_system.platform.secrets import EnvironmentSecrets, SecretRedactor
from trading_system.thesis_cli import build_plan_store
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy
from trading_system.workflow.infrastructure import PostgresRuntime
from trading_system.workflow.reevaluation.infrastructure import ReevaluationStore
from trading_system.workflow.reevaluation_contracts import DEFINITION, OPERATION


class ReevaluationRunner:
    """Bounded orchestration over the existing T02 and domain ports."""

    def __init__(self, main: ReevaluationStore, decisions: DecisionStore, plans: PlanStore) -> None:
        self.main, self.decisions, self.plans = main, decisions, plans
        self.runtime = PostgresRuntime(
            main.engine,
            "TEST",
            definitions=frozenset({DEFINITION, DECISION_DEF, PCR_DEF}),
            capabilities={OPERATION: main, DECISION_OP: decisions, PCR_OP: plans},
        )
        self.clock = SystemClock()

    def advance(self, run: str, budget: ExecutionPolicy, limit: int) -> dict[str, Any]:
        if limit < 1 or self.runtime.status(run)["definition"] != DEFINITION:
            raise ValueError("Exact reevaluation run and explicit positive limit required")
        remaining = limit
        for stage, definition, operation in (
            ("MAIN", DEFINITION, OPERATION),
            ("DECISION", DECISION_DEF, DECISION_OP),
            ("PCR", PCR_DEF, PCR_OP),
        ):
            child = run
            if stage != "MAIN":
                status = self.runtime.status(run)
                identity = status["requests"][0]["result_ref"]
                route = self.main.route(identity, stage, budget)
                child = self.runtime.admit_operation(
                    route["intake_key"],
                    definition,
                    operation,
                    route["inputs"],
                    budget,
                    self.clock.now(),
                )
            while remaining > 0 and self.runtime.status(child)["state"] != "SUCCEEDED":
                remaining -= 1
                if Runtime(self.runtime).tick(child, self.clock.now(), Event()) is None:
                    break
            if self.runtime.status(child)["state"] != "SUCCEEDED":
                break
            if stage == "DECISION" and self.status(run)["business_outcome"] == "NO_ACTION":
                break
        return self.status(run)

    def status(self, run: str) -> dict[str, Any]:
        status = self.runtime.status(run)
        if status["definition"] != DEFINITION:
            raise ValueError("Exact reevaluation workflow required")
        identity = status["requests"][0]["result_ref"]
        result: dict[str, Any] = {
            "workflow": status,
            "reevaluation": None,
            "stages": {},
            "plan": None,
            "decision": None,
            "business_completed": False,
            "business_outcome": "PENDING",
            "new_authorization": None,
            "real_investment_eligibility": "UNKNOWN",
        }
        if identity is None:
            return result
        with self.main.engine.begin() as c:
            result["reevaluation"] = record = self.main.read_in(c, identity)
            for stage in ("DECISION", "PCR"):
                route = c.execute(
                    text("""SELECT intake_key FROM workflow.reevaluation_routes
                    WHERE reevaluation_id=:id AND stage=:stage"""),
                    {"id": identity, "stage": stage},
                ).scalar_one_or_none()
                if route is not None:
                    child = c.scalar(
                        text("SELECT id FROM workflow.runs WHERE intake_key=:key"), {"key": route}
                    )
                    result["stages"][stage] = None if child is None else self.runtime.status(child)
            pcr = result["stages"].get("PCR")
            decision = result["stages"].get("DECISION")
            if decision is not None and decision["state"] == "SUCCEEDED":
                result["decision"] = self.main.decision_in(c, identity)
                if result["decision"]["business_outcome"] == "NO_ACTION":
                    result.update(business_completed=True, business_outcome="NO_ACTION")
            if pcr is not None and pcr["state"] == "SUCCEEDED":
                command = record["command"]["construction"]
                result["plan"] = self.plans.read(
                    c,
                    {
                        "object_id": command["plan_id"],
                        "version": str(command["expected_base_version"]["plan_version"] + 1),
                    },
                )
                result.update(business_completed=True, business_outcome="PLAN_FORMED")
        return result


def reevaluation_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    submitting, status_only = args.command == "reevaluation-submit", args.command.endswith("status")
    if submitting and args.command_file is None:
        parser.error("Explicit exact SYNTHETIC reevaluation command required")
    engine = None
    try:
        settings, secrets, clock = load_settings(), EnvironmentSecrets(), SystemClock()
        if settings.environment.value != "TEST":
            raise ValueError("Only TEST SHADOW reevaluation supported")
        redactor = SecretRedactor((secrets.get("TS_DB_PASSWORD"),))
        logger = StructuredLogger(sys.stderr, clock, redactor)
        engine = open_engine(settings, secrets)
        with engine.connect() as c:
            verify_database(c, settings)
        cas = LocalCAS(settings.storage_path / "objects")
        plans = build_plan_store(engine, cas, clock, logger, redactor)
        decisions = cast(DecisionStore, plans.candidates)
        approvals = ApprovalStore(
            engine,
            cas,
            "TEST",
            plans,
            ApprovalPolicyStore(engine, cas, "TEST", redactor),
            redactor,
            calendars=MarketCapability(cas, "TEST"),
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
        main = ReevaluationStore(engine, "TEST", fills, plans, decisions, redactor)
        runner = ReevaluationRunner(main, decisions, plans)
        run = args.run_id
        budget = None
        if not status_only:
            if any(
                x is None
                for x in (
                    args.max_attempts,
                    args.elapsed_seconds,
                    args.lease_seconds,
                    args.backoff_seconds,
                    args.limit,
                )
            ):
                raise ValueError("Explicit technical budgets and limit required")
            budget = ExecutionPolicy(
                args.max_attempts, args.elapsed_seconds, args.lease_seconds, args.backoff_seconds
            )
        if submitting:
            if args.key is None or budget is None:
                raise ValueError("Explicit intake identity required")
            run = runner.runtime.admit_operation(
                args.key,
                DEFINITION,
                OPERATION,
                json.loads(Path(args.command_file).read_bytes()),
                budget,
                clock.now(),
            )
        if run is None:
            raise ValueError("Explicit run required")
        result = (
            runner.status(run)
            if status_only
            else runner.advance(run, cast(ExecutionPolicy, budget), args.limit)
        )
        print(json.dumps(result, default=str))
        return 0 if result["business_completed"] else 2
    except Exception:
        print(json.dumps({"ok": False, "failure_category": "REEVALUATION_COMMAND_FAILED"}))
        return 1
    finally:
        if engine is not None:
            engine.dispose()
