"""Offline Governance history readers: real Owner SQL on a caller-owned transaction."""

import inspect
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest
from sqlalchemy import Connection
from sqlalchemy.exc import NoResultFound

from trading_system.governance.contracts import FAMILY as SCOPE_FAMILY
from trading_system.governance.contracts import METHOD as SCOPE_METHOD
from trading_system.governance.contracts import ScopeDecision, ScopeInput, ScopeParameters
from trading_system.governance.evaluator import evaluate_scope
from trading_system.governance.execution.infrastructure import (
    ExecutionPolicyHistoryReader,
    ExecutionPolicyStore,
)
from trading_system.governance.execution_policy import METHOD as EXECUTION_METHOD
from trading_system.governance.execution_policy import ExecutionParameters
from trading_system.governance.infrastructure import (
    GovernanceStore,
    ScopePolicyHistoryReader,
    digest,
    encoded,
)
from trading_system.governance.portfolio.infrastructure import (
    PortfolioPolicyHistoryReader,
    PortfolioPolicyStore,
)
from trading_system.governance.portfolio_policy import (
    FAMILY,
    METHOD,
    PortfolioConstraintParameters,
)
from trading_system.kernel.primitives import Ref, StableId, VersionId
from trading_system.platform.cas import IntegrityError
from trading_system.platform.secrets import SecretRedactor

NOW = datetime(2026, 12, 6, 9, 30, tzinfo=UTC)
SUBJECT = Ref[object](StableId("SYNTHETIC:INSTRUMENT"), VersionId("v1"))


class _Mappings:
    def __init__(self, row: dict[str, Any] | None) -> None:
        self._row = row

    def one_or_none(self) -> dict[str, Any] | None:
        return self._row

    def one(self) -> dict[str, Any]:
        if self._row is None:
            raise NoResultFound("No row was found when one was required")
        return self._row


class _Result:
    def __init__(self, row: dict[str, Any] | None) -> None:
        self._row = row

    def mappings(self) -> _Mappings:
        return _Mappings(self._row)


def _connection(
    *,
    head: dict[str, Any] | None = None,
    snapshot: dict[str, Any] | None = None,
    version: dict[str, Any] | None = None,
    state: str | None = None,
    activated: datetime | None = None,
    action: str = "ACTIVATE",
    evaluation: dict[str, Any] | None = None,
    published: bool = True,
    context: dict[str, Any] | None = None,
) -> tuple[Any, list[str]]:
    transaction = Mock(spec=Connection)
    statements: list[str] = []

    def execute(statement: object, parameters: object = None) -> _Result:
        sql = str(statement)
        statements.append(sql)
        if "governance.heads" in sql:
            return _Result(head)
        if "governance.snapshots" in sql:
            return _Result(snapshot)
        if "governance.versions" in sql:
            return _Result(version)
        if "governance.evaluations" in sql:
            if "FROM governance.outbox o" in sql:
                assert "p.completion_id=e.completion_id AND p.attempt_id=e.attempt_id" in sql
                assert "FROM governance.outbox o" in sql
                if not published:
                    return _Result(None)
            return _Result(evaluation)
        if "governance.contexts" in sql:
            return _Result(context)
        raise AssertionError(f"unexpected SQL: {sql}")

    def scalar(statement: object, parameters: object = None) -> Any:
        sql = str(statement)
        statements.append(sql)
        if sql.startswith("SELECT state"):
            return state
        if "e.recorded_at" in sql:
            if isinstance(parameters, dict) and parameters.get("exact_event"):
                assert "e.family=s.family AND e.version=s.policy_version" in sql
                assert "e.state='ACTIVE' AND e.action IN ('ACTIVATE','RESTORE')" in sql
                if action not in {"ACTIVATE", "RESTORE"}:
                    return None
            return activated
        raise AssertionError(f"unexpected SQL: {sql}")

    transaction.execute.side_effect = execute
    transaction.scalar.side_effect = scalar
    return transaction, statements


def _cas(objects: dict[str, bytes]) -> Any:
    class CAS:
        def read(self, key: str) -> bytes:
            return objects[key]

    return CAS()


def _engine(identity: tuple[str, str] = ("ai_investment_test", "ts_test")) -> Any:
    probe = SimpleNamespace(execute=lambda statement: SimpleNamespace(one=lambda: identity))
    return SimpleNamespace(connect=lambda: nullcontext(probe))


