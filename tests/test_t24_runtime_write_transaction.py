"""Pure factory-seam checks for the T24 PostgreSQL runtime."""

from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest

from trading_system.workflow.contracts import (
    REPLAY_DEFINITION,
    REPLAY_OPERATION,
    Claim,
    ExecutionPolicy,
)
from trading_system.workflow.infrastructure import DEFINITION, PostgresRuntime

NOW = datetime(2026, 12, 1, tzinfo=UTC)
POLICY = ExecutionPolicy(max_attempts=3, elapsed_seconds=60, lease_seconds=10, backoff_seconds=0)


class _Capability:
    environment = "TEST"
    definition = "test.capability@1"

    def validate(self, transaction: object, inputs: dict[str, Any]) -> None:
        return None

    def publication(self, transaction: object, completion_id: str) -> str | None:
        return None

    def publish(
        self, transaction: object, inputs: dict[str, Any], claim: Claim, now: datetime
    ) -> str:
        return "result"


def _engine() -> MagicMock:
    engine = MagicMock()
    engine.connect.return_value.__enter__.return_value.execute.return_value.one.return_value = (
        "ai_investment_test",
        "ts_test",
    )
    return engine


def _writer(connection: MagicMock, engine: MagicMock) -> Mock:
    connection.engine = engine
    connection.in_transaction.return_value = True
    connection.connection.driver_connection.autocommit = False
    return Mock(return_value=nullcontext(connection))


def _runtime(
    engine: MagicMock,
    write_transaction: Mock | None = None,
    capabilities: dict[str, Any] | None = None,
    definitions: frozenset[str] = frozenset({DEFINITION}),
) -> PostgresRuntime:
    return PostgresRuntime(
        engine,
        "TEST",
        definitions=definitions,
        fixed_test_time=True,
        capabilities=capabilities,
        write_transaction=write_transaction,
    )


def test_admit_uses_the_injected_factory_for_its_own_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, connection = _engine(), MagicMock()
    connection.execute.return_value.mappings.return_value.one_or_none.return_value = None
    connection.scalar.return_value = "run-id"
    writer = _writer(connection, engine)
    runtime = _runtime(engine, writer)
    monkeypatch.setattr(runtime, "lock_intake", Mock())

    assert runtime.admit("synthetic-key", 4, POLICY, NOW)
    writer.assert_called_once_with()
    engine.begin.assert_not_called()


def test_caller_transaction_is_used_without_nested_acquisition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, connection = _engine(), MagicMock()
    connection.execute.return_value.mappings.return_value.one_or_none.return_value = None
    connection.scalar.side_effect = [False, "run-id"]
    _writer(connection, engine)
    writer = _writer(MagicMock(), engine)
    runtime = _runtime(
        engine,
        writer,
        {"test.capability@1": _Capability()},
        frozenset({"test.capability@1"}),
    )
    monkeypatch.setattr(runtime, "lock_intake", Mock())

    assert runtime.admit_operation(
        "synthetic-key",
        "test.capability@1",
        "test.capability@1",
        {},
        POLICY,
        NOW,
        transaction=connection,
    )
    writer.assert_not_called()
    engine.begin.assert_not_called()


def test_recover_uses_the_injected_factory() -> None:
    engine, connection = _engine(), MagicMock()
    connection.execute.return_value.mappings.return_value.all.return_value = []
    writer = _writer(connection, engine)
    runtime = _runtime(engine, writer)

    assert runtime.recover(NOW) == []
    writer.assert_called_once_with()
    engine.begin.assert_not_called()


def test_claim_uses_the_injected_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    engine, connection = _engine(), MagicMock()
    connection.execute.return_value.mappings.return_value.one_or_none.return_value = None
    writer = _writer(connection, engine)
    runtime = _runtime(engine, writer)
    monkeypatch.setattr(runtime, "_available", Mock(return_value=True))
    monkeypatch.setattr(
        runtime,
        "_run",
        Mock(
            return_value={
                "id": "run",
                "state": "PENDING",
                "blocked_reason": None,
                "deadline": NOW + timedelta(seconds=60),
            }
        ),
    )

    assert runtime.claim("run", NOW) is None
    writer.assert_called_once_with()
    engine.begin.assert_not_called()


