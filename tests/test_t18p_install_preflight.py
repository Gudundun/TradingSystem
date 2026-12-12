"""Read-only entry regression: evidence only, never admission authority."""

import re
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from tests.test_t18p_contracts import HASH, NONCE, backend, resource, root
from trading_system.platform import maintenance_close
from trading_system.platform import maintenance_install_preflight as module
from trading_system.platform.maintenance_contracts import GateSnapshot, GateState, RuntimeSession
from trading_system.platform.maintenance_install_preflight import (
    OVERLAY_FUNCTIONS,
    OVERLAY_TRIGGERS,
    ReleaseOverlayObservation,
    observe_release_overlay,
)

EVENT_HASH = "1" * 64


def test_diagnostic_edges_match_the_gate_trigger() -> None:
    sql = (Path(module.__file__).with_name("maintenance_gate_v2.sql")).read_text(encoding="utf-8")
    match = re.search(r"\(OLD\.state,\s*NEW\.state\)\s+NOT\s+IN\s*\((.*?)\)\s+OR", sql, re.DOTALL)
    assert match is not None
    edges = re.findall(r"\('([A-Z_]+)'\s*,\s*'([A-Z_]+)'\)", match[1])
    assert set(edges) == module.LEGAL_STATE_TRANSITIONS


class _Rows:
    """The small part of a SQLAlchemy result the entry and observer use."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> _Rows:
        return self

    def all(self) -> list[dict[str, Any]]:
        return self._rows

    def one(self) -> dict[str, Any]:
        assert len(self._rows) == 1
        return self._rows[0]

    def scalar_one_or_none(self) -> Any:
        return next(iter(self.one().values())) if self._rows else None

    def __iter__(self) -> Iterator[dict[str, Any]]:
        return iter(self._rows)


def _closed_gate() -> GateSnapshot:
    return GateSnapshot(
        gate_contract="t18.personal-maintenance@2",
        state="CLOSED",
        epoch=0,
        resource=resource(),
        operation_id=NONCE,
        from_release_hash=None,
        to_release_hash=HASH,
        last_verified_hash=HASH,
        runtime_session=RuntimeSession(
            nonce=None,
            root_process_identity=None,
            backend_identity=None,
            start_epoch=None,
            state="NONE",
            outcome=None,
            verification_hash=None,
        ),
    )


def _gate_row(gate: GateSnapshot) -> dict[str, Any]:
    row = gate.model_dump(mode="json")
    recorded = row.pop("resource")
    row["resource_incarnation"] = recorded["incarnation"]
    row["database_identity"] = recorded["database"]
    row["cluster_identity"] = recorded["cluster"]
    row["cas_root_identity"] = recorded["cas"]
    return row


def _event_row(*, verified: bool = True) -> dict[str, Any]:
    return {
        "event_seq": 1,
        "operation_key": NONCE,
        "resource_key": NONCE,
        "gate_contract": "t18.personal-maintenance@2",
        "prev_event_hash": None,
        "verified_hash": verified,
        "result": "APPLIED",
        "event_kind": "INSTALL",
        "from_state": None,
        "to_state": "CLOSED",
        "expected_epoch": 0,
        "actual_epoch": 0,
        "event_hash": EVENT_HASH,
    }


def _none_session() -> RuntimeSession:
    return RuntimeSession(
        nonce=None,
        root_process_identity=None,
        backend_identity=None,
        start_epoch=None,
        state="NONE",
        outcome=None,
        verification_hash=None,
    )


def _clean_session(epoch: int) -> RuntimeSession:
    return RuntimeSession(
        nonce=NONCE,
        root_process_identity=root(),
        backend_identity=backend(),
        start_epoch=epoch,
        state="CLEAN",
        outcome="COMPLETED",
        verification_hash=None,
    )


def _gate_at(state: GateState, epoch: int, session: RuntimeSession | None = None) -> GateSnapshot:
    return GateSnapshot(
        gate_contract="t18.personal-maintenance@2",
        state=state,
        epoch=epoch,
        resource=resource(),
        operation_id=NONCE,
        from_release_hash=None,
        to_release_hash=HASH,
        last_verified_hash=HASH,
        runtime_session=session or _none_session(),
    )


def _event(
    seq: int,
    kind: str,
    from_state: str | None,
    to_state: str,
    actual_epoch: int,
    *,
    result: str = "APPLIED",
    session: bool = False,
) -> dict[str, Any]:
    return {
        "event_seq": seq,
        "operation_key": NONCE,
        "resource_key": NONCE,
        "gate_contract": "t18.personal-maintenance@2",
        "prev_event_hash": None,
        "verified_hash": True,
        "result": result,
        "event_kind": kind,
        "from_state": from_state,
        "to_state": to_state,
        "expected_epoch": actual_epoch - 1 if kind == "STATE_TRANSITION" else actual_epoch,
        "actual_epoch": actual_epoch,
        "event_hash": f"{seq:064x}",
        "release_hash": HASH,
        "evidence_sha256": HASH if kind == "STATE_TRANSITION" else None,
        "authorization_id": NONCE if to_state == "OPEN" else None,
        "nonce_key": NONCE if session else None,
        "session_start_epoch": actual_epoch if session else None,
        "root_process_identity": root().model_dump(mode="json") if session else None,
        "backend_identity": backend().model_dump(mode="json") if session else None,
    }


def _linked(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    predecessor: str | None = None
    for event in events:
        event["prev_event_hash"] = predecessor
        predecessor = str(event["event_hash"])
    return events


def _rotation(*, session: bool = False) -> list[dict[str, Any]]:
    events = [
        _event(1, "INSTALL", None, "CLOSED", 0),
        _event(2, "STATE_TRANSITION", "CLOSED", "MIGRATING", 1),
        _event(3, "STATE_TRANSITION", "MIGRATING", "VERIFYING", 2),
        _event(4, "STATE_TRANSITION", "VERIFYING", "READY_TO_RELEASE", 3),
        _event(5, "STATE_TRANSITION", "READY_TO_RELEASE", "OPEN", 4),
    ]
    if session:
        events.extend(
            [
                _event(6, "SESSION_BEGIN", "OPEN", "OPEN", 4, session=True),
                _event(7, "SESSION_END", "OPEN", "OPEN", 4, session=True),
            ]
        )
    start = 8 if session else 6
    events.extend(
        [
            _event(start, "STATE_TRANSITION", "OPEN", "CLOSING", 5),
            _event(start + 1, "STATE_TRANSITION", "CLOSING", "CLOSED", 6),
        ]
    )
    return _linked(events)


def _synthetic_old_edge() -> list[dict[str, Any]]:
    return _linked(
        [
            _event(1, "INSTALL", None, "CLOSED", 0),
            _event(2, "STATE_TRANSITION", "CLOSED", "OPEN", 1),
            _event(3, "STATE_TRANSITION", "OPEN", "CLOSING", 2),
            _event(4, "STATE_TRANSITION", "CLOSING", "CLOSED", 3),
        ]
    )


def _unknown_edge() -> list[dict[str, Any]]:
    return _linked(
        [
            _event(1, "INSTALL", None, "CLOSED", 0),
            _event(2, "STATE_TRANSITION", "CLOSED", "VERIFYING", 1),
            _event(3, "STATE_TRANSITION", "VERIFYING", "READY_TO_RELEASE", 2),
            _event(4, "STATE_TRANSITION", "READY_TO_RELEASE", "OPEN", 3),
            _event(5, "STATE_TRANSITION", "OPEN", "CLOSING", 4),
            _event(6, "STATE_TRANSITION", "CLOSING", "CLOSED", 5),
        ]
    )


def _rejected_old_edge() -> list[dict[str, Any]]:
    return _linked(
        [
            _event(1, "INSTALL", None, "CLOSED", 0),
            _event(2, "STATE_TRANSITION", "CLOSED", "OPEN", 1, result="REJECTED"),
            _event(3, "STATE_TRANSITION", "CLOSED", "MIGRATING", 1),
            _event(4, "STATE_TRANSITION", "MIGRATING", "VERIFYING", 2),
            _event(5, "STATE_TRANSITION", "VERIFYING", "READY_TO_RELEASE", 3),
            _event(6, "STATE_TRANSITION", "READY_TO_RELEASE", "OPEN", 4),
            _event(7, "STATE_TRANSITION", "OPEN", "CLOSING", 5),
            _event(8, "STATE_TRANSITION", "CLOSING", "CLOSED", 6),
        ]
    )


def _constraint_definition(allows_release: bool) -> str:
    suffix = ", 'RELEASE_AUTHORIZED'::text" if allows_release else ""
    return f"CHECK (event_kind = ANY (ARRAY['INSTALL'::text{suffix}]))"


def _wired(
    monkeypatch: pytest.MonkeyPatch,
    *,
    gate: GateSnapshot,
    events: list[dict[str, Any]] | None = None,
    functions: tuple[str, ...] = OVERLAY_FUNCTIONS,
    triggers: tuple[tuple[str, str], ...] = OVERLAY_TRIGGERS,
    allows_release: bool = True,
    constraint_definition: str | None = None,
    drained: bool = True,
    barrier_sees: GateSnapshot | None = None,
) -> tuple[Mock, Mock, Mock, dict[str, Any]]:
    state: dict[str, Any] = {"open": False, "sql": []}
    connection = Mock()
    connection.dialect.name = "postgresql"
    connection.in_transaction.return_value = True
    connection.begin.return_value = nullcontext()

    def execute(statement: object, parameters: object = None) -> _Rows:
        assert state["open"] is True, "readback must hold the drained snapshot"
        sql = str(statement)
        state["sql"].append(sql)
        if sql in {"SET TRANSACTION READ ONLY", "SET LOCAL TIME ZONE 'UTC'"}:
            return _Rows([])
        if "FROM platform.maintenance_gate WHERE gate_id = 1" in sql:
            return _Rows([_gate_row(gate)])
        if "FROM platform.maintenance_events AS e" in sql:
            return _Rows(events if events is not None else [_event_row()])
        if "FROM pg_catalog.pg_proc" in sql:
            return _Rows([{"name": name} for name in functions])
        if "FROM pg_catalog.pg_trigger" in sql:
            return _Rows(
                [{"table_name": table, "trigger_name": trigger} for table, trigger in triggers]
            )
        if "FROM pg_catalog.pg_constraint" in sql:
            return _Rows(
                [{"definition": constraint_definition or _constraint_definition(allows_release)}]
            )
        raise AssertionError(f"unexpected SQL: {sql}")

    connection.execute.side_effect = execute

    def scalar(statement: object, parameters: object = None) -> bool:
        sql = str(statement)
        if "pg_locks" in sql:
            return False
        assert "pg_try_advisory_xact_lock" in sql
        return True

    connection.scalar.side_effect = scalar

    @contextmanager
    def connect() -> Iterator[Mock]:
        assert state["open"] is False
        state["open"] = True
        try:
            yield connection
        finally:
            state["open"] = False

    engine = Mock()
    engine.connect.side_effect = connect

    files = Mock()
    files.expected.incarnation = gate.resource.incarnation
    files.root = Path(gate.resource.cluster.data_directory).parent / "maintenance-control"
    files.lock.return_value = nullcontext()

    observed = barrier_sees if barrier_sees is not None else gate
    monkeypatch.setattr(maintenance_close, "_read_operator", Mock(return_value=observed))
    monkeypatch.setattr(maintenance_close, "verify_maintenance_cas", Mock())
    monkeypatch.setattr(maintenance_close, "windows_processes_ended", Mock(return_value=True))
    monkeypatch.setattr(maintenance_close, "_database_drained", Mock(return_value=drained))
    return engine, files, connection, state


def test_complete_overlay_is_read_from_one_drained_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = _closed_gate()
    engine, files, connection, state = _wired(monkeypatch, gate=gate)

    observation = observe_release_overlay(engine, files, HASH, gate)

    assert observation.gate == gate
    assert observation.event_count == 1
    assert observation.last_event_hash == EVENT_HASH
    assert observation.present == tuple(
        [f"function:platform.{name}" for name in OVERLAY_FUNCTIONS]
        + [f"trigger:{table}:{trigger}" for table, trigger in OVERLAY_TRIGGERS]
    )
    assert observation.event_kind_constraint == _constraint_definition(True)
    assert observation.invalid_transitions == ()
    assert engine.connect.call_count == 1
    assert connection.commit.call_count == 1
    assert state["sql"][:2] == ["SET TRANSACTION READ ONLY", "SET LOCAL TIME ZONE 'UTC'"]
    history = next(
        index for index, sql in enumerate(state["sql"]) if "maintenance_events AS e" in sql
    )
    catalog = [index for index, sql in enumerate(state["sql"]) if "pg_catalog.pg_" in sql]
    assert catalog and min(catalog) > history
    assert all(
        sql.strip()
        .upper()
        .startswith(("SELECT", "SET TRANSACTION READ ONLY", "SET LOCAL TIME ZONE"))
        for sql in state["sql"]
    )


def test_not_drained_gate_is_rejected_before_any_readback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = _closed_gate()
    engine, files, connection, state = _wired(monkeypatch, gate=gate, drained=False)

    with pytest.raises(ValueError, match="not drained"):
        observe_release_overlay(engine, files, HASH, gate)

    assert state["sql"] == ["SET TRANSACTION READ ONLY"]
    assert connection.commit.call_count == 0


def test_changed_gate_observation_is_rejected_before_any_readback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = _closed_gate()
    drifted = gate.model_copy(update={"epoch": 1})
    engine, files, connection, state = _wired(monkeypatch, gate=gate, barrier_sees=drifted)

    with pytest.raises(ValueError, match="maintenance observation changed"):
        observe_release_overlay(engine, files, HASH, gate)

    assert state["sql"] == ["SET TRANSACTION READ ONLY"]
    assert connection.commit.call_count == 0


def test_broken_history_stops_before_overlay_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = _closed_gate()
    engine, files, connection, state = _wired(
        monkeypatch, gate=gate, events=[_event_row(verified=False)]
    )

    with pytest.raises(ValueError, match="hash-chain"):
        observe_release_overlay(engine, files, HASH, gate)

    assert not any("pg_catalog.pg_" in sql for sql in state["sql"])
    assert connection.commit.call_count == 0


def test_noncanonical_control_root_is_rejected_before_connect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = _closed_gate()
    engine, files, _, _ = _wired(monkeypatch, gate=gate)
    files.root = files.root.with_name("other-control")
    with pytest.raises(ValueError, match="maintenance control root"):
        observe_release_overlay(engine, files, HASH, gate)
    files.lock.assert_not_called()
    engine.connect.assert_not_called()


def test_history_snapshot_cannot_replace_the_expected_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    gate = _closed_gate()
    engine, files, connection, state = _wired(monkeypatch, gate=gate)
    changed = gate.model_copy(update={"epoch": 1})
    monkeypatch.setattr(module, "_read_history", Mock(return_value=(changed, [_event_row()])))
    with pytest.raises(ValueError, match="gate changed"):
        observe_release_overlay(engine, files, HASH, gate)
    assert not any("pg_catalog.pg_" in sql for sql in state["sql"])
    connection.commit.assert_not_called()


def test_partial_overlay_reports_only_present_members(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = _closed_gate()
    functions = (OVERLAY_FUNCTIONS[0], OVERLAY_FUNCTIONS[2])
    triggers = (OVERLAY_TRIGGERS[0],)
    engine, files, _, _ = _wired(
        monkeypatch,
        gate=gate,
        functions=functions,
        triggers=triggers,
        allows_release=False,
    )

    observation = observe_release_overlay(engine, files, HASH, gate)

    assert observation.present == (
        f"function:platform.{OVERLAY_FUNCTIONS[0]}",
        f"function:platform.{OVERLAY_FUNCTIONS[2]}",
        f"trigger:{OVERLAY_TRIGGERS[0][0]}:{OVERLAY_TRIGGERS[0][1]}",
    )


def test_absent_overlay_reports_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    gate = _closed_gate()
    engine, files, _, _ = _wired(
        monkeypatch, gate=gate, functions=(), triggers=(), allows_release=False
    )

    assert observe_release_overlay(engine, files, HASH, gate).present == ()


def test_constraint_is_reported_verbatim_without_inferring_permission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = _closed_gate()
    restriction = "CHECK (event_kind <> 'RELEASE_AUTHORIZED'::text)"
    engine, files, _, _ = _wired(
        monkeypatch, gate=gate, functions=(), triggers=(), constraint_definition=restriction
    )
    observation = observe_release_overlay(engine, files, HASH, gate)
    assert observation.event_kind_constraint == restriction
    assert observation.present == ()


def test_result_carries_no_install_or_admission_authority(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = _closed_gate()
    engine, files, _, _ = _wired(monkeypatch, gate=gate)

    observation = observe_release_overlay(engine, files, HASH, gate)

    assert isinstance(observation, ReleaseOverlayObservation)
    assert set(type(observation).model_fields) == {
        "gate",
        "event_count",
        "last_event_hash",
        "present",
        "event_kind_constraint",
        "invalid_transitions",
    }
    for name in ("decision", "admit", "install", "compatible", "available", "call"):
        assert not hasattr(observation, name)
    for name in (
        "assess_release_overlay_install",
        "InstallSource",
        "InstallAdmission",
        "Decision",
        "OverlayState",
        "CatalogObservation",
        "HistoryObservation",
        "GATE_SQL_SHA256",
        "RELEASE_SQL_SHA256",
        "BASE_MEMBERS",
        "OVERLAY_MEMBERS",
    ):
        assert not hasattr(module, name)


def test_normal_rotation_has_no_invalid_transitions(monkeypatch: pytest.MonkeyPatch) -> None:
    gate = _gate_at("CLOSED", 6)
    engine, files, _, _ = _wired(monkeypatch, gate=gate, events=_rotation())

    observation = observe_release_overlay(engine, files, HASH, gate)

    assert observation.event_count == 7
    assert observation.invalid_transitions == ()


def test_synthetic_closed_to_open_edge_is_reported_exactly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = _gate_at("CLOSED", 3)
    engine, files, _, _ = _wired(monkeypatch, gate=gate, events=_synthetic_old_edge())

    observation = observe_release_overlay(engine, files, HASH, gate)

    assert len(observation.invalid_transitions) == 1
    invalid = observation.invalid_transitions[0]
    assert invalid.event_seq == 2
    assert invalid.from_state == "CLOSED"
    assert invalid.to_state == "OPEN"
    assert invalid.expected_epoch == 0
    assert invalid.actual_epoch == 1
    assert invalid.event_hash == f"{2:064x}"


def test_unknown_edge_is_reported_exactly(monkeypatch: pytest.MonkeyPatch) -> None:
    gate = _gate_at("CLOSED", 5)
    engine, files, _, _ = _wired(monkeypatch, gate=gate, events=_unknown_edge())

    observation = observe_release_overlay(engine, files, HASH, gate)

    assert len(observation.invalid_transitions) == 1
    invalid = observation.invalid_transitions[0]
    assert invalid.event_seq == 2
    assert invalid.from_state == "CLOSED"
    assert invalid.to_state == "VERIFYING"
    assert invalid.expected_epoch == 0
    assert invalid.actual_epoch == 1
    assert invalid.event_hash == f"{2:064x}"


def test_same_state_session_events_are_not_invalid_transitions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = _gate_at("CLOSED", 6, session=_clean_session(4))
    engine, files, _, _ = _wired(monkeypatch, gate=gate, events=_rotation(session=True))

    observation = observe_release_overlay(engine, files, HASH, gate)

    assert observation.event_count == 9
    assert observation.invalid_transitions == ()


def test_non_applied_transition_is_not_an_invalid_transition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = _gate_at("CLOSED", 6)
    engine, files, _, _ = _wired(monkeypatch, gate=gate, events=_rejected_old_edge())

    observation = observe_release_overlay(engine, files, HASH, gate)

    assert observation.invalid_transitions == ()


def test_missing_event_column_keeps_existing_strict_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = _gate_at("CLOSED", 3)
    events = _synthetic_old_edge()
    del events[1]["from_state"]
    engine, files, connection, state = _wired(monkeypatch, gate=gate, events=events)

    with pytest.raises(KeyError, match="from_state"):
        observe_release_overlay(engine, files, HASH, gate)

    assert not any("pg_catalog.pg_" in sql for sql in state["sql"])
    connection.commit.assert_not_called()