def _portfolio(
    version: str = "2026-12-06T09:00:00+08:00",
) -> tuple[Any, dict[str, Any], dict[str, Any], PortfolioConstraintParameters]:
    parameters = PortfolioConstraintParameters(
        provenance="SYNTHETIC_TEST",
        operator="TEST:operator",
        declaration="SYNTHETIC_CONSTRAINTS_ONLY_NOT_INVESTMENT_POLICY",
        max_instrument_fraction="0.25",
        max_risk_asset_fraction="0.50",
        min_cash_fraction="0.50",
    )
    parameters_raw = encoded(parameters.model_dump(mode="json"))
    body = {
        "family": FAMILY,
        "policy_version": version,
        "method": METHOD,
        "parameter_key": "parameters",
        "parameter_hash": digest(parameters_raw),
        "provenance": "SYNTHETIC_TEST",
        "event_id": "activation",
    }
    body_raw = encoded(body)
    snapshot = {
        "family": FAMILY,
        "policy_version": version,
        "content_key": "snapshot",
        "content_hash": digest(body_raw),
        "event_id": "activation",
    }
    row = {
        "version": version,
        "method": METHOD,
        "parameter_key": "parameters",
        "parameter_hash": digest(parameters_raw),
    }
    return _cas({"snapshot": body_raw, "parameters": parameters_raw}), snapshot, row, parameters


def _execution(
    version: str = "2026-12-06T09:10:00+08:00",
) -> tuple[Any, dict[str, Any], dict[str, Any], ExecutionParameters]:
    parameters = ExecutionParameters(
        provenance="SYNTHETIC_TEST",
        declaration="EXPLICIT_TEST_VECTOR_NOT_PRODUCTION_POLICY",
        scenario_version="SYNTHETIC:execution:default@1",
        execution_model="execution.next-trading-day-open@1",
        cost_model="execution.proportional-cost@1",
        slippage_model="ZERO_V1",
        currency="CNY",
        price_unit="CNY_PER_SHARE",
        rate_unit="FRACTION_OF_NOTIONAL",
        age_unit="SECOND",
        movement_unit="ABSOLUTE_FRACTION_OF_PLAN_PRICE",
        fee_rate="0.0003",
        tax_rate="0.001",
        max_data_age_seconds="1800",
        max_price_movement_fraction="0.02",
    )
    parameters_raw = encoded(parameters.model_dump(mode="json"))
    body = {
        "family": "ExecutionPolicy",
        "policy_version": version,
        "method": EXECUTION_METHOD,
        "parameter_key": "parameters",
        "parameter_hash": digest(parameters_raw),
        "provenance": "SYNTHETIC_TEST",
        "event_id": "activation",
    }
    body_raw = encoded(body)
    snapshot = {
        "family": "ExecutionPolicy",
        "policy_version": version,
        "content_key": "snapshot",
        "content_hash": digest(body_raw),
        "event_id": "activation",
    }
    row = {
        "version": version,
        "method": EXECUTION_METHOD,
        "parameter_key": "parameters",
        "parameter_hash": digest(parameters_raw),
    }
    return _cas({"snapshot": body_raw, "parameters": parameters_raw}), snapshot, row, parameters


def _scope(
    version: str = "2026-12-06T09:20:00+08:00",
) -> tuple[
    Any,
    dict[str, Any],
    dict[str, Any],
    dict[str, Any],
    dict[str, Any],
    ScopeParameters,
    ScopeInput,
    ScopeDecision,
]:
    parameters = ScopeParameters(
        provenance="SYNTHETIC_TEST",
        allowed=(SUBJECT,),
        denied=(),
        unlisted_behavior="DENY",
    )
    context = ScopeInput(
        provenance="SYNTHETIC_TEST",
        subject_ref=SUBJECT,
        as_of=NOW,
        evaluation_type="DECISION_PREFLIGHT",
    )
    decision = evaluate_scope(parameters, context)
    parameters_raw = encoded(parameters.model_dump(mode="json"))
    context_raw = encoded(context.model_dump(mode="json"))
    body = {
        "family": SCOPE_FAMILY,
        "policy_version": version,
        "method": SCOPE_METHOD,
        "parameter_key": "parameters",
        "parameter_hash": digest(parameters_raw),
        "provenance": "SYNTHETIC_TEST",
        "event_id": "activation",
    }
    body_raw = encoded(body)
    snapshot = {
        "family": SCOPE_FAMILY,
        "policy_version": version,
        "content_key": "snapshot",
        "content_hash": digest(body_raw),
        "event_id": "activation",
    }
    version_row = {
        "version": version,
        "method": SCOPE_METHOD,
        "parameter_key": "parameters",
        "parameter_hash": digest(parameters_raw),
    }
    context_row = {"content_key": "context", "content_hash": digest(context_raw)}
    evaluation = {
        "id": "evaluation",
        "snapshot_id": "snapshot",
        "context_id": "context",
        "method": SCOPE_METHOD,
        "decision": decision.model_dump(mode="json"),
        "evaluated_at": NOW,
    }
    cas = _cas({"snapshot": body_raw, "parameters": parameters_raw, "context": context_raw})
    return (
        cas,
        snapshot,
        version_row,
        evaluation,
        context_row,
        parameters,
        context,
        decision,
    )


