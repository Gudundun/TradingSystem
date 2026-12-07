"""Offline Plan-history dependency readers for the Learning Owner.

The fake connection below only records the exact SQL emitted by the real
Owner replay methods. It is not PostgreSQL evidence, and the synthetic rows
are not real Decision, Planning, Portfolio or Market authority.
"""

import hashlib
import inspect
import json
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy.exc import NoResultFound

from trading_system.de.market.infrastructure import MarketCapability
from trading_system.de.verified.infrastructure import VerifiedCapability
from trading_system.decision import infrastructure as decision_infrastructure
from trading_system.decision.contracts import DEFINITION, DecisionCommand
from trading_system.decision.infrastructure import DecisionHistoryReader, DecisionStore
from trading_system.governance.execution.infrastructure import ExecutionPolicyHistoryReader
from trading_system.governance.infrastructure import ScopePolicyHistoryReader
from trading_system.governance.portfolio.infrastructure import PortfolioPolicyHistoryReader
from trading_system.model.infrastructure import GatewayHistoryReader
from trading_system.pcr.infrastructure import PlanHistoryReader
from trading_system.platform.cas import IntegrityError, LocalCAS
from trading_system.platform.secrets import SecretRedactor
from trading_system.portfolio.infrastructure import PortfolioHistoryReader
from trading_system.portfolio.ledger.infrastructure import digest
from trading_system.portfolio.planning.infrastructure import (
    PlanningSnapshotHistoryReader,
    PlanningStore,
)
from trading_system.research.infrastructure import ResearchHistoryReader
from trading_system.thesis.infrastructure import ThesisHistoryReader
from trading_system.thesis.valuation_store.infrastructure import ValuationHistoryReader

DECISION_ID = "decision-1"
SNAPSHOT_ID = "snapshot-1"
PROPOSAL_ID = DECISION_ID + ":proposal"
PROPOSAL_REF = {"object_id": PROPOSAL_ID, "version": "1"}
EVALUATED_AT = "2026-12-07T08:00:00+00:00"
GENERATED = datetime(2026, 12, 7, 8, 0, 5, tzinfo=UTC)
RUN = "run-1"
REQUEST = "request-1"
ATTEMPT = "attempt-1"

STATE_REF = {"object_id": "portfolio-1", "version": 2}
MARKET_REF = {"object_id": "market-1", "version": "1"}
PLANNING_REF = {"object_id": "planning-1", "version": "1"}


class _Mappings:
    def __init__(self, row: dict[str, Any] | None) -> None:
        self._row = row

    def one(self) -> dict[str, Any]:
        if self._row is None:
            raise NoResultFound("No row was found when one was required")
        return self._row


class _Result:
    def __init__(self, row: dict[str, Any] | None) -> None:
        self._row = row

    def mappings(self) -> _Mappings:
        return _Mappings(self._row)


class _Connection:
    def __init__(
        self,
        *,
        result: dict[str, Any] | None = None,
        snapshot: dict[str, Any] | None = None,
        proposal: dict[str, Any] | None = None,
    ) -> None:
        self.result = result
        self.snapshot = snapshot
        self.proposal = proposal
        self.candidate_decision: str | None = DECISION_ID
        self.statements: list[str] = []

    def execute(self, statement: object, parameters: object = None) -> _Result:
        sql = str(statement)
        self.statements.append(sql)
        if "FROM decision.results r" in sql:
            return _Result(self.result)
        if "FROM decision.snapshots" in sql:
            return _Result(self.snapshot)
        raise AssertionError(f"unexpected SQL: {sql}")

    def scalar(self, statement: object, parameters: object = None) -> Any:
        sql = str(statement)
        self.statements.append(sql)
        if "SELECT content FROM decision.proposals WHERE decision_id" in sql:
            return self.proposal
        if "SELECT decision_id FROM decision.proposals WHERE id" in sql:
            return self.candidate_decision
        raise AssertionError(f"unexpected scalar SQL: {sql}")


