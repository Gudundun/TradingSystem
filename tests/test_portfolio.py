"""Closed Genesis contracts and reducer reject invented states and facts."""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest

from trading_system.portfolio.application import rebuild_genesis
from trading_system.portfolio.contracts import GenesisCommand, GenesisFact, StateRef
from trading_system.portfolio.infrastructure import PortfolioHistoryReader, PortfolioStore


def command(environment: str = "TEST") -> dict[str, Any]:
    return {
        "contract_version": "portfolio.genesis@1",
        "portfolio_run_id": str(uuid4()),
        "environment": environment,
        "portfolio_mode": "SHADOW",
    }


def fact() -> GenesisFact:
    return GenesisFact(
        contract_version="portfolio.genesis@1",
        ledger_event_id=str(uuid4()),
        portfolio_run_id=str(uuid4()),
        environment="TEST",
        portfolio_mode="SHADOW",
        owner="PORTFOLIO",
        source="OWNER_GENESIS",
        event_type="OPENING_CASH",
        sequence=0,
        currency="CNY",
        cash_delta="1000000.00",
        workflow_run_id=str(uuid4()),
        request_id=str(uuid4()),
        attempt_id=str(uuid4()),
        recorded_at=datetime.now(UTC),
    )


def test_portfolio_history_requires_an_owner_command_on_the_supplied_transaction() -> None:
    statements: list[tuple[str, dict[str, Any] | None]] = []
    ref = {"object_id": str(uuid4()), "version": 0}

    class Reader:
        def scalar(self, sql: object, parameters: dict[str, Any] | None = None) -> None:
            statements.append((str(sql), parameters))

    history = PortfolioHistoryReader("TEST")
    with pytest.raises(ValueError, match="Missing Owner Genesis command"):
        history.read(Reader(), ref)

    assert statements == [
        ("SELECT to_regclass('portfolio.accounting_runs')", None),
        ("SELECT content FROM portfolio.commands WHERE id=:id", {"id": ref["object_id"]}),
    ]
    assert PortfolioStore.read is PortfolioHistoryReader.read
    assert PortfolioStore.read_genesis is PortfolioHistoryReader.read_genesis


def test_reducer_is_deterministic_and_preserves_exact_zero_and_provenance() -> None:
    genesis = fact()
    state = rebuild_genesis(genesis.portfolio_run_id, "TEST", (genesis,))
    assert state == rebuild_genesis(genesis.portfolio_run_id, "TEST", (genesis,))
    assert state.state_ref.version == 0 and type(state.state_ref.version) is int
    assert state.confirmed_cash == "1000000.00" and state.positions == ()
    assert state.ledger_event_ids == (genesis.ledger_event_id,)
    assert state.as_of == genesis.recorded_at


@pytest.mark.parametrize("version", [1, -1, "0", False, 0.0, None])
def test_state_ref_requires_exact_integer_zero(version: Any) -> None:
    with pytest.raises(ValueError):
        StateRef.model_validate({"object_id": "portfolio", "version": version})


@pytest.mark.parametrize(
    "change",
    [
        {"environment": "PROD"},
        {"portfolio_mode": "REAL"},
        {"portfolio_mode": "PAPER"},
        {"confirmed_cash": "1000000.00"},
        {"positions": []},
        {"source": "TEST_FIXTURE"},
        {"genesis_amount": "2000000.00"},
        {"approval": True},
        {"account": "real-account"},
    ],
)
def test_command_has_no_fixture_state_account_or_capital_override(change: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        GenesisCommand.model_validate({**command(), **change})


@pytest.mark.parametrize(
    "change",
    [
        {"cash_delta": "0"},
        {"cash_delta": "-1"},
        {"cash_delta": "1000001.00"},
        {"currency": "USD"},
        {"event_type": "EXECUTION_FILL"},
        {"source": "TEST_FIXTURE"},
        {"owner": "EXECUTION"},
        {"recorded_at": datetime(2026, 1, 1)},
    ],
)
def test_reducer_revalidates_facts_including_constructed_objects(change: dict[str, Any]) -> None:
    genesis = fact().model_copy(update=change)
    with pytest.raises(ValueError):
        rebuild_genesis(genesis.portfolio_run_id, "TEST", (genesis,))


def test_reducer_rejects_missing_duplicate_cross_run_and_environment_facts() -> None:
    genesis = fact()
    for facts in ((), (genesis, genesis)):
        with pytest.raises(ValueError):
            rebuild_genesis(genesis.portfolio_run_id, "TEST", facts)
    with pytest.raises(ValueError):
        rebuild_genesis(str(uuid4()), "TEST", (genesis,))
    with pytest.raises(ValueError):
        rebuild_genesis(genesis.portfolio_run_id, "DEV", (genesis,))
