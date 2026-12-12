"""PC&R history replay on a caller-owned read-only transaction."""

import inspect
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from sqlalchemy.exc import NoResultFound

from trading_system.pcr import infrastructure
from trading_system.pcr.contracts import DEFINITION, ReplanningCommand
from trading_system.pcr.infrastructure import PlanHistoryReader, PlanStore
from trading_system.platform.secrets import SecretRedactor


class _Mappings:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def one(self) -> dict[str, Any]:
        if len(self._rows) != 1:
            raise NoResultFound("expected exactly one Plan row")
        return self._rows[0]


class _Result:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> _Mappings:
        return _Mappings(self._rows)


class _Connection:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def execute(self, statement: object, parameters: object = None) -> _Result:
        self.statements.append(str(statement))
        return _Result([])


def _reader() -> PlanHistoryReader:
    absent = cast(Any, None)
    return PlanHistoryReader(
        cas=absent,
        environment="TEST",
        candidates=absent,
        markets=absent,
        states=absent,
        policies=absent,
        redactor=absent,
    )


def _replanning_command(as_of: datetime) -> ReplanningCommand:
    return ReplanningCommand.model_validate(
        {
            "contract_version": "pcr.construct@2",
            "applicability": "SYNTHETIC_TEST_ONLY",
            "plan_id": str(uuid4()),
            "candidate_ref": {"object_id": "candidate", "version": "1"},
            "market_ref": {"object_id": "market", "version": "1"},
            "state_ref": {"object_id": "portfolio", "version": 2},
            "policy_snapshot_ref": {"object_id": "constraint", "version": "1"},
            "planning_snapshot_ref": {"object_id": "planning", "version": "1"},
            "execution_policy_ref": {"object_id": "execution", "version": "1"},
            "expected_base_version": {"portfolio_state_version": 2, "plan_version": 0},
            "declaration": {
                "kind": "SYNTHETIC_OPERATOR_ASSERTION",
                "actor": "TEST:operator",
                "input_acceptance": "SYNTHETIC_ENGINEERING_ONLY",
                "operational_exposure": "NONE_CONFIRMED",
            },
            "method": "pcr.single-buy-replanning@2",
            "as_of": as_of,
        }
    )


class _Candidates:
    def __init__(self, as_of: datetime, calls: list[str]) -> None:
        self.as_of = as_of
        self.calls = calls

    def read_candidate(
        self, transaction: object, ref: dict[str, Any], *, historical: bool = False
    ) -> dict[str, Any]:
        self.calls.append(f"candidate:{historical}")
        return {"generated_at": self.as_of.isoformat()}


