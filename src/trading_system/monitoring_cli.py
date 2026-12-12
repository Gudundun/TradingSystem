"""Public bounded TEST entry: Owner facts -> Trigger -> Main -> ordinary NO_ACTION."""

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path
from threading import Event
from typing import Any

from sqlalchemy import create_engine, text

from trading_system.de.market.infrastructure import MarketCapability
from trading_system.de.verified.infrastructure import VerifiedCapability
from trading_system.decision.contracts import DEFINITION as DECISION_DEF
from trading_system.decision.contracts import DecisionCommand
from trading_system.decision.infrastructure import DecisionHistoryReader, DecisionStore
from trading_system.governance.contracts import METHOD
from trading_system.governance.evaluator import evaluate_scope
from trading_system.governance.infrastructure import GovernanceStore, ScopePolicyHistoryReader
from trading_system.model.infrastructure import GatewayCapability, GatewayHistoryReader
from trading_system.monitoring.contracts import ProducerRegistry, TriggerHistoryReader
from trading_system.monitoring.infrastructure import MonitoringStore
from trading_system.platform.cas import LocalCAS
from trading_system.platform.clock import SystemClock
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine, verify_database
from trading_system.platform.observability import StructuredLogger
from trading_system.platform.secrets import EnvironmentSecrets, SecretRedactor
from trading_system.portfolio.infrastructure import PortfolioStore
from trading_system.research.infrastructure import ResearchHistoryReader, ResearchStore
from trading_system.thesis.infrastructure import ThesisHistoryReader, ThesisStore
from trading_system.thesis.valuation_store.infrastructure import (
    ValuationHistoryReader,
    ValuationStore,
)
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import (
    REPLAY_ROLE,
    ExecutionPolicy,
    ExpiredMonitoringParent,
    IntakeLookup,
)
from trading_system.workflow.infrastructure import PostgresRuntime
from trading_system.workflow.monitoring.infrastructure import (
    CHILD_OPERATION,
    DEFINITION,
    OPERATION,
    MonitoredDecision,
    MonitoringMain,
    MonitoringMainHistoryReader,
    intake,
)
from trading_system.workflow.replay.infrastructure import ReplayCapability, ReplayRunner
from trading_system.workflow.scheduler import ScheduleDefinition
from trading_system.workflow.scheduling.infrastructure import Scheduler, ScheduleStore


def _monitoring_main_history(
    cas: LocalCAS, monitoring: TriggerHistoryReader, redactor: SecretRedactor
) -> MonitoringMainHistoryReader:
    """Compose lock-free Owner history readers for READ ONLY PostgreSQL Replay transactions."""
    scope = ScopePolicyHistoryReader(cas, "TEST", redactor)
    research = ResearchHistoryReader(
        cas,
        "TEST",
        VerifiedCapability(cas, "TEST"),
        scope,
        GatewayHistoryReader(cas, "TEST", redactor),
        redactor,
    )
    thesis = ThesisHistoryReader(cas, "TEST", research, scope, redactor)
    decisions = DecisionHistoryReader(
        cas, "TEST", thesis, ValuationHistoryReader(thesis, "FINALIZE"), scope, redactor
    )
    return MonitoringMainHistoryReader(monitoring, decisions, redactor)