def test_lease_renewal_uses_the_injected_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    engine, connection = _engine(), MagicMock()
    writer = _writer(connection, engine)
    runtime = _runtime(engine, writer)
    monkeypatch.setattr(runtime, "_fence", Mock())
    monkeypatch.setattr(
        runtime,
        "_run",
        Mock(
            return_value={
                "specification": {"policy": {"lease_seconds": 10}},
                "deadline": NOW + timedelta(seconds=60),
            }
        ),
    )
    claim = Claim("run", "request", "attempt", "completion", "test.seed@1", 1, NOW)

    assert runtime.renew(claim, NOW) == NOW + timedelta(seconds=10)
    writer.assert_called_once_with()
    engine.begin.assert_not_called()


def test_publish_uses_the_injected_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    engine, connection = _engine(), MagicMock()
    connection.engine = engine
    connection.in_transaction.return_value = True
    connection.connection.driver_connection.autocommit = False
    connection.execute.return_value.mappings.return_value.one_or_none.return_value = None
    writer = _writer(connection, engine)
    runtime = _runtime(engine, writer)
    monkeypatch.setattr(runtime, "_run", Mock(return_value={"id": "run"}))
    monkeypatch.setattr(runtime, "_fence", Mock())
    claim = Claim("run", "request", "attempt", "completion", "test.seed@1", 1, NOW)

    assert runtime.publish(claim, NOW)
    writer.assert_called_once_with()
    engine.begin.assert_not_called()


def test_caller_publication_connection_is_not_wrapped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, connection = _engine(), MagicMock()
    connection.engine = engine
    connection.in_transaction.return_value = True
    connection.connection.driver_connection.autocommit = False
    connection.scalar.return_value = False
    connection.execute.return_value.mappings.return_value.one_or_none.return_value = None
    writer = _writer(MagicMock(), engine)
    runtime = _runtime(engine, writer)
    monkeypatch.setattr(runtime, "_run", Mock(return_value={"id": "run"}))
    monkeypatch.setattr(runtime, "_fence", Mock())
    claim = Claim("run", "request", "attempt", "completion", "test.seed@1", 1, NOW)

    assert runtime.publish_in(connection, claim, NOW)
    writer.assert_not_called()
    engine.begin.assert_not_called()


def test_external_publication_rejects_managed_database() -> None:
    engine, connection = _engine(), MagicMock()
    writer = _writer(connection, engine)
    connection.scalar.return_value = True
    runtime = _runtime(engine, writer)
    claim = Claim("run", "request", "attempt", "completion", "test.seed@1", 1, NOW)

    with pytest.raises(ValueError, match="T18 maintenance admission"):
        runtime.publish_in(connection, claim, NOW)

    writer.assert_not_called()
    connection.execute.assert_not_called()


@pytest.mark.parametrize("operation", ["admit", "publish"])
def test_default_runtime_writer_requires_real_transaction(operation: str) -> None:
    engine, connection = _engine(), MagicMock()
    _writer(connection, engine)
    connection.connection.driver_connection.autocommit = True
    engine.begin.return_value = nullcontext(connection)
    runtime = _runtime(engine)
    claim = Claim("run", "request", "attempt", "completion", "test.seed@1", 1, NOW)

    with pytest.raises(ValueError, match="real PostgreSQL transaction"):
        if operation == "admit":
            runtime.admit("synthetic-key", 4, POLICY, NOW)
        else:
            runtime.publish(claim, NOW)

    connection.execute.assert_not_called()


def test_complete_uses_the_injected_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    engine, connection = _engine(), MagicMock()
    writer = _writer(connection, engine)
    runtime = _runtime(engine, writer)
    monkeypatch.setattr(runtime, "_run", Mock(return_value={"id": "run", "state": "RUNNING"}))
    monkeypatch.setattr(runtime, "_fence", Mock())
    monkeypatch.setattr(runtime, "_finish", Mock())
    monkeypatch.setattr(runtime, "_refresh", Mock())
    monkeypatch.setattr(runtime, "_publication", Mock(return_value="result"))
    connection.execute.return_value.mappings.return_value.one.return_value = {"state": "RUNNING"}
    claim = Claim("run", "request", "attempt", "completion", "test.seed@1", 1, NOW)

    runtime.complete(claim, NOW)
    writer.assert_called_once_with()
    engine.begin.assert_not_called()


