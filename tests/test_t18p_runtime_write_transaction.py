"""Check the physical transaction boundary for an injected T18 workflow writer."""

from contextlib import nullcontext
from datetime import UTC, datetime
from unittest.mock import MagicMock, Mock

import pytest

from trading_system.workflow.infrastructure import PostgresRuntime


@pytest.mark.parametrize("invalid", ["foreign", "inactive", "autocommit"])
def test_managed_runtime_rejects_invalid_writer_before_outbox_sql(invalid: str) -> None:
    engine, connection = MagicMock(), MagicMock()
    engine.connect.return_value.__enter__.return_value.execute.return_value.one.return_value = (
        "ai_investment_test",
        "ts_test",
    )
    connection.engine = MagicMock() if invalid == "foreign" else engine
    connection.in_transaction.return_value = invalid != "inactive"
    connection.connection.driver_connection.autocommit = invalid == "autocommit"
    writer = Mock(return_value=nullcontext(connection))
    runtime = PostgresRuntime(engine, "TEST", write_transaction=writer)

    with pytest.raises(ValueError, match="Injected writer requires"):
        runtime.deliver(1, datetime.now(UTC))

    writer.assert_called_once_with()
    connection.execute.assert_not_called()
    engine.begin.assert_not_called()


def test_runtime_rejects_injection_for_dev_before_connecting() -> None:
    engine = Mock()
    with pytest.raises(ValueError, match="ordinary TEST"):
        PostgresRuntime(engine, "DEV", write_transaction=Mock())
    engine.connect.assert_not_called()