class _Markets:
    def __init__(self, market: dict[str, Any]) -> None:
        self.market = market

    def read_snapshot(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        return self.market


class _States:
    def __init__(self, state: dict[str, Any], calls: list[str]) -> None:
        self.state = state
        self.calls = calls

    def fence(self, transaction: object, ref: dict[str, Any]) -> None:
        self.calls.append("fence")

    def read(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        return self.state

    def assert_current(self, transaction: object, ref: dict[str, Any]) -> None:
        raise AssertionError("not used by a history read")

    def assert_planning_current(self, transaction: object, ref: dict[str, Any]) -> None:
        raise AssertionError("not used by a history read")

    def approval_path(self, transaction: object, ref: dict[str, Any]) -> str | None:
        raise AssertionError("not used by a history read")


class _Policies:
    def __init__(self, as_of: datetime, calls: list[str]) -> None:
        self.as_of = as_of
        self.calls = calls

    def read_portfolio(
        self, transaction: object, ref: dict[str, Any], *, historical: bool = False
    ) -> dict[str, Any]:
        self.calls.append(f"policy:{historical}")
        return {"activated_at": self.as_of.isoformat()}

    def freeze_portfolio(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        self.calls.append("policy:freeze")
        return {"activated_at": self.as_of.isoformat()}


class _Planning:
    def __init__(
        self, state: dict[str, Any], market: dict[str, Any], as_of: datetime, calls: list[str]
    ) -> None:
        self.state = state
        self.market = market
        self.as_of = as_of
        self.calls = calls

    def create(
        self, state_ref: dict[str, Any], market_ref: dict[str, Any], as_of: datetime
    ) -> dict[str, Any]:
        raise AssertionError("not used by a history read")

    def read_snapshot(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        self.calls.append("planning")
        return {
            "state": self.state,
            "market": self.market,
            "created_at": self.as_of.isoformat(),
        }

    def assert_current(self, transaction: object, ref: dict[str, Any]) -> None:
        raise AssertionError("not used by a history read")


class _Execution:
    def __init__(self, calls: list[str]) -> None:
        self.calls = calls

    def read_execution(
        self,
        transaction: object,
        ref: dict[str, Any],
        *,
        historical: bool = False,
        admission: bool = False,
    ) -> dict[str, Any]:
        self.calls.append(f"execution:{historical}:{admission}")
        return {"policy_snapshot_ref": ref}

    def assert_budget_available(
        self, transaction: object, ref: dict[str, Any], value: datetime
    ) -> None:
        self.calls.append("budget")


def _reader_for(
    as_of: datetime, calls: list[str], *, production: bool = False
) -> PlanHistoryReader:
    state = {"state_ref": {"object_id": "portfolio", "version": 2}, "as_of": as_of.isoformat()}
    market = {
        "published_at": as_of.isoformat(),
        "snapshot": {
            "input": {"cutoff_at": as_of.isoformat(), "requested_as_of": as_of.isoformat()}
        },
    }
    dependencies = dict(
        cas=cast(Any, None),
        environment="TEST",
        candidates=_Candidates(as_of, calls),
        markets=_Markets(market),
        states=_States(state, calls),
        policies=_Policies(as_of, calls),
        redactor=SecretRedactor(),
        planning=_Planning(state, market, as_of, calls),
        execution_policies=_Execution(calls),
    )
    if production:
        connection = SimpleNamespace(
            execute=lambda statement: SimpleNamespace(one=lambda: ("ai_investment_test", "ts_test"))
        )
        engine = SimpleNamespace(connect=lambda: nullcontext(connection))
        return PlanStore(cast(Any, engine), **dependencies)
    return PlanHistoryReader(**dependencies)


def test_history_reads_the_exact_plan_row_on_the_supplied_transaction() -> None:
    ref = {"object_id": str(uuid4()), "version": "1"}
    connection = _Connection()

    with pytest.raises(NoResultFound):
        _reader().read(connection, ref)

    assert connection.statements == ["SELECT * FROM pcr.plans WHERE id=:id AND version=:v"]
    assert PlanStore.read is PlanHistoryReader.read
    assert PlanHistoryReader.definition == DEFINITION
    assert "engine" not in inspect.signature(PlanHistoryReader).parameters
    for forbidden in ("freeze", "publish", "result", "inspect", "fence"):
        assert not hasattr(PlanHistoryReader, forbidden)


def test_historical_resolve_skips_the_run_fence_and_checks_the_budget_cutoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    as_of = datetime(2026, 12, 6, tzinfo=UTC)
    calls: list[str] = []
    monkeypatch.setattr(infrastructure, "construct", lambda command, frozen: {})

    _reader_for(as_of, calls)._resolve(
        cast(Any, object()), _replanning_command(as_of), historical=True
    )

    assert calls == ["candidate:True", "policy:True", "planning", "execution:True:False", "budget"]


def test_production_resolve_keeps_the_fence_and_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    as_of = datetime(2026, 12, 6, tzinfo=UTC)
    calls: list[str] = []
    monkeypatch.setattr(infrastructure, "construct", lambda command, frozen: {})

    _reader_for(as_of, calls, production=True)._resolve(
        cast(Any, object()), _replanning_command(as_of), admission=True
    )

    assert calls == [
        "fence",
        "candidate:False",
        "policy:freeze",
        "planning",
        "execution:False:True",
        "budget",
    ]


def test_production_historical_resolve_preserves_live_controls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    as_of = datetime(2026, 12, 6, tzinfo=UTC)
    calls: list[str] = []
    monkeypatch.setattr(infrastructure, "construct", lambda command, frozen: {})

    _reader_for(as_of, calls, production=True)._resolve(
        cast(Any, object()), _replanning_command(as_of), historical=True
    )

    assert calls == [
        "fence",
        "candidate:True",
        "policy:True",
        "planning",
        "execution:True:False",
        "budget",
    ]