def test_scope_history_replays_owner_evaluation_without_a_head_lock() -> None:
    cas, snapshot, version, evaluation, context_row, _, context, decision = _scope()
    transaction, statements = _connection(
        snapshot=snapshot,
        version=version,
        state="REVOKED",
        evaluation=evaluation,
        context=context_row,
        activated=NOW,
    )
    reader = ScopePolicyHistoryReader(cas, "TEST", SecretRedactor())

    result = reader.research_policy(transaction, "evaluation", historical=True)

    assert result == {
        "evaluation_ref": {"object_id": "evaluation", "version": "1"},
        "policy_snapshot_ref": {"object_id": "snapshot", "version": "1"},
        "policy_version": version["version"],
        "method": SCOPE_METHOD,
        "input": context.model_dump(mode="json"),
        "decision": decision.model_dump(mode="json"),
        "evaluated_at": NOW.isoformat(),
    }
    assert any("SELECT e.* FROM governance.evaluations" in sql for sql in statements)
    assert any("FROM governance.snapshots WHERE id=:id" in sql for sql in statements)
    assert any(
        "FROM governance.versions WHERE family=:f AND version=:v" in sql for sql in statements
    )
    assert any("FROM governance.contexts WHERE id=:id" in sql for sql in statements)
    assert not any("FOR SHARE" in sql for sql in statements)
    assert not any("governance.heads" in sql for sql in statements)
    assert not any(sql.startswith("SELECT state") for sql in statements)
    with pytest.raises(ValueError, match="requires exact historical replay"):
        reader.research_policy(transaction, "evaluation")


def test_scope_history_does_not_accept_an_injected_evaluator() -> None:
    cas, *_ = _scope()
    assert "evaluators" not in inspect.signature(ScopePolicyHistoryReader).parameters
    with pytest.raises(TypeError, match="unexpected keyword argument"):
        cast(Any, ScopePolicyHistoryReader)(
            cas, "TEST", SecretRedactor(), evaluators={SCOPE_METHOD: lambda *_: None}
        )


def test_scope_history_requires_the_actual_evaluation_context_and_hashes() -> None:
    cas, snapshot, version, evaluation, context_row, _, _, _ = _scope()
    reader = ScopePolicyHistoryReader(cas, "TEST", SecretRedactor())

    missing_evaluation, _ = _connection(
        snapshot=snapshot, version=version, evaluation=None, context=context_row
    )
    with pytest.raises(NoResultFound):
        reader.research_policy(missing_evaluation, "evaluation", historical=True)

    missing_context, _ = _connection(
        snapshot=snapshot, version=version, evaluation=evaluation, context=None
    )
    with pytest.raises(ValueError, match="Evaluation context unavailable"):
        reader.research_policy(missing_context, "evaluation", historical=True)

    corrupt_context, _ = _connection(
        snapshot=snapshot,
        version=version,
        evaluation=evaluation,
        context={**context_row, "content_hash": "0" * 64},
    )
    with pytest.raises(IntegrityError, match="Evaluation context hash mismatch"):
        reader.research_policy(corrupt_context, "evaluation", historical=True)

    corrupt_snapshot, _ = _connection(
        snapshot={**snapshot, "content_hash": "0" * 64},
        version=version,
        evaluation=evaluation,
        context=context_row,
    )
    with pytest.raises(IntegrityError, match="Policy snapshot hash mismatch"):
        reader.research_policy(corrupt_snapshot, "evaluation", historical=True)

    wrong_decision, _ = _connection(
        snapshot=snapshot,
        version=version,
        evaluation={
            **evaluation,
            "decision": {
                "outcome": "FAIL",
                "rule_outcome": "VIOLATED",
                "reason": "EXPLICIT_DENY",
                "enforcement": "HARD_CONSTRAINT",
            },
        },
        context=context_row,
        activated=NOW,
    )
    with pytest.raises(IntegrityError, match="Policy evaluation mismatch"):
        reader.research_policy(wrong_decision, "evaluation", historical=True)