class _CAS:
    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = objects
        self.reads: list[str] = []

    def read(self, key: str) -> bytes:
        self.reads.append(key)
        return self.objects[key]

    def put_bytes(self, value: bytes) -> str:
        raise AssertionError("history reader must not write CAS")


class _Theses:
    def __init__(self, thesis: dict[str, Any]) -> None:
        self.thesis = thesis
        self.calls: list[bool] = []

    def read(
        self, transaction: object, ref: dict[str, Any], *, historical: bool = False
    ) -> dict[str, Any]:
        self.calls.append(historical)
        return deepcopy(self.thesis)


class _Policies:
    def __init__(self, policy: dict[str, Any]) -> None:
        self.policy = policy
        self.calls: list[bool] = []

    def research_policy(
        self, transaction: object, ref: str, *, historical: bool = False
    ) -> dict[str, Any]:
        self.calls.append(historical)
        return deepcopy(self.policy)


def _encoded(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def _command() -> DecisionCommand:
    return DecisionCommand.model_validate_json(
        json.dumps(
            {
                "provenance": "SYNTHETIC_TEST",
                "decision_id": DECISION_ID,
                "thesis_ref": {"object_id": "thesis-1", "version": "1"},
                "valuation_branch_ref": None,
                "policy_context_ref": {"object_id": "policy-1", "version": "1"},
                "portfolio_context": {
                    "context_ref": {"object_id": "context-1", "version": "1"},
                    "kind": "SYNTHETIC_NON_PORTFOLIO_STATE",
                    "description": "Synthetic context only",
                },
                "declaration": {
                    "kind": "SYNTHETIC_OPERATOR_ASSERTION",
                    "actor": "TEST:operator",
                    "readiness": "READY",
                    "support": ["Synthetic case"],
                    "counter_evidence": [],
                    "challenge_checked": True,
                    "basis_refs": [{"object_id": "evidence-1", "version": "1"}],
                    "business_reason": "Synthetic opportunity",
                },
                "outcome": "PROPOSAL",
                "expires_at": "2026-12-08T08:00:00+00:00",
                "candidate": {
                    "contract_version": "decision.candidate@1",
                    "applicability": "SYNTHETIC_TEST_ONLY",
                    "instrument": "002594.SZ",
                    "direction": "BUY",
                    "thesis_ref": {"object_id": "thesis-1", "version": "1"},
                    "valuation_refs": [],
                    "conviction": "MEDIUM",
                    "confidence": "LOW",
                    "expires_at": "2026-12-08T08:00:00+00:00",
                    "key_unknowns": ["Synthetic hypothesis"],
                    "invalidation_conditions": ["Synthetic catalyst withdrawn"],
                    "rationale": "Explicit synthetic case",
                    "portfolio_context_ref": {"object_id": "context-1", "version": "1"},
                    "policy_context_ref": {"object_id": "policy-1", "version": "1"},
                },
            }
        )
    )


def _thesis() -> dict[str, Any]:
    return {
        "input_dimensions": {"scope": {"instrument": "002594.SZ"}},
        "policy": {
            "evaluation_ref": {"object_id": "policy-eval", "version": "1"},
            "evaluated_at": EVALUATED_AT,
        },
    }


def _policy() -> dict[str, Any]:
    return {
        "policy_snapshot_ref": {"object_id": "policy-1", "version": "1"},
        "evaluated_at": EVALUATED_AT,
    }


def _evaluate(
    command: DecisionCommand,
    thesis: dict[str, Any],
    valuation: dict[str, Any] | None,
    policy: dict[str, Any],
) -> dict[str, Any]:
    candidate = command.candidate
    assert candidate is not None
    return {
        "owner": "decision",
        "contract_version": "decision.result@1",
        "decision_ref": {"object_id": command.decision_id, "version": "1"},
        "business_outcome": command.outcome,
        "expires_at": command.expires_at.isoformat(),
        "upstream_status": {
            "validity": "SUPPORTED",
            "readiness": "UNKNOWN",
            "consumer_acceptance": "UNKNOWN",
            "real_strict_pit": "UNKNOWN",
            "investment_value": "UNKNOWN",
        },
        "proposal": {
            "owner": "decision",
            "contract_version": "decision.proposal@1",
            "proposal_ref": {"object_id": PROPOSAL_ID, "version": "1"},
            "executable": False,
            "candidate": candidate.model_dump(mode="json"),
        },
    }


def _frozen(command: DecisionCommand) -> dict[str, Any]:
    return {
        "command": command.model_dump(mode="json"),
        "thesis": _thesis(),
        "valuation": None,
        "policy": _policy(),
    }


def _content(command: DecisionCommand) -> dict[str, Any]:
    return {
        **_evaluate(command, _thesis(), None, _policy()),
        "input_snapshot_ref": {"object_id": SNAPSHOT_ID, "version": "1"},
        "workflow_run_id": RUN,
        "request_id": REQUEST,
        "attempt_id": ATTEMPT,
        "generated_at": GENERATED.isoformat(),
    }


def _chain(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[DecisionHistoryReader, _Connection, _CAS]:
    monkeypatch.setattr(decision_infrastructure, "evaluate", _evaluate)
    command = _command()
    raw = _encoded(_frozen(command))
    cas = _CAS({"snapshot-key": raw})
    connection = _Connection(
        result={
            "id": DECISION_ID,
            "snapshot_id": SNAPSHOT_ID,
            "content": _content(command),
            "run_id": RUN,
            "request_id": REQUEST,
            "attempt_id": ATTEMPT,
            "generated_at": GENERATED,
        },
        snapshot={
            "content_key": "snapshot-key",
            "content_hash": hashlib.sha256(raw).hexdigest(),
            "decision_id": DECISION_ID,
        },
        proposal=deepcopy(_content(command)["proposal"]),
    )
    reader = DecisionHistoryReader(
        cast(Any, cas),
        "TEST",
        _Theses(_thesis()),
        cast(Any, None),
        _Policies(_policy()),
        SecretRedactor(),
    )
    return reader, connection, cas


def test_decision_history_reader_is_engine_free_and_history_only() -> None:
    assert list(inspect.signature(DecisionHistoryReader).parameters) == [
        "cas",
        "environment",
        "theses",
        "valuations",
        "policies",
        "redactor",
    ]
    assert DecisionHistoryReader.definition == DEFINITION
    assert issubclass(DecisionStore, DecisionHistoryReader)
    assert DecisionStore.read is DecisionHistoryReader.read
    assert DecisionStore.read_candidate is DecisionHistoryReader.read_candidate
    assert list(inspect.signature(DecisionStore).parameters)[0] == "engine"
    for name in ("engine", "freeze", "validate", "publish", "publication", "result", "inspect"):
        assert not hasattr(DecisionHistoryReader, name)
    for name in (
        "freeze",
        "freeze_monitoring",
        "validate",
        "publish",
        "publication",
        "result",
        "inspect",
    ):
        assert callable(getattr(DecisionStore, name))


def test_decision_history_refuses_live_replay_before_reading() -> None:
    reader = DecisionHistoryReader(
        cast(Any, None),
        "TEST",
        cast(Any, None),
        cast(Any, None),
        cast(Any, None),
        SecretRedactor(),
    )
    connection = _Connection()
    ref = {"object_id": DECISION_ID, "version": "1"}
    with pytest.raises(ValueError, match="exact historical replay"):
        reader.read(connection, ref)
    with pytest.raises(ValueError, match="exact historical replay"):
        reader.read_candidate(connection, PROPOSAL_REF)
    with pytest.raises(ValueError, match="exact historical replay"):
        reader._load(  # noqa: SLF001 - exact historical entry under test
            cast(Any, connection), {"input_snapshot_ref": ref}
        )
    with pytest.raises(ValueError, match="exact historical replay"):
        reader._resolve(  # noqa: SLF001 - exact historical entry under test
            cast(Any, connection), _command()
        )
    assert connection.statements == []


def test_decision_replays_published_result_and_candidate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reader, connection, cas = _chain(monkeypatch)

    assert reader.read(connection, {"object_id": DECISION_ID, "version": "1"}, historical=True) == (
        _content(_command())
    )
    assert connection.statements[0].startswith("SELECT r.* FROM decision.results r")
    assert connection.statements[1].startswith("SELECT * FROM decision.snapshots")
    assert connection.statements[2].startswith(
        "SELECT content FROM decision.proposals WHERE decision_id"
    )
    assert cas.reads == ["snapshot-key"]

    candidate = reader.read_candidate(connection, PROPOSAL_REF, historical=True)
    assert candidate["candidate_ref"] == PROPOSAL_REF
    assert candidate["decision_ref"] == {"object_id": DECISION_ID, "version": "1"}
    assert candidate["candidate"]["instrument"] == "002594.SZ"
    assert candidate["expires_at"] == "2026-12-08T08:00:00+00:00"


def test_decision_replay_rejects_digest_proposal_and_candidate_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reader, connection, cas = _chain(monkeypatch)
    cas.objects["snapshot-key"] = b"{}"
    with pytest.raises(IntegrityError, match="Decision snapshot digest mismatch"):
        reader.read(connection, {"object_id": DECISION_ID, "version": "1"}, historical=True)

    reader, connection, _ = _chain(monkeypatch)
    connection.proposal = {"owner": "decision"}
    with pytest.raises(IntegrityError, match="Decision/Proposal replay mismatch"):
        reader.read(connection, {"object_id": DECISION_ID, "version": "1"}, historical=True)

    reader, connection, _ = _chain(monkeypatch)
    with pytest.raises(IntegrityError, match="Candidate container reference mismatch"):
        reader.read_candidate(
            connection, {"object_id": "other-proposal", "version": "1"}, historical=True
        )

    reader, connection, _ = _chain(monkeypatch)
    connection.candidate_decision = None
    with pytest.raises(ValueError, match="Exact published Candidate container unavailable"):
        reader.read_candidate(connection, PROPOSAL_REF, historical=True)


class _PlanningConnection:
    def __init__(self, row: dict[str, Any]) -> None:
        self.row = row
        self.statements: list[str] = []

    def execute(self, statement: object, parameters: object = None) -> _Result:
        self.statements.append(str(statement))
        return _Result(self.row)


class _States:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state
        self.calls: list[dict[str, Any]] = []

    def read(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(ref)
        return deepcopy(self.state)


class _Markets:
    def __init__(self, market: dict[str, Any]) -> None:
        self.market = market
        self.calls: list[dict[str, Any]] = []

    def read_snapshot(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(ref)
        return deepcopy(self.market)


def _planning_chain() -> tuple[
    PlanningSnapshotHistoryReader, _PlanningConnection, _States, _Markets
]:
    state = {
        "state_ref": STATE_REF,
        "owner": "PORTFOLIO",
        "environment": "TEST",
        "portfolio_mode": "SHADOW",
    }
    market = {"snapshot_ref": MARKET_REF, "published_at": EVALUATED_AT}
    body = {"state": state, "market": market, "created_at": EVALUATED_AT}
    identity = digest(body)
    connection = _PlanningConnection({"content": body, "content_hash": identity})
    states, markets = _States(state), _Markets(market)
    return (
        PlanningSnapshotHistoryReader(cast(Any, states), cast(Any, markets)),
        connection,
        states,
        markets,
    )


def test_planning_snapshot_history_reader_is_engine_free() -> None:
    assert list(inspect.signature(PlanningSnapshotHistoryReader).parameters) == [
        "states",
        "markets",
    ]
    assert list(inspect.signature(PlanningStore).parameters) == [
        "engine",
        "states",
        "markets",
        "effects",
    ]
    assert issubclass(PlanningStore, PlanningSnapshotHistoryReader)
    assert PlanningStore.read_snapshot is PlanningSnapshotHistoryReader.read_snapshot
    for name in ("engine", "create", "assert_current"):
        assert not hasattr(PlanningSnapshotHistoryReader, name)
    assert callable(PlanningStore.create)
    assert callable(PlanningStore.assert_current)


def test_planning_snapshot_replays_exact_state_and_market() -> None:
    reader, connection, states, markets = _planning_chain()
    body = cast(dict[str, Any], connection.row["content"])
    ref = {"object_id": digest(body), "version": "1"}

    assert reader.read_snapshot(connection, ref) == body
    assert connection.statements == ["SELECT * FROM portfolio.planning_snapshots WHERE id=:id"]
    assert states.calls == [STATE_REF]
    assert markets.calls == [MARKET_REF]


def test_planning_snapshot_refuses_non_exact_ref_before_reading() -> None:
    reader, connection, _, _ = _planning_chain()
    for ref in (
        {"object_id": "planning-1"},
        {"object_id": "planning-1", "version": "2"},
        {"object_id": "planning-1", "version": "1", "extra": True},
    ):
        with pytest.raises(ValueError, match="Exact PlanningSnapshot required"):
            reader.read_snapshot(connection, ref)
    assert connection.statements == []


def test_planning_snapshot_rejects_state_market_or_content_mismatch() -> None:
    reader, connection, states, _ = _planning_chain()
    body = cast(dict[str, Any], connection.row["content"])
    ref = {"object_id": digest(body), "version": "1"}
    states.state = {**states.state, "portfolio_mode": "LIVE"}
    with pytest.raises(ValueError, match="PlanningSnapshot State/identity mismatch"):
        reader.read_snapshot(connection, ref)

    reader, connection, _, markets = _planning_chain()
    body = cast(dict[str, Any], connection.row["content"])
    ref = {"object_id": digest(body), "version": "1"}
    markets.market = {**markets.market, "published_at": "2026-12-07T09:00:00+00:00"}
    with pytest.raises(ValueError, match="PlanningSnapshot market mismatch"):
        reader.read_snapshot(connection, ref)

    reader, connection, _, _ = _planning_chain()
    body = cast(dict[str, Any], connection.row["content"])
    ref = {"object_id": digest(body), "version": "1"}
    body["created_at"] = "2026-12-07T09:00:00+00:00"
    with pytest.raises(IntegrityError, match="Portfolio immutable content hash mismatch"):
        reader.read_snapshot(connection, ref)


def test_learning_plan_history_chain_is_constructible_without_engines(
    tmp_path: Path,
) -> None:
    cas = LocalCAS(tmp_path / "objects")
    redactor = SecretRedactor()
    scope = ScopePolicyHistoryReader(cas, "TEST", redactor)
    models = GatewayHistoryReader(cas, "TEST", redactor)
    research = ResearchHistoryReader(
        cas, "TEST", VerifiedCapability(cas, "TEST"), scope, models, redactor
    )
    theses = ThesisHistoryReader(cas, "TEST", research, scope, redactor)
    valuations = ValuationHistoryReader(theses, "FINALIZE")
    decisions = DecisionHistoryReader(cas, "TEST", theses, valuations, scope, redactor)
    states = PortfolioHistoryReader("TEST")
    markets = MarketCapability(cas, "TEST")
    planning = PlanningSnapshotHistoryReader(states, markets)
    plans = PlanHistoryReader(
        cas=cas,
        environment="TEST",
        candidates=decisions,
        markets=markets,
        states=states,
        policies=PortfolioPolicyHistoryReader(cas, "TEST", redactor),
        redactor=redactor,
        planning=planning,
        execution_policies=ExecutionPolicyHistoryReader(cas, "TEST", redactor),
    )

    for reader in (research, theses, valuations, decisions, states, planning, plans):
        assert not hasattr(reader, "engine")
    assert plans.planning is planning
    assert planning.states is states
    assert planning.markets is markets
    assert markets.environment == "TEST"