class MonitoringRunner:
    def __init__(self, main: MonitoringMain) -> None:
        self.main, self.clock = main, SystemClock()
        self.runtime = PostgresRuntime(
            main.engine,
            "TEST",
            definitions=frozenset({DEFINITION, DECISION_DEF}),
            capabilities={OPERATION: main, CHILD_OPERATION: MonitoredDecision(main)},
        )

    def submit(
        self,
        command: dict[str, Any],
        budget: ExecutionPolicy,
        *,
        admit_before: datetime | None = None,
    ) -> str:
        parsed = self.main._parse(command)
        return self.runtime.admit_operation(
            intake(parsed.trigger_ref.object_id, "MAIN"),
            DEFINITION,
            OPERATION,
            command,
            budget,
            self.clock.now(),
            admit_before=admit_before,
        )

    def lookup(self, command: dict[str, Any], budget: ExecutionPolicy) -> IntakeLookup:
        parsed = self.main._parse(command)
        return self.runtime.lookup_operation(
            intake(parsed.trigger_ref.object_id, "MAIN"), DEFINITION, OPERATION, command, budget
        )

    def recover_scheduled(
        self, run: str, command: dict[str, Any], budget: ExecutionPolicy, steps: int
    ) -> dict[str, Any]:
        blocked = self.runtime.recover(
            self.clock.now(),
            run_id=run,
            expired_parent=ExpiredMonitoringParent(run, command, budget),
        )
        if run in blocked:
            return self.status(run)
        return self.advance(run, budget, steps, targeted_recovery=True)

    def run_observation(
        self,
        monitoring: MonitoringStore,
        inputs: dict[str, Any],
        budget: ExecutionPolicy,
        limit: int,
    ) -> dict[str, Any]:
        """Main composition wires a new Trigger to its explicit ordinary Decision inputs.

        Only the causal technical identity is generated here. Main never infers
        a Decision declaration, business outcome, Policy or Thesis from prices.
        """
        if set(inputs) != {"observation", "decision"} or "decision_id" in inputs["decision"]:
            raise ValueError(
                "Explicit Observation and Decision inputs without a technical id required"
            )
        declaration = DecisionCommand.model_validate_json(
            json.dumps({**inputs["decision"], "decision_id": "monitoring-decision:pending"})
        )
        if declaration.outcome != "NO_ACTION" or limit < 1:
            raise ValueError("Only explicit NO_ACTION and positive limit supported")
        observed = monitoring.observe(inputs["observation"])
        trigger = observed["trigger"]
        if trigger is None:
            return {**observed, "business_completed": False, "business_outcome": "NO_TRIGGER"}
        decision = declaration.model_dump(mode="json")
        decision["decision_id"] = "monitoring-decision:" + trigger["trigger_ref"]["object_id"]
        run = self.submit(
            {
                "contract_version": DEFINITION,
                "trigger_ref": trigger["trigger_ref"],
                "decision": decision,
            },
            budget,
        )
        return {**observed, **self.advance(run, budget, limit)}

    def advance(
        self, run: str, budget: ExecutionPolicy, limit: int, *, targeted_recovery: bool = False
    ) -> dict[str, Any]:
        if limit < 1 or self.runtime.status(run)["definition"] != DEFINITION:
            raise ValueError("Explicit Monitoring run and positive limit required")
        remaining = limit
        child = run
        for stage in ("MAIN", "DECISION"):
            if stage == "DECISION":
                identity = self.runtime.status(run)["requests"][0]["result_ref"]
                with self.main.engine.begin() as c:
                    inputs = self.main.child_inputs(c, identity)
                child = self.runtime.admit_operation(
                    intake(identity, "DECISION"),
                    DECISION_DEF,
                    CHILD_OPERATION,
                    inputs,
                    budget,
                    self.clock.now(),
                )
            while remaining > 0 and self.runtime.status(child)["state"] != "SUCCEEDED":
                remaining -= 1
                if (
                    Runtime(self.runtime).tick(
                        child, self.clock.now(), Event(), targeted_recovery=targeted_recovery
                    )
                    is None
                ):
                    break
            if self.runtime.status(child)["state"] != "SUCCEEDED":
                break
        return self.status(run)

    def status(self, run: str) -> dict[str, Any]:
        parent = self.runtime.status(run)
        if parent["definition"] != DEFINITION:
            raise ValueError("Exact Main Monitoring run required")
        result: dict[str, Any] = {
            "workflow": parent,
            "main": None,
            "decision_workflow": None,
            "decision": None,
            "business_completed": False,
            "business_outcome": "PENDING",
        }
        identity = parent["requests"][0]["result_ref"]
        if identity is not None:
            with self.main.engine.begin() as c:
                result["main"] = self.main.read_in(c, identity)
                child = c.scalar(
                    text("SELECT id FROM workflow.runs WHERE intake_key=:key"),
                    {"key": intake(identity, "DECISION")},
                )
                if child is not None:
                    result["decision_workflow"] = self.runtime.status(str(child))
                    if result["decision_workflow"]["state"] == "SUCCEEDED":
                        result["decision"] = self.main.decision_in(c, identity)
                        result.update(business_completed=True, business_outcome="NO_ACTION")
        return result