def test_scope_history_rejects_missing_outbox_or_mismatched_event_and_method() -> None:
    cas, snapshot, version, evaluation, context_row, _, _, _ = _scope()
    reader = ScopePolicyHistoryReader(cas, "TEST", SecretRedactor())
    ref = "evaluation"

    no_publication, _ = _connection(
        snapshot=snapshot,
        version=version,
        evaluation=evaluation,
        context=context_row,
        activated=NOW,
        published=False,
    )
    with pytest.raises(NoResultFound):
        reader.research_policy(no_publication, ref, historical=True)

    wrong_method, _ = _connection(
        snapshot=snapshot,
        version=version,
        evaluation={**evaluation, "method": "different"},
        context=context_row,
        activated=NOW,
    )
    with pytest.raises(IntegrityError, match="Evaluation method mismatch"):
        reader.research_policy(wrong_method, ref, historical=True)

    wrong_event, _ = _connection(
        snapshot=snapshot,
        version=version,
        evaluation=evaluation,
        context=context_row,
        activated=NOW,
        action="APPROVE_SYNTHETIC",
    )
    with pytest.raises(IntegrityError, match="Policy activation event unavailable"):
        reader.research_policy(wrong_event, ref, historical=True)


def test_scope_production_history_keeps_the_for_share_gate_and_revocation() -> None:
    cas, snapshot, version, evaluation, context_row, _, _, _ = _scope()
    store = GovernanceStore(
        cast(Any, _engine()),
        cas,
        "TEST",
        {SCOPE_METHOD: evaluate_scope},
        SecretRedactor(),
    )
    transaction, statements = _connection(
        head={"snapshot_id": "snapshot", "generation": 3},
        snapshot=snapshot,
        version=version,
        state="REVOKED",
        evaluation=evaluation,
        context=context_row,
    )

    production = store.research_policy(transaction, "evaluation", historical=True)

    assert production["policy_snapshot_ref"] == {"object_id": "snapshot", "version": "1"}
    assert production["decision"] == evaluation["decision"]
    assert all("governance.outbox" not in sql for sql in statements)
    head_index = next(
        index
        for index, sql in enumerate(statements)
        if "FOR SHARE" in sql and "governance.heads" in sql
    )
    snapshot_index = next(
        index for index, sql in enumerate(statements) if "FROM governance.snapshots" in sql
    )
    assert head_index < snapshot_index
    assert not any(sql.startswith("SELECT state") for sql in statements)

    current, _ = _connection(
        head={"snapshot_id": "snapshot", "generation": 3},
        snapshot=snapshot,
        version=version,
        state="REVOKED",
        evaluation=evaluation,
        context=context_row,
    )
    with pytest.raises(ValueError, match="Revoked policy cannot execute"):
        store.research_policy(current, "evaluation")


def test_portfolio_history_uses_owner_sql_without_a_head_lock() -> None:
    cas, snapshot, version, parameters = _portfolio()
    transaction, statements = _connection(
        snapshot=snapshot, version=version, state="ACTIVE", activated=NOW
    )
    ref = {"object_id": "snapshot", "version": "1"}

    result = PortfolioPolicyHistoryReader(cas, "TEST", SecretRedactor()).read_portfolio(
        transaction, ref, historical=True
    )

    assert result == {
        "activated_at": NOW.isoformat(),
        "policy_snapshot_ref": ref,
        "policy_version_ref": {"object_id": FAMILY, "version": version["version"]},
        "method": METHOD,
        "parameters": parameters.model_dump(mode="json"),
    }
    assert any("FROM governance.snapshots WHERE id=:id" in sql for sql in statements)
    assert any(
        "FROM governance.versions WHERE family=:f AND version=:v" in sql for sql in statements
    )
    assert any("SELECT e.recorded_at" in sql for sql in statements)
    assert not any("FOR SHARE" in sql for sql in statements)
    assert not any("governance.heads" in sql for sql in statements)
    assert not any(sql.startswith("SELECT state") for sql in statements)
    with pytest.raises(ValueError, match="requires exact historical replay"):
        PortfolioPolicyHistoryReader(cas, "TEST", SecretRedactor()).read_portfolio(transaction, ref)


