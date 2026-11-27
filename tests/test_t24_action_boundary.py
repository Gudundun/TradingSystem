"""T24 contract regression for unsupported corporate-action commands."""

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError

from trading_system.portfolio.accounting_contracts import (
    ACCOUNTING_POLICY,
    DEFINITION,
    SETTLEMENT_POLICY,
    AccountingCommand,
)
from trading_system.portfolio.ledger.infrastructure import AccountingStore


@pytest.mark.parametrize(
    ("unsupported", "field", "error"),
    [
        ({"kind": "CASH_DIVIDEND"}, "kind", "literal_error"),
        ({"kind": "STOCK_SPLIT"}, "kind", "literal_error"),
        ({"corporate_action": {"kind": "CASH_DIVIDEND"}}, "corporate_action", "extra_forbidden"),
    ],
)
def test_accounting_refuses_explicit_corporate_action_before_owner_reads(
    unsupported: dict[str, Any], field: str, error: str
) -> None:
    command = {
        "contract_version": DEFINITION,
        "applicability": "SYNTHETIC_TEST_ONLY",
        "command_id": "11111111-1111-4111-8111-111111111111",
        "kind": "BOOK_FILL",
        "portfolio_run_id": "22222222-2222-4222-8222-222222222222",
        "approval_path": "HUMAN",
        "accounting_policy": ACCOUNTING_POLICY,
        "settlement_policy": SETTLEMENT_POLICY,
        "expected_version": 0,
        "fill_ref": {"object_id": "synthetic-fill", "version": "1"},
        "target_event_id": None,
        "reason": "SYNTHETIC accounting regression",
    }
    assert AccountingCommand.model_validate(command).kind == "BOOK_FILL"
    engine = MagicMock()
    engine.connect.return_value.__enter__.return_value.execute.return_value.one.return_value = (
        "ai_investment_test",
        "ts_test",
    )
    store = AccountingStore(
        engine, "TEST", MagicMock(), MagicMock(), MagicMock(), MagicMock(), MagicMock()
    )
    transaction = MagicMock()
    with patch.object(store, "_resolve") as resolve:
        with pytest.raises(ValidationError) as caught:
            store.freeze(transaction, {**command, **unsupported})

    assert [(item["loc"], item["type"]) for item in caught.value.errors()] == [((field,), error)]
    resolve.assert_not_called()
    assert not transaction.mock_calls