def _schedule_command(args: argparse.Namespace, scheduler: Scheduler) -> dict[str, Any]:
    if args.command_file is None or args.scheduler_mode is None:
        raise ValueError("Explicit scheduler mode and command file required")
    data = json.loads(Path(args.command_file).read_bytes())
    mode = args.scheduler_mode
    expected = {
        "register": {"definition"},
        "tick": {"definition", "work"},
        "startup": {"schedule_id", "work"},
        "reconcile": {"definition", "period_key"},
    }
    if not isinstance(data, dict) or set(data) != expected[mode]:
        raise ValueError("Unexpected schedule command fields")
    definition = None
    if mode != "startup":
        definition = ScheduleDefinition.model_validate_json(json.dumps(data["definition"]))
    if mode == "register" and definition is not None:
        registered = scheduler.register(definition)
        return {
            "schedule_id": definition.schedule_id,
            "version": definition.version,
            "registered_at": registered.isoformat(),
        }
    if mode == "reconcile" and definition is not None:
        return scheduler.reconcile(definition, data["period_key"])
    if any(
        x is None
        for x in (
            args.max_attempts,
            args.elapsed_seconds,
            args.lease_seconds,
            args.backoff_seconds,
            args.limit,
            args.scheduler_steps,
        )
    ):
        raise ValueError("Explicit scheduler budgets and limits required")
    budget = ExecutionPolicy(
        args.max_attempts, args.elapsed_seconds, args.lease_seconds, args.backoff_seconds
    )
    items = {date.fromisoformat(key): value for key, value in data["work"].items()}
    if len(items) != len(data["work"]):
        raise ValueError("Duplicate logical dates")
    if mode == "startup":
        return scheduler.startup(
            data["schedule_id"], items, budget, limit=args.limit, steps=args.scheduler_steps
        )
    assert definition is not None
    return scheduler.tick(definition, items, budget, limit=args.limit, steps=args.scheduler_steps)


def _run_replay(args: argparse.Namespace, runner: ReplayRunner) -> dict[str, Any]:
    if args.command == "replay-submit":
        if (
            args.command_file is None
            or args.run_id is not None
            or any(
                x is None
                for x in (
                    args.max_attempts,
                    args.elapsed_seconds,
                    args.lease_seconds,
                    args.backoff_seconds,
                )
            )
        ):
            raise ValueError("Replay submit requires an exact selection file and explicit budgets")
        budget = ExecutionPolicy(
            args.max_attempts, args.elapsed_seconds, args.lease_seconds, args.backoff_seconds
        )
        run = runner.submit(json.loads(Path(args.command_file).read_bytes()), budget)
        return runner.advance(run)
    if args.run_id is None or args.command_file is not None:
        raise ValueError("Replay status or resume requires an exact Replay run")
    return (
        runner.status(args.run_id)
        if args.command == "replay-status"
        else runner.advance(args.run_id)
    )