@pytest.mark.parametrize(
    ("snapshot", "version", "activated", "message"),
    [
        (None, "version", NOW, "Policy snapshot unavailable"),
        ("snapshot", None, NOW, "Exact policy version unavailable"),
        ("snapshot", "version", None, "Policy activation event unavailable"),
    ],
)
def test_portfolio_history_requires_exact_version_and_activation_event(
    snapshot: str | None,
    version: str | None,
    activated: datetime | None,
    message: str,
) -> None:
    cas, snapshot_row, version_row, _ = _portfolio()
    transaction, _ = _connection(
        snapshot=snapshot_row if snapshot else None,
        version=version_row if version else None,
        activated=activated,
    )

    with pytest.raises(ValueError, match=message):
        PortfolioPolicyHistoryReader(cas, "TEST", SecretRedactor()).read_portfolio(
            transaction, {"object_id": "snapshot", "version": "1"}, historical=True
        )


def test_portfolio_history_rejects_a_non_activation_event() -> None:
    cas, snapshot, version, _ = _portfolio()
    transaction, _ = _connection(
        snapshot=snapshot, version=version, activated=NOW, action="APPROVE_SYNTHETIC"
    )
    with pytest.raises(ValueError, match="Policy activation event unavailable"):
        PortfolioPolicyHistoryReader(cas, "TEST", SecretRedactor()).read_portfolio(
            transaction, {"object_id": "snapshot", "version": "1"}, historical=True
        )


def test_portfolio_history_serves_revoked_originals_while_live_read_refuses() -> None:
    cas, snapshot, version, parameters = _portfolio()
    ref = {"object_id": "snapshot", "version": "1"}
    history = PortfolioPolicyHistoryReader(cas, "TEST", SecretRedactor())
    transaction, statements = _connection(
        head={"snapshot_id": "snapshot"},
        snapshot=snapshot,
        version=version,
        state="REVOKED",
        activated=NOW,
    )

    assert history.read_portfolio(transaction, ref, historical=True)["parameters"] == (
        parameters.model_dump(mode="json")
    )
    assert not any(sql.startswith("SELECT state") for sql in statements)

    store = PortfolioPolicyStore(cast(Any, _engine()), cas, "TEST", SecretRedactor())
    with pytest.raises(ValueError, match="Revoked policy cannot execute"):
        store.read_portfolio(transaction, ref)


def test_portfolio_production_history_keeps_the_for_share_gate() -> None:
    cas, snapshot, version, _ = _portfolio()
    ref = {"object_id": "snapshot", "version": "1"}
    transaction, statements = _connection(
        head={"snapshot_id": "snapshot", "generation": 3},
        snapshot=snapshot,
        version=version,
        state="ACTIVE",
        activated=NOW,
    )
    store = PortfolioPolicyStore(cast(Any, _engine()), cas, "TEST", SecretRedactor())

    production = store.read_portfolio(transaction, ref, historical=True)
    history = PortfolioPolicyHistoryReader(cas, "TEST", SecretRedactor()).read_portfolio(
        _connection(snapshot=snapshot, version=version, activated=NOW)[0], ref, historical=True
    )

    assert production == history
    assert "FOR SHARE" in statements[0]
    assert "governance.heads" in statements[0]
    with pytest.raises(ValueError, match="exact active PortfolioConstraintPolicy"):
        store.freeze_portfolio(transaction, {"object_id": "other", "version": "1"})


