"""Offline checks for the bounded Monitoring history recovery primitive."""

from collections.abc import Iterator, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from psycopg.pq import TransactionStatus
from sqlalchemy import Connection
from sqlalchemy.exc import NoResultFound

from tests.test_monitoring import OBSERVED, pair, rule, state
from trading_system.de.application import ExactRef
from trading_system.de.market.infrastructure import MarketCapability
from trading_system.monitoring.application import evaluate
from trading_system.monitoring.contracts import MonitoringSpec, ObservationCommand, digest
from trading_system.monitoring.infrastructure import MonitoringHistoryReader
from trading_system.platform import maintenance_recovery_checks
from trading_system.platform.cas import LocalCAS
from trading_system.platform.maintenance_recovery_checks import (
    MONITORING_REVISION,
    MonitoringHistoryIntegrityError,
    verify_monitoring_history,
)
from trading_system.portfolio.contracts import PortfolioStateRef
from trading_system.portfolio.infrastructure import PortfolioHistoryReader


class _Scalars:
    def __init__(self, values: Sequence[object]) -> None:
        self._values = values

    def __iter__(self) -> Iterator[object]:
        return iter(self._values)

    def all(self) -> Sequence[object]:
        return self._values


class _Mappings:
    def __init__(self, rows: Sequence[Mapping[str, Any]]) -> None:
        self._rows = rows

    def __iter__(self) -> Iterator[Mapping[str, Any]]:
        return iter(self._rows)

    def all(self) -> Sequence[Mapping[str, Any]]:
        return self._rows

    def one(self) -> Mapping[str, Any]:
        if len(self._rows) != 1:
            raise NoResultFound("expected exactly one row")
        return self._rows[0]


class _Result:
    def __init__(
        self,
        *,
        scalar_value: object = None,
        scalar_values: Sequence[object] = (),
        rows: Sequence[Mapping[str, Any]] = (),
    ) -> None:
        self._scalar = scalar_value
        self._scalars = scalar_values
        self._mappings = _Mappings(rows)

    def scalar(self) -> object:
        return self._scalar

    def scalars(self) -> _Scalars:
        return _Scalars(self._scalars)

    def mappings(self) -> _Mappings:
        return self._mappings


class _MonitoringConnection:
    def __init__(
        self,
        *,
        rules: Sequence[Mapping[str, Any]],
        observations: Sequence[Mapping[str, Any]],
        triggers: Sequence[Mapping[str, Any]],
        revision: str = MONITORING_REVISION,
        missing_tables: frozenset[str] = frozenset(),
    ) -> None:
        self.rules = list(rules)
        self.observations = list(observations)
        self.triggers = list(triggers)
        self.revision = revision
        self.missing_tables = missing_tables
        self.closed = False
        self.invalidated = False
        self.virtual_transaction = "43:3/27"
        self.statements: list[str] = []
        self.dialect = SimpleNamespace(name="postgresql", driver="psycopg")
        self.connection = SimpleNamespace(
            driver_connection=SimpleNamespace(
                autocommit=False,
                info=SimpleNamespace(transaction_status=TransactionStatus.INTRANS),
            )
        )

    def in_transaction(self) -> bool:
        return True

    def execute(self, statement: object, params: object = None) -> _Result:
        sql = str(statement)
        self.statements.append(sql)
        if "transaction_read_only" in sql:
            return _Result(scalar_value="on")
        if "transaction_isolation" in sql:
            return _Result(scalar_value="repeatable read")
        if "FROM public.alembic_version" in sql:
            return _Result(scalar_values=(self.revision,))
        if "pg_catalog.to_regclass(:relation)" in sql:
            assert isinstance(params, dict)
            assert "NOT c.relrowsecurity" in sql and "pg_catalog.pg_inherits" in sql
            return _Result(scalar_value=params["relation"] not in self.missing_tables)
        if "virtualtransaction" in sql:
            return _Result(scalar_value=self.virtual_transaction)
        if "SELECT current_user" in sql or "SELECT session_user" in sql:
            return _Result(scalar_value="t18p_reader")
        if "FROM monitoring.rules" in sql:
            if "WHERE producer=:p" in sql:
                assert isinstance(params, dict)
                return _Result(
                    rows=tuple(
                        row
                        for row in self.rules
                        if (row["producer"], row["rule_id"], row["version"])
                        == (params["p"], params["id"], params["v"])
                    )
                )
            return _Result(rows=tuple(sorted(self.rules, key=_rule_key)))
        if "FROM monitoring.observations" in sql:
            if "WHERE id=:id" in sql:
                assert isinstance(params, dict)
                return _Result(
                    rows=tuple(row for row in self.observations if row["id"] == params["id"])
                )
            return _Result(scalar_values=tuple(sorted(str(row["id"]) for row in self.observations)))
        if "FROM monitoring.triggers" in sql:
            if "WHERE id=:id" in sql:
                assert isinstance(params, dict)
                return _Result(
                    rows=tuple(row for row in self.triggers if row["id"] == params["id"])
                )
            return _Result(scalar_values=tuple(sorted(str(row["id"]) for row in self.triggers)))
        raise AssertionError(f"unexpected SQL: {sql}")

    def scalar(self, statement: object, params: object = None) -> object:
        return self.execute(statement, params).scalar()