def monitoring_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    engine = None
    writer = None
    try:
        if args.producer_registry is None:
            raise ValueError("Explicit versioned Portfolio Producer registry required")
        registry = ProducerRegistry.model_validate_json(Path(args.producer_registry).read_bytes())
        settings, secrets, clock = load_settings(), EnvironmentSecrets(), SystemClock()
        if settings.environment.value != "TEST":
            raise ValueError("Monitoring supports TEST only")
        replay = args.command.startswith("replay-")
        owner_secret = secrets.get("TS_DB_PASSWORD")
        writer_secret = secrets.get("TS_DB_REPLAY_PASSWORD") if replay else None
        redactor = SecretRedactor(
            (owner_secret,) if writer_secret is None else (owner_secret, writer_secret)
        )
        logger = StructuredLogger(sys.stderr, clock, redactor)
        engine = open_engine(settings, secrets)
        with engine.connect() as c:
            verify_database(c, settings)
        cas = LocalCAS(settings.storage_path / "objects")
        governance = GovernanceStore(engine, cas, "TEST", {METHOD: evaluate_scope}, redactor)
        research = ResearchStore(
            engine,
            cas,
            "TEST",
            VerifiedCapability(cas, "TEST"),
            governance,
            GatewayCapability(engine, cas, "TEST", clock, logger, redactor),
            redactor,
        )
        thesis = ThesisStore(engine, cas, "TEST", research, governance, redactor)
        decisions = DecisionStore(
            engine, cas, "TEST", thesis, ValuationStore(thesis, "FINALIZE"), governance, redactor
        )
        markets = MarketCapability(cas, "TEST")
        portfolio = PortfolioStore(engine, "TEST")
        monitoring = MonitoringStore(
            engine,
            markets,
            portfolio,
            registry,
            redactor,
        )
        main = MonitoringMain(engine, monitoring, decisions, redactor, portfolio=portfolio)
        if replay:
            assert writer_secret is not None
            writer = create_engine(
                engine.url.set(username=REPLAY_ROLE, password=writer_secret.get_secret_value()),
                hide_parameters=True,
                connect_args={"connect_timeout": 3},
            )
            replay_result = _run_replay(
                args,
                ReplayRunner(
                    writer,
                    ReplayCapability(
                        main,
                        monitoring,
                        redactor,
                        history=_monitoring_main_history(cas, monitoring, redactor),
                    ),
                ),
            )
            print(json.dumps(replay_result, default=str))
            return 0 if replay_result["workflow"]["state"] == "SUCCEEDED" else 2
        runner = MonitoringRunner(main)
        if args.command == "scheduler-tick":
            result = _schedule_command(
                args,
                Scheduler(ScheduleStore(engine), markets, monitoring, runner, redactor, portfolio),
            )
            print(json.dumps(result))
            return 0
        if args.command == "monitoring-observe":
            if args.command_file is None:
                raise ValueError("Explicit Observation command required")
            print(json.dumps(monitoring.observe(json.loads(Path(args.command_file).read_bytes()))))
            return 0
        if args.command == "monitoring-status":
            if args.run_id is None:
                raise ValueError("Explicit Main run required")
            result = runner.status(args.run_id)
        else:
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
                raise ValueError("Explicit budgets and limit required")
            budget = ExecutionPolicy(
                args.max_attempts, args.elapsed_seconds, args.lease_seconds, args.backoff_seconds
            )
            if args.command == "monitoring-run":
                if args.command_file is None:
                    raise ValueError("Explicit Observation and Decision input file required")
                result = runner.run_observation(
                    monitoring, json.loads(Path(args.command_file).read_bytes()), budget, args.limit
                )
                print(json.dumps(result, default=str))
                return 0 if result["business_completed"] else 2
            run = args.run_id
            if args.command == "monitoring-submit":
                if args.command_file is None:
                    raise ValueError("Explicit Main Monitoring command required")
                run = runner.submit(json.loads(Path(args.command_file).read_bytes()), budget)
            if run is None:
                raise ValueError("Explicit Main run required")
            result = runner.advance(run, budget, args.limit)
        print(json.dumps(result, default=str))
        return 0 if result["business_completed"] else 2
    except Exception:
        category = (
            "SCHEDULER_COMMAND_FAILED"
            if args.command == "scheduler-tick"
            else "REPLAY_COMMAND_FAILED"
            if args.command.startswith("replay-")
            else "MONITORING_COMMAND_FAILED"
        )
        print(json.dumps({"ok": False, "failure_category": category}))
        return 1
    finally:
        if writer is not None:
            writer.dispose()
        if engine is not None:
            engine.dispose()