def test_execution_history_uses_owner_sql_and_keeps_the_production_shape() -> None:
    cas, snapshot, version, parameters = _execution()
    ref = {"object_id": "snapshot", "version": "1"}
    transaction, statements = _connection(
        snapshot=snapshot, version=version, state="ACTIVE", activated=NOW
    )
    reader = ExecutionPolicyHistoryReader(cas, "TEST", SecretRedactor())

    result = reader.read_execution(transaction, ref, historical=True)

    assert result == {
        "policy_snapshot_ref": ref,
        "policy_version_ref": {"object_id": "ExecutionPolicy", "version": version["version"]},
        "method": EXECUTION_METHOD,
        "parameters": parameters.model_dump(mode="json"),
    }
    assert "activated_at" not in result
    assert any("FROM governance.snapshots WHERE id=:id" in sql for sql in statements)
    assert any("SELECT e.recorded_at" in sql for sql in statements)
    assert not any("FOR SHARE" in sql for sql in statements)
    assert not any("governance.heads" in sql for sql in statements)
    for kwargs in ({}, {"historical": True, "admission": True}):
        with pytest.raises(ValueError, match="requires exact historical replay"):
            reader.read_execution(transaction, ref, **kwargs)


def test_execution_history_requires_an_activation_event() -> None:
    cas, snapshot, version, _ = _execution()
    transaction, _ = _connection(snapshot=snapshot, version=version, activated=None)

    with pytest.raises(ValueError, match="Policy activation event unavailable"):
        ExecutionPolicyHistoryReader(cas, "TEST", SecretRedactor()).read_execution(
            transaction, {"object_id": "snapshot", "version": "1"}, historical=True
        )


def test_execution_history_checks_the_exact_activation_before_the_budget_cutoff() -> None:
    cas, snapshot, version, _ = _execution()
    ref = {"object_id": "snapshot", "version": "1"}
    history = ExecutionPolicyHistoryReader(cas, "TEST", SecretRedactor())
    transaction, statements = _connection(snapshot=snapshot, version=version, activated=NOW)
    assert history.read_execution(transaction, ref, historical=True)["policy_snapshot_ref"] == ref
    history.assert_budget_available(transaction, ref, NOW)
    with pytest.raises(ValueError, match="Budget policy not available at planning cutoff"):
        history.assert_budget_available(transaction, ref, NOW.replace(day=5))
    assert all("FOR SHARE" not in sql and "governance.heads" not in sql for sql in statements)


def test_execution_production_read_and_budget_keep_their_rules() -> None:
    cas, snapshot, version, _ = _execution()
    ref = {"object_id": "snapshot", "version": "1"}
    transaction, statements = _connection(
        head={"snapshot_id": "snapshot", "generation": 2},
        snapshot=snapshot,
        version=version,
        state="ACTIVE",
        activated=NOW,
    )
    store = ExecutionPolicyStore(cast(Any, _engine()), cas, "TEST", SecretRedactor())

    result = store.read_execution(transaction, ref, historical=True)

    assert "FOR SHARE" in statements[0]
    assert "governance.heads" in statements[0]
    assert result["policy_snapshot_ref"] == ref
    with pytest.raises(ValueError, match="Exact active ExecutionPolicy required at admission"):
        store.read_execution(transaction, {"object_id": "other", "version": "1"}, admission=True)
    store.assert_budget_available(transaction, ref, NOW)
    with pytest.raises(ValueError, match="Budget policy not available at planning cutoff"):
        store.assert_budget_available(transaction, ref, NOW.replace(day=5))

    late, _ = _connection(
        snapshot=snapshot, version=version, activated=datetime(2026, 12, 7, tzinfo=UTC)
    )
    with pytest.raises(ValueError, match="Budget policy not available at planning cutoff"):
        store.assert_budget_available(late, ref, NOW)


def test_history_readers_own_no_engine_write_interface_and_stores_still_probe() -> None:
    for reader in (
        PortfolioPolicyHistoryReader,
        ExecutionPolicyHistoryReader,
        ScopePolicyHistoryReader,
    ):
        assert "engine" not in inspect.signature(reader).parameters
        assert not hasattr(reader, "engine")
        for forbidden in (
            "freeze_portfolio",
            "register",
            "approve_test",
            "activate_test",
            "revoke_test",
            "head",
            "_head",
            "publish",
        ):
            assert not hasattr(reader, forbidden)

    cas, _, _, _ = _portfolio()
    mismatched = cast(Any, _engine(("ai_investment_other", "ts_other")))
    for store in (PortfolioPolicyStore, ExecutionPolicyStore):
        with pytest.raises(ValueError, match="Governance database identity mismatch"):
            store(mismatched, cas, "TEST", SecretRedactor())
    with pytest.raises(ValueError, match="Governance database identity mismatch"):
        GovernanceStore(mismatched, cas, "TEST", {SCOPE_METHOD: evaluate_scope}, SecretRedactor())