class _ExactMarkets:
    def __init__(self, records: Mapping[tuple[str, str], Mapping[str, Any]]) -> None:
        self.records = dict(records)

    def read_snapshot(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        key = (str(ref["object_id"]), str(ref["version"]))
        if key not in self.records:
            raise ValueError("exact Owner Market original is absent")
        return deepcopy(dict(self.records[key]))


class _ExactPortfolio:
    def __init__(self, records: Mapping[tuple[str, str], Mapping[str, Any]]) -> None:
        self.records = dict(records)

    def read(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        key = (str(ref["object_id"]), str(ref["version"]))
        if key not in self.records:
            raise ValueError("exact Owner Portfolio original is absent")
        return deepcopy(dict(self.records[key]))


@dataclass
class _Fixture:
    spec: MonitoringSpec
    observation_id: str
    semantic: str
    rule_row: dict[str, Any]
    observation_row: dict[str, Any]
    trigger_row: dict[str, Any]
    connection: _MonitoringConnection
    markets: _ExactMarkets
    portfolio: _ExactPortfolio
    history: MonitoringHistoryReader


def _rule_key(row: Mapping[str, Any]) -> tuple[str, str, str]:
    return (str(row["producer"]), str(row["rule_id"]), str(row["version"]))


def _fixture() -> _Fixture:
    spec = rule()
    previous_record, current_record = pair()
    previous_ref = {"object_id": "market-snapshot:previous", "version": "1"}
    current_ref = {"object_id": "market-snapshot:current", "version": "1"}
    previous = {**previous_record, "snapshot_ref": dict(previous_ref)}
    current = {**current_record, "snapshot_ref": dict(current_ref)}
    state_body = state()
    command = ObservationCommand(
        rule_ref=spec.ref(),
        previous=ExactRef.model_validate(previous_ref),
        current=ExactRef.model_validate(current_ref),
        state_ref=PortfolioStateRef.model_validate(state_body["state_ref"]),
        cutoff_at=OBSERVED,
    )
    expected_previous = deepcopy(previous)
    expected_current = deepcopy(current)
    for fact in (expected_previous, expected_current):
        fact["published_at"] = (
            datetime.fromisoformat(fact["published_at"]).astimezone(UTC).isoformat()
        )
    observation = {
        "owner": "monitoring",
        "contract_version": "monitoring.observation@1",
        "rule": spec.content(),
        "command": command.model_dump(mode="json"),
        "previous": expected_previous,
        "current": expected_current,
        "state": deepcopy(state_body),
        "observed_at": OBSERVED.isoformat(),
        **evaluate(spec, command, expected_previous, expected_current, state_body, OBSERVED),
    }
    assert observation["transition"] == "FALSE_TO_TRUE"
    observation_id = digest(observation)
    semantic = digest(
        {
            "rule_ref": spec.ref(),
            "portfolio": spec.portfolio_id,
            "mode": [spec.environment, spec.portfolio_mode],
            "instrument": spec.instrument,
            "sessions": observation["sessions"],
            "transition": observation["transition"],
        }
    )
    published = OBSERVED + timedelta(minutes=1)
    trigger = {
        "owner": "monitoring",
        "contract_version": "monitoring.trigger@1",
        "trigger_ref": {"object_id": semantic, "version": "1"},
        "rule_ref": spec.ref(),
        "route_hint": None,
        "observation_id": observation_id,
        "evidence": {
            key: observation[key]
            for key in ("rule", "previous", "current", "state", "sessions", "transition")
        },
        "published_at": published.isoformat(),
        "expires_at": spec.content()["expires_at"],
    }
    rule_row = {
        "producer": spec.producer,
        "rule_id": spec.rule_id,
        "version": spec.version,
        "content": spec.content(),
        "content_hash": digest(spec.content()),
    }
    observation_row = {
        "id": observation_id,
        "content": observation,
        "content_hash": digest(observation),
        "observed_at": OBSERVED,
    }
    trigger_row = {
        "id": semantic,
        "semantic_key": semantic,
        "observation_id": observation_id,
        "content": trigger,
        "content_hash": digest(trigger),
        "published_at": published,
    }
    connection = _MonitoringConnection(
        rules=(rule_row,), observations=(observation_row,), triggers=(trigger_row,)
    )
    markets = _ExactMarkets(
        {
            ("market-snapshot:previous", "1"): previous,
            ("market-snapshot:current", "1"): current,
        }
    )
    portfolio = _ExactPortfolio({("TEST:portfolio", "0"): state_body})
    return _Fixture(
        spec=spec,
        observation_id=observation_id,
        semantic=semantic,
        rule_row=rule_row,
        observation_row=observation_row,
        trigger_row=trigger_row,
        connection=connection,
        markets=markets,
        portfolio=portfolio,
        history=MonitoringHistoryReader(markets, portfolio),
    )


def _verify(fixture: _Fixture) -> Any:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            maintenance_recovery_checks, "_monitoring_history_reader", lambda cas: fixture.history
        )
        return verify_monitoring_history(
            cast(Connection, fixture.connection), LocalCAS(Path("cas"))
        )


def test_history_reader_constructs_from_real_owner_ports_without_engine(
    tmp_path: Path,
) -> None:
    cas = LocalCAS(tmp_path / "cas")
    history = maintenance_recovery_checks._monitoring_history_reader(cas)

    assert type(history.markets) is MarketCapability and history.markets.cas is cas
    assert type(history.portfolio) is PortfolioHistoryReader


def test_positive_reads_real_monitoring_owner_sql_and_exact_originals() -> None:
    fixture = _fixture()

    result = _verify(fixture)

    assert result.revision == MONITORING_REVISION
    assert result.rules == (
        f"{fixture.spec.producer}:{fixture.spec.rule_id}@{fixture.spec.version}"
        f"#{digest(fixture.spec.content())}",
    )
    assert result.observations == (fixture.observation_id,)
    assert len(result.triggers) == 1
    trigger = result.triggers[0]
    assert trigger.trigger_ref == fixture.semantic + "@1"
    assert trigger.observation_id == fixture.observation_id
    assert trigger.rule_ref.startswith(f"{fixture.spec.producer}:{fixture.spec.rule_id}@1#")
    assert trigger.previous_market_ref == "market-snapshot:previous@1"
    assert trigger.current_market_ref == "market-snapshot:current@1"
    assert trigger.state_ref == "TEST:portfolio@0"
    assert result.empty is False
    assert result.coverage["main_tables"] == "NOT_COVERED"
    assert result.coverage["main_tables_pending"] == [
        "workflow.monitoring_inputs",
        "workflow.monitoring_requests",
        "workflow.monitoring_outbox",
    ]
    assert result.coverage["complete_recovery_set"] is False
    assert result.coverage["runtime_activation"] is False
    assert len(result.sha256) == 64
    assert int(result.sha256, 16) >= 0
    statements = fixture.connection.statements
    assert any("FROM monitoring.rules" in statement for statement in statements)
    assert any("FROM monitoring.observations WHERE id=:id" in statement for statement in statements)
    assert any("FROM monitoring.triggers WHERE id=:id" in statement for statement in statements)
    assert all(statement.lstrip().upper().startswith("SELECT") for statement in statements)


def test_monitoring_accepts_registered_additive_revisions() -> None:
    fixture = _fixture()
    for revision in ("0025_learning_review", "0026_scheduler"):
        fixture.connection.revision = revision
        assert _verify(fixture).revision == revision


def test_monitoring_rejects_a_relation_that_cannot_prove_all_rows() -> None:
    fixture = _fixture()
    fixture.connection.missing_tables = frozenset({"monitoring.observations"})
    with pytest.raises(MonitoringHistoryIntegrityError, match="row security or inheritance"):
        _verify(fixture)


def test_observation_time_column_must_match_frozen_evidence() -> None:
    fixture = _fixture()
    fixture.observation_row["observed_at"] = OBSERVED + timedelta(seconds=1)
    with pytest.raises(MonitoringHistoryIntegrityError, match="observation"):
        _verify(fixture)


def test_monitoring_rejects_replacement_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture()
    read_trigger = fixture.history.read_in

    def read_then_switch(transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        body = read_trigger(transaction, ref)
        fixture.connection.virtual_transaction = "43:3/28"
        return body

    monkeypatch.setattr(fixture.history, "read_in", read_then_switch)
    with pytest.raises(MonitoringHistoryIntegrityError, match="transaction changed"):
        _verify(fixture)


def test_transition_requires_atomic_semantic_trigger() -> None:
    fixture = _fixture()
    fixture.connection.triggers.clear()
    with pytest.raises(MonitoringHistoryIntegrityError, match="missing its semantic Trigger"):
        _verify(fixture)


def test_duplicate_observations_share_the_original_trigger() -> None:
    fixture = _fixture()
    replay = deepcopy(fixture.observation_row)
    replay["observed_at"] = OBSERVED + timedelta(seconds=1)
    replay["content"]["observed_at"] = replay["observed_at"].isoformat()
    replay["id"] = replay["content_hash"] = digest(replay["content"])
    fixture.connection.observations.append(replay)

    result = _verify(fixture)

    assert set(result.observations) == {fixture.observation_id, replay["id"]}
    assert len(result.triggers) == 1
    assert result.triggers[0].observation_id == fixture.observation_id


def test_rehashed_observation_requires_the_command_to_name_the_frozen_rule() -> None:
    fixture = _fixture()
    fixture.observation_row["content"]["command"]["rule_ref"]["version"] = "different"
    changed = digest(fixture.observation_row["content"])
    fixture.observation_row["id"] = fixture.observation_row["content_hash"] = changed
    with pytest.raises(MonitoringHistoryIntegrityError, match="observation") as caught:
        _verify(fixture)
    assert "command rule differs" in str(caught.value.__cause__)


def test_trigger_rejects_an_unregistered_reference_field() -> None:
    fixture = _fixture()
    fixture.trigger_row["content"]["extra_ref"] = {"object_id": "unknown", "version": "1"}
    fixture.trigger_row["content_hash"] = digest(fixture.trigger_row["content"])
    with pytest.raises(MonitoringHistoryIntegrityError, match="trigger"):
        _verify(fixture)


def test_missing_market_original_is_rejected() -> None:
    fixture = _fixture()
    del fixture.markets.records[("market-snapshot:current", "1")]

    with pytest.raises(MonitoringHistoryIntegrityError, match="observation"):
        _verify(fixture)


def test_missing_portfolio_original_is_rejected() -> None:
    fixture = _fixture()
    del fixture.portfolio.records[("TEST:portfolio", "0")]

    with pytest.raises(MonitoringHistoryIntegrityError, match="observation"):
        _verify(fixture)


def test_wrong_observation_digest_is_rejected() -> None:
    fixture = _fixture()
    fixture.observation_row["content_hash"] = "0" * 64

    with pytest.raises(MonitoringHistoryIntegrityError, match="observation"):
        _verify(fixture)


def test_trigger_with_missing_observation_is_rejected() -> None:
    fixture = _fixture()
    fixture.trigger_row["observation_id"] = "missing-observation"

    with pytest.raises(MonitoringHistoryIntegrityError, match="trigger"):
        _verify(fixture)


def test_trigger_wrong_owner_is_rejected_even_with_a_matching_digest() -> None:
    fixture = _fixture()
    fixture.trigger_row["content"]["owner"] = "main"
    fixture.trigger_row["content_hash"] = digest(fixture.trigger_row["content"])
    with pytest.raises(MonitoringHistoryIntegrityError, match="trigger"):
        _verify(fixture)


def test_trigger_evidence_mismatch_is_rejected() -> None:
    fixture = _fixture()
    fixture.trigger_row["content"]["evidence"]["state"] = {
        **state(),
        "as_of": "2026-11-25T06:30:00Z",
    }
    fixture.trigger_row["content_hash"] = digest(fixture.trigger_row["content"])

    with pytest.raises(MonitoringHistoryIntegrityError, match="trigger"):
        _verify(fixture)


def test_wrong_rule_digest_is_rejected() -> None:
    fixture = _fixture()
    fixture.rule_row["content_hash"] = "0" * 64

    with pytest.raises(MonitoringHistoryIntegrityError, match="rule"):
        _verify(fixture)


def test_observation_without_registered_rule_is_rejected() -> None:
    fixture = _fixture()
    fixture.connection.rules.clear()

    with pytest.raises(MonitoringHistoryIntegrityError, match="observation"):
        _verify(fixture)
