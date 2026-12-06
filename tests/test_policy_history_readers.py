"""Offline Governance history readers: real Owner SQL on a caller-owned transaction."""

import inspect
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest
from sqlalchemy import Connection

from trading_system.governance.execution.infrastructure import (
    ExecutionPolicyHistoryReader,
    ExecutionPolicyStore,
)
from trading_system.governance.execution_policy import METHOD as EXECUTION_METHOD
from trading_system.governance.execution_policy import ExecutionParameters
from trading_system.governance.infrastructure import digest, encoded
from trading_system.governance.portfolio.infrastructure import (
    PortfolioPolicyHistoryReader,
    PortfolioPolicyStore,
)
from trading_system.governance.portfolio_policy import (
    FAMILY,
    METHOD,
    PortfolioConstraintParameters,
)
from trading_system.platform.secrets import SecretRedactor

NOW = datetime(2026, 12, 6, 9, 30, tzinfo=UTC)


class _Mappings:
    def __init__(self, row: dict[str, Any] | None) -> None:
        self._row = row

    def one_or_none(self) -> dict[str, Any] | None:
        return self._row

    def one(self) -> dict[str, Any]:
        assert self._row is not None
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
    for reader in (PortfolioPolicyHistoryReader, ExecutionPolicyHistoryReader):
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