def test_fail_uses_the_injected_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    engine, connection = _engine(), MagicMock()
    writer = _writer(connection, engine)
    runtime = _runtime(engine, writer)
    run = {
        "id": "run",
        "state": "RUNNING",
        "deadline": NOW + timedelta(seconds=60),
        "specification": {
            "policy": {
                "max_attempts": 3,
                "elapsed_seconds": 60,
                "lease_seconds": 10,
                "backoff_seconds": 0,
            }
        },
    }
    monkeypatch.setattr(runtime, "_run", Mock(return_value=run))
    monkeypatch.setattr(runtime, "_fence", Mock(return_value={"id": "request", "attempts": 1}))
    monkeypatch.setattr(runtime, "_publication", Mock(return_value=None))
    claim = Claim("run", "request", "attempt", "completion", "test.seed@1", 1, NOW)

    runtime.fail(claim, NOW)
    writer.assert_called_once_with()
    engine.begin.assert_not_called()


def test_delivery_and_acknowledgement_use_the_injected_factory() -> None:
    engine, connection = _engine(), MagicMock()
    connection.execute.return_value.mappings.return_value.all.return_value = [
        {"id": "event", "result_id": "result"}
    ]
    writer = _writer(connection, engine)
    runtime = _runtime(engine, writer)

    assert runtime.deliver(1, NOW) == 1
    assert writer.call_count == 2
    engine.begin.assert_not_called()


def test_status_keeps_the_read_connection_path() -> None:
    engine = _engine()
    connection = engine.connect.return_value.__enter__.return_value
    connection.execute.return_value.mappings.return_value.one.return_value = {
        "state": "PENDING",
        "definition": DEFINITION,
        "blocked_reason": None,
    }
    connection.execute.return_value.mappings.return_value.all.return_value = []
    writer = Mock()
    runtime = _runtime(engine, writer)
    engine.connect.reset_mock()

    assert runtime.status("run")["state"] == "PENDING"
    writer.assert_not_called()
    engine.connect.assert_called_once_with()


def test_default_runtime_keeps_engine_begin() -> None:
    engine, connection = _engine(), MagicMock()
    engine.begin.return_value = nullcontext(connection)
    connection.execute.return_value.mappings.return_value.all.return_value = []
    runtime = _runtime(engine)

    assert runtime.recover(NOW) == []
    engine.begin.assert_called_once_with()


def test_injected_factory_is_rejected_in_dev_before_connecting() -> None:
    engine = _engine()

    with pytest.raises(ValueError, match="requires the ordinary TEST runtime"):
        PostgresRuntime(engine, "DEV", write_transaction=Mock())
    engine.connect.assert_not_called()


def test_injected_factory_is_rejected_for_replay_before_connecting() -> None:
    engine, capability = _engine(), _Capability()

    with pytest.raises(ValueError, match="requires the ordinary TEST runtime"):
        PostgresRuntime(
            engine,
            "TEST",
            definitions=frozenset({REPLAY_DEFINITION}),
            capabilities={REPLAY_OPERATION: capability},
            write_transaction=Mock(),
        )
    engine.connect.assert_not_called()


@pytest.mark.parametrize("invalid", ["foreign", "inactive", "autocommit"])
def test_runtime_writer_rejects_unbound_connections_before_delivery(invalid: str) -> None:
    engine, connection = _engine(), MagicMock()
    writer = _writer(connection, engine)
    runtime = _runtime(engine, writer)
    if invalid == "foreign":
        connection.engine = _engine()
    elif invalid == "inactive":
        connection.in_transaction.return_value = False
    else:
        connection.connection.driver_connection.autocommit = True

    with pytest.raises(ValueError, match="Injected writer requires"):
        runtime.deliver(1, NOW)

    connection.execute.assert_not_called()
    engine.begin.assert_not_called()
