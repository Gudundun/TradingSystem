"""Offline negative and transaction/lock tests for the historical overlay install."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from pydantic import ValidationError
from sqlalchemy.exc import DBAPIError

from trading_system.platform import maintenance_overlay_install as module
from trading_system.platform.maintenance_contracts import (
    BackendIdentity,
    GateSnapshot,
    ResourceIdentity,
    RootIdentity,
    RuntimeSession,
)
from trading_system.platform.maintenance_io import FileIdentity, LockBusy, MaintenanceFiles
from trading_system.platform.maintenance_release_transport import (
    render_release_transport_sql,
)
from trading_system.platform.release_manifest import canonical_digest

NOW = datetime(2026, 12, 5, 0, 0, tzinfo=UTC)
NONCE = "00000000-0000-4000-8000-000000000001"
HASH = "a" * 64
EXCEPTION_HASH = "1d9a8e86a6ed3b712f5386bfba0c5dfe3b48dec3af856d265593227124b60418"
LAST_HASH = "5c095e250988d7a29351ecf5530b849260cc748f5b7dd123cb9b4d570f98008a"
ISSUER = "CN=T18 Test Client CA"
SERIAL = "123456789"
CHECKOUT_COMMIT = "b" * 40
CHECKOUT_TREE = "c" * 40
CONTRACT = "t18.personal-maintenance@2"


def _resource() -> ResourceIdentity:
    return ResourceIdentity.model_validate(
        {
            "environment": "TEST",
            "incarnation": NONCE,
            "database": {
                "name": "ai_investment_test",
                "oid": 16384,
                "app_role": "ts_test",
            },
            "cluster": {
                "system_identifier": "7000000001",
                "data_directory": "D:/pg/cluster",
                "host": "127.0.0.1",
                "port": 63371,
            },
            "cas": {"root": "D:/pg/cas", "file_identity": "volume:file", "nonce": NONCE},
        }
    )


def _root() -> RootIdentity:
    return RootIdentity(
        pid=100,
        started_at=NOW,
        principal="SYNTHETIC",
        code_sha="d" * 40,
        workers=(),
    )


def _backend() -> BackendIdentity:
    return BackendIdentity(
        pid=200,
        started_at=NOW,
        session_user="t18p_session",
        database_oid=16384,
        cluster_system_identifier="7000000001",
    )


def _gate() -> GateSnapshot:
    return GateSnapshot(
        gate_contract="t18.personal-maintenance@2",
        state="CLOSED",
        epoch=3,
        resource=_resource(),
        operation_id=NONCE,
        from_release_hash=None,
        to_release_hash=HASH,
        last_verified_hash=HASH,
        runtime_session=RuntimeSession(
            nonce=NONCE,
            root_process_identity=_root(),
            backend_identity=_backend(),
            start_epoch=1,
            state="CLEAN",
            outcome="COMPLETED",
            verification_hash=None,
        ),
    )


def _event(
    seq: int,
    kind: str,
    from_state: str | None,
    to_state: str,
    expected: int,
    actual: int,
    event_hash: str,
    previous: str | None,
    *,
    release: str | None = HASH,
    result: str = "APPLIED",
    session: bool = False,
) -> dict[str, Any]:
    return {
        "event_seq": seq,
        "operation_key": NONCE,
        "resource_key": NONCE,
        "gate_contract": CONTRACT,
        "event_kind": kind,
        "from_state": from_state,
        "to_state": to_state,
        "expected_epoch": expected,
        "actual_epoch": actual,
        "result": result,
        "prev_event_hash": previous,
        "event_hash": event_hash,
        "release_hash": release,
        "verified_hash": True,
        "session_nonce": NONCE if session else None,
        "session_start_epoch": actual if session else None,
        "root_process_identity": _root().model_dump(mode="json") if session else None,
        "backend_identity": _backend().model_dump(mode="json") if session else None,
    }


def _known_events() -> list[dict[str, Any]]:
    first = _event(1, "INSTALL", None, "CLOSED", 0, 0, f"{1:064x}", None, release=None)
    exception = _event(2, "STATE_TRANSITION", "CLOSED", "OPEN", 0, 1, EXCEPTION_HASH, f"{1:064x}")
    begin = _event(
        3, "SESSION_BEGIN", "OPEN", "OPEN", 1, 1, f"{3:064x}", EXCEPTION_HASH, session=True
    )
    end = _event(4, "SESSION_END", "OPEN", "OPEN", 1, 1, f"{4:064x}", f"{3:064x}", session=True)
    closing = _event(5, "STATE_TRANSITION", "OPEN", "CLOSING", 1, 2, f"{5:064x}", f"{4:064x}")
    closed = _event(6, "STATE_TRANSITION", "CLOSING", "CLOSED", 2, 3, LAST_HASH, f"{5:064x}")
    return [first, exception, begin, end, closing, closed]


def _tail_event(row: dict[str, Any]) -> module.HistoryTailEvent:
    return module.HistoryTailEvent(
        event_seq=row["event_seq"],
        gate_contract=row["gate_contract"],
        event_kind=row["event_kind"],
        from_state=row["from_state"],
        to_state=row["to_state"],
        expected_epoch=row["expected_epoch"],
        actual_epoch=row["actual_epoch"],
        result=row["result"],
        operation_id=row["operation_key"],
        resource_incarnation=row["resource_key"],
        prev_event_hash=row["prev_event_hash"],
        event_hash=row["event_hash"],
        release_hash=row["release_hash"],
    )


def _assets() -> module.OverlayAssets:
    def digest(name: str) -> str:
        return sha256(Path(module.__file__).with_name(name).read_bytes()).hexdigest()

    return module.OverlayAssets(
        release_sha256=digest("maintenance_release_v2.sql"),
        ready_sha256=digest("maintenance_ready_v2.sql"),
        reconcile_sha256=digest("maintenance_reconcile_v2.sql"),
        transport_sha256=sha256(
            render_release_transport_sql(issuer_dn=ISSUER, client_serial=SERIAL).encode("utf-8")
        ).hexdigest(),
    )


def _pin() -> module.HistoricalOverlayPin:
    events = _known_events()
    tail = tuple(_tail_event(event) for event in events)
    return module.HistoricalOverlayPin(
        reference="external-approval:T18-additive-38d4962",
        checkout_commit=CHECKOUT_COMMIT,
        checkout_tree=CHECKOUT_TREE,
        issuer_dn=ISSUER,
        client_serial=SERIAL,
        gate=_gate(),
        event_count=len(events),
        history_tail=tail,
        last_event_hash=LAST_HASH,
        approved_exception=tail[1],
        assets=_assets(),
    )


def _digest(pin: module.HistoricalOverlayPin) -> str:
    return canonical_digest(pin.model_dump(mode="json"))


def _install_approved_fixture(
    engine: Mock, files: MaintenanceFiles, pin: module.HistoricalOverlayPin
) -> module.HistoricalOverlayInstall:
    return module.install_historical_overlay(
        engine, files, identity_digest=HASH, approved_pin_digest=_digest(pin), pin=pin
    )


def _gate_row(gate: GateSnapshot) -> dict[str, Any]:
    row = gate.model_dump(mode="json")
    recorded = row.pop("resource")
    row["resource_incarnation"] = recorded["incarnation"]
    row["database_identity"] = recorded["database"]
    row["cluster_identity"] = recorded["cluster"]
    row["cas_root_identity"] = recorded["cas"]
    return row


class _Result:
    """The small part of a SQLAlchemy result used by this controller."""

    def __init__(self, value: Any) -> None:
        self._value = value

    def mappings(self) -> _Result:
        return self

    def all(self) -> list[Any]:
        return list(self._value) if isinstance(self._value, list) else [self._value]

    def one(self) -> Any:
        if isinstance(self._value, list):
            assert len(self._value) == 1
            return self._value[0]
        return self._value

    def scalar_one_or_none(self) -> Any:
        return self._value

    def __iter__(self) -> Iterator[Any]:
        return iter(self._value if isinstance(self._value, list) else [self._value])


class _Files(MaintenanceFiles):
    def __init__(
        self, gate: GateSnapshot, state: dict[str, Any], *, root: Path | None = None
    ) -> None:
        self.expected = FileIdentity(device=1, node=2, incarnation=gate.resource.incarnation)
        self.root = (
            root or Path(gate.resource.cluster.data_directory).parent / "maintenance-control"
        )
        self._state = state

    @contextmanager
    def lock(self, kind: str, identity_digest: str) -> Iterator[None]:
        self._state["locks"].append(kind)
        if self._state["busy"] == kind:
            raise LockBusy("Maintenance lock is held")
        yield


class _Transaction:
    def __init__(self, connection: _Connection, state: dict[str, Any]) -> None:
        self._connection = connection
        self._state = state

    def __enter__(self) -> _Connection:
        self._state["began"] += 1
        return self._connection

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        if exc_type is None:
            if not self._state["committed"]:
                self._connection.commit()
        else:
            self._state["rolled_back"] = True


class _Connection:
    def __init__(self, state: dict[str, Any]) -> None:
        self._state = state
        self.dialect = SimpleNamespace(name="postgresql")
        self.connection = SimpleNamespace(driver_connection=SimpleNamespace(autocommit=False))

    def in_transaction(self) -> bool:
        return True

    def execute(self, statement: object, parameters: object = None) -> _Result:
        sql = str(statement)
        self._state["sql"].append(sql)
        if "SET LOCAL" in sql:
            return _Result([])
        if "current_user, session_user" in sql:
            return _Result(self._state["identity"])
        if "FROM platform.maintenance_gate WHERE gate_id = 1" in sql:
            gate = self._state["gate"]
            if self._state["installed"] and self._state["after_gate"] is not None:
                gate = self._state["after_gate"]
            return _Result(_gate_row(gate))
        if "FROM platform.maintenance_events AS e" in sql:
            self._state["history_reads"] += 1
            if self._state["installed"]:
                return _Result(self._state["after_events"])
            return _Result(self._state["events"])
        if "SELECT to_jsonb(g)" in sql:
            row = _gate_row(self._state["gate"])
            row["actor"] = (
                self._state["after_actor"] if self._state["installed"] else "original-actor"
            )
            return _Result((row,))
        if "FROM pg_catalog.pg_auth_members" in sql:
            memberships = self._state["after_memberships"] if self._state["installed"] else ()
            return _Result(list(memberships))
        if "pg_get_constraintdef" in sql:
            kinds: tuple[str, ...] = (
                "INSTALL",
                "STATE_TRANSITION",
                "SESSION_BEGIN",
                "SESSION_END",
                "SESSION_RECONCILED",
                "REJECTION",
            )
            if self._state["installed"] or self._state["changed_constraint"]:
                kinds += ("RELEASE_AUTHORIZED",)
            values = ", ".join(f"'{name}'::text" for name in kinds)
            return _Result(f"CHECK ((event_kind = ANY (ARRAY[{values}])))")
        if "FROM pg_catalog.pg_roles" in sql:
            index = min(self._state["role_reads"], len(self._state["roles"]) - 1)
            self._state["role_reads"] += 1
            return _Result(self._state["roles"][index])
        if "to_regprocedure(signature)" in sql:
            members = (
                self._state["after_members"]
                if self._state["installed"]
                else self._state["before_members"]
            )
            return _Result([(member,) for member in members])
        if "has_function_privilege" in sql or "default_acl" in sql:
            return _Result(self._state["violations"])
        raise AssertionError(f"unexpected SQL: {sql}")

    def exec_driver_sql(self, sql: str, *, execution_options: dict[str, bool]) -> None:
        assert execution_options == {"no_parameters": True}
        self._state["install_sql"].append(sql)
        if self._state["fail_asset"] is not None and self._state["fail_asset"] in sql:
            raise RuntimeError("synthetic asset failure")
        self._state["installed"] = True

    def commit(self) -> None:
        if self._state["commit_error"]:
            raise DBAPIError("synthetic commit failure", None, Exception())
        self._state["committed"] += 1


def _wired(
    monkeypatch: pytest.MonkeyPatch,
    pin: module.HistoricalOverlayPin,
    **overrides: Any,
) -> tuple[Mock, _Files, _Connection, dict[str, Any], Mock, Mock, Mock]:
    events = _known_events()
    state: dict[str, Any] = {
        "gate": pin.gate,
        "after_gate": None,
        "events": events,
        "after_events": events,
        "roles": [
            [("t18p_operator", True, False, False, False, False, False)],
            [("t18p_operator", True, False, False, False, False, False)],
        ],
        "identity": (
            "ts_bootstrap_admin",
            "ts_bootstrap_admin",
            "ai_investment_test",
            "127.0.0.1/32",
            63371,
            16384,
            "read committed",
            "off",
        ),
        "violations": [],
        "before_members": (),
        "after_actor": "original-actor",
        "after_memberships": (),
        "changed_constraint": False,
        "after_members": module._OVERLAY_MARKERS,
        "locks": [],
        "sql": [],
        "install_sql": [],
        "history_reads": 0,
        "role_reads": 0,
        "began": 0,
        "committed": 0,
        "rolled_back": False,
        "installed": False,
        "busy": None,
        "commit_error": False,
        "fail_asset": None,
    }
    state.update(overrides)
    connection = _Connection(state)
    engine = Mock()
    engine.begin.side_effect = lambda: _Transaction(connection, state)
    files = _Files(pin.gate, state, root=state.get("root"))
    if state.get("incarnation") is not None:
        files.expected = files.expected.model_copy(update={"incarnation": state["incarnation"]})
    checkout = Mock(return_value=(CHECKOUT_COMMIT, CHECKOUT_TREE))
    barrier = Mock()
    drained = Mock()
    cluster = Mock()
    monkeypatch.setattr(module, "maintenance_checkout_identity", checkout)
    monkeypatch.setattr(module, "_lock_database_barrier", barrier)
    monkeypatch.setattr(module, "_verify_drained", drained)
    monkeypatch.setattr(module, "verify_maintenance_cluster", cluster)
    state["cluster_mock"] = cluster
    return engine, files, connection, state, checkout, barrier, drained


def test_known_baseline_is_closed_epoch_three_with_six_events() -> None:
    events = _known_events()
    gate = _gate()

    assert gate.state == "CLOSED"
    assert gate.epoch == 3
    assert len(events) == 6
    assert events[1]["from_state"] == "CLOSED"
    assert events[1]["to_state"] == "OPEN"
    assert events[1]["expected_epoch"] == 0
    assert events[1]["actual_epoch"] == 1
    assert events[1]["event_hash"] == EXCEPTION_HASH
    assert events[-1]["event_hash"] == LAST_HASH


def test_success_installs_four_assets_under_existing_locks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin = _pin()
    engine, files, connection, state, checkout, barrier, drained = _wired(monkeypatch, pin)
    barrier.side_effect = lambda *_: state["locks"].append("db-barrier")
    drained.side_effect = lambda *_: state["locks"].append("drained")

    result = _install_approved_fixture(engine, files, pin)

    assert result == module.HistoricalOverlayInstall(
        reference=pin.reference,
        gate=pin.gate,
        event_count=pin.event_count,
        last_event_hash=pin.last_event_hash,
        installed=module.ASSET_ORDER,
        checkout_commit=pin.checkout_commit,
        checkout_tree=pin.checkout_tree,
    )
    assert state["locks"] == ["operator", "lifecycle", "db-barrier", "cas", "drained"]
    assert state["began"] == 1
    assert state["committed"] == 1
    assert state["rolled_back"] is False
    assert connection is not None
    checkout.assert_called_once_with()
    barrier.assert_called_once_with(connection, pin.gate.resource.incarnation)
    drained.assert_called_once_with(connection, pin.gate)
    assert state["cluster_mock"].call_count == 2
    assert state["history_reads"] == 2
    assert state["role_reads"] == 2
    assert len(state["install_sql"]) == 4
    assert "maintenance_require_release_owner_v2" in state["install_sql"][0]
    assert "maintenance_record_ready_v2" in state["install_sql"][1]
    assert "maintenance_reconcile_session_v2" in state["install_sql"][2]
    assert "maintenance_backend_tls_pin_v2" in state["install_sql"][3]
    assert engine.begin.call_count == 1
    engine.connect.assert_not_called()


def test_reused_digest_rejects_a_different_legal_pin_before_locks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    approved = _pin()
    tampered = approved.model_copy(update={"reference": "external-approval:substituted"})
    assert tampered != approved
    engine, files, _, state, checkout, _, _ = _wired(monkeypatch, tampered)

    with pytest.raises(ValueError, match="Approved digest"):
        module.install_historical_overlay(
            engine,
            files,
            identity_digest=HASH,
            approved_pin_digest=_digest(approved),
            pin=tampered,
        )

    assert state["locks"] == []
    assert state["began"] == 0
    assert state["install_sql"] == []
    checkout.assert_not_called()
    engine.begin.assert_not_called()


def test_missing_approved_digest_cannot_reach_any_side_effect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin = _pin()
    engine, files, _, state, checkout, _, _ = _wired(monkeypatch, pin)

    with pytest.raises(TypeError, match="approved_pin_digest"):
        module.install_historical_overlay(  # type: ignore[call-arg]
            engine, files, identity_digest=HASH, pin=pin
        )

    assert state["locks"] == []
    assert state["began"] == 0
    checkout.assert_not_called()
    engine.begin.assert_not_called()


@pytest.mark.parametrize("digest", ["0" * 64, "A" * 64, "", None])
def test_wrong_approved_digest_fails_before_locks(
    monkeypatch: pytest.MonkeyPatch, digest: Any
) -> None:
    pin = _pin()
    engine, files, _, state, checkout, _, _ = _wired(monkeypatch, pin)

    with pytest.raises(ValueError, match="Approved digest"):
        module.install_historical_overlay(
            engine,
            files,
            identity_digest=HASH,
            approved_pin_digest=digest,
            pin=pin,
        )

    assert state["locks"] == []
    assert state["began"] == 0
    assert state["install_sql"] == []
    checkout.assert_not_called()
    engine.begin.assert_not_called()


@pytest.mark.parametrize(
    "change",
    [
        {"state": "OPEN"},
        {"epoch": 4},
        {"operation_id": None},
        {"to_release_hash": None},
        {"last_verified_hash": None},
    ],
)
def test_gate_must_be_the_exact_closed_operation(
    monkeypatch: pytest.MonkeyPatch, change: dict[str, Any]
) -> None:
    pin = _pin().model_copy(update={"gate": _gate().model_copy(update=change)})
    engine, files, _, state, checkout, _, _ = _wired(monkeypatch, pin)

    with pytest.raises(ValueError, match="CLOSED gate|exact gate"):
        _install_approved_fixture(engine, files, pin)

    assert state["locks"] == []
    assert state["began"] == 0
    checkout.assert_not_called()


@pytest.mark.parametrize(
    "resource_change",
    [
        {"cluster": {"host": "127.0.0.1", "port": 63372}},
        {"database": {"name": "other_test", "oid": 16384, "app_role": "ts_test"}},
        {"database": {"name": "ai_investment_test", "oid": 16384, "app_role": "other"}},
    ],
)
def test_resource_must_be_the_exact_dedicated_test_source(
    monkeypatch: pytest.MonkeyPatch, resource_change: dict[str, Any]
) -> None:
    resource = _resource().model_copy(
        update={
            "database": _resource().database.model_copy(update=resource_change.get("database", {})),
            "cluster": _resource().cluster.model_copy(update=resource_change.get("cluster", {})),
        }
    )
    pin = _pin().model_copy(update={"gate": _gate().model_copy(update={"resource": resource})})
    engine, files, _, state, _, _, _ = _wired(monkeypatch, pin)

    with pytest.raises(ValueError, match="exact dedicated TEST resource"):
        _install_approved_fixture(engine, files, pin)

    assert state["locks"] == []
    assert state["began"] == 0


def test_control_root_and_incarnation_must_match_the_pin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin = _pin()
    engine, files, _, state, _, _, _ = _wired(monkeypatch, pin, root=Path("D:/pg/other-control"))
    with pytest.raises(ValueError, match="canonical maintenance control root"):
        _install_approved_fixture(engine, files, pin)
    assert state["locks"] == []

    engine, files, _, state, _, _, _ = _wired(
        monkeypatch, pin, incarnation="00000000-0000-4000-8000-000000000002"
    )
    with pytest.raises(ValueError, match="different resource"):
        _install_approved_fixture(engine, files, pin)
    assert state["locks"] == []


def test_checkout_must_match_before_locks(monkeypatch: pytest.MonkeyPatch) -> None:
    pin = _pin()
    engine, files, _, state, checkout, _, _ = _wired(monkeypatch, pin)
    checkout.return_value = ("e" * 40, CHECKOUT_TREE)

    with pytest.raises(ValueError, match="checkout"):
        _install_approved_fixture(engine, files, pin)

    assert state["locks"] == []
    assert state["began"] == 0


@pytest.mark.parametrize(
    "asset,change",
    [
        ("release_sha256", "0" * 64),
        ("ready_sha256", "0" * 64),
        ("reconcile_sha256", "0" * 64),
        ("transport_sha256", "0" * 64),
    ],
)
def test_asset_hash_mismatch_fails_before_locks(
    monkeypatch: pytest.MonkeyPatch, asset: str, change: str
) -> None:
    pin = _pin().model_copy(update={"assets": _pin().assets.model_copy(update={asset: change})})
    engine, files, _, state, _, _, _ = _wired(monkeypatch, pin)

    with pytest.raises(ValueError, match="SQL asset|transport SQL"):
        _install_approved_fixture(engine, files, pin)

    assert state["locks"] == []
    assert state["began"] == 0


@pytest.mark.parametrize(
    "snippet",
    [
        "CREATE ROLE synthetic;",
        "ALTER ROLE t18p_operator LOGIN;",
        "SET ROLE t18p_gate_owner;",
        "ALTER DEFAULT PRIVILEGES GRANT EXECUTE ON FUNCTIONS TO PUBLIC;",
        (
            "GRANT EXECUTE ON FUNCTION "
            "platform.maintenance_issue_release_v2(text,text,text) TO t18p_operator;"
        ),
        "GRANT SELECT ON platform.maintenance_gate TO PUBLIC;",
        "UPDATE platform.maintenance_events SET result = 'APPLIED';",
        "DELETE FROM platform.maintenance_events;",
        "TRUNCATE platform.maintenance_events;",
        "ALTER TABLE platform.maintenance_gate ADD COLUMN synthetic int;",
        "CREATE TABLE platform.synthetic (id int);",
        "DROP FUNCTION platform.maintenance_issue_release_v2(text,text,text);",
        "IF (OLD.state, NEW.state) NOT IN (('CLOSED','OPEN')) THEN",
        "ALTER TABLE platform.maintenance_events ADD COLUMN synthetic int;",
    ],
)
def test_structural_asset_guard_rejects_forbidden_edits(snippet: str) -> None:
    base, _ = module._load_asset("release")
    with pytest.raises(ValueError):
        module._qualify_asset_text("release", base + "\n" + snippet + "\n")


def test_known_assets_pass_the_structural_guard() -> None:
    for name in ("release", "ready", "reconcile"):
        sql, _ = module._load_asset(name)
        module._qualify_asset_text(name, sql)
    module._qualify_asset_text(
        "transport",
        render_release_transport_sql(issuer_dn=ISSUER, client_serial=SERIAL),
    )


def test_release_asset_must_protect_every_session_lifecycle_event() -> None:
    base, _ = module._load_asset("release")
    weakened = base.replace(
        "NEW.event_kind IN ('SESSION_BEGIN', 'SESSION_END', 'SESSION_RECONCILED')",
        "NEW.event_kind = 'SESSION_RECONCILED'",
    )
    assert weakened != base
    with pytest.raises(ValueError, match="session lifecycle"):
        module._qualify_asset_text("release", weakened)


@pytest.mark.parametrize(
    "change",
    [
        {"to_state": "VERIFYING"},
        {"expected_epoch": 1, "actual_epoch": 2},
        {"event_seq": 1},
        {"result": "REJECTED"},
        {"release_hash": None},
    ],
)
def test_approved_exception_must_be_the_exact_known_edge(change: dict[str, Any]) -> None:
    exception = _pin().approved_exception.model_copy(update=change)
    with pytest.raises(ValueError, match="known exact edge"):
        module._validate_exception(exception, _gate())


def test_history_tail_mismatch_fails_before_install(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin = _pin()
    tail = list(pin.history_tail)
    tail[2] = tail[2].model_copy(update={"event_hash": "9" * 64})
    pin = pin.model_copy(update={"history_tail": tuple(tail)})
    engine, files, _, state, _, _, _ = _wired(monkeypatch, pin)

    with pytest.raises(ValueError, match="ordered maintenance history tail"):
        _install_approved_fixture(engine, files, pin)

    assert state["install_sql"] == []
    assert state["committed"] == 0
    assert state["rolled_back"] is True


def test_unapproved_illegal_transition_is_rejected_before_install(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin = _pin()
    events = _known_events()
    events[4] = _event(
        5,
        "STATE_TRANSITION",
        "OPEN",
        "VERIFYING",
        1,
        2,
        f"{5:064x}",
        events[3]["event_hash"],
    )
    events[5] = _event(
        6,
        "STATE_TRANSITION",
        "VERIFYING",
        "CLOSED",
        2,
        3,
        LAST_HASH,
        events[4]["event_hash"],
    )
    engine, files, _, state, _, _, _ = _wired(monkeypatch, pin, events=events)

    with pytest.raises(ValueError, match="one exact approved historical exception"):
        _install_approved_fixture(engine, files, pin)

    assert state["install_sql"] == []
    assert state["committed"] == 0


def test_pin_rejects_an_unapproved_illegal_edge_before_locks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin = _pin()
    tail = list(pin.history_tail)
    tail[4] = tail[4].model_copy(update={"to_state": "VERIFYING", "from_state": "OPEN"})
    tail[5] = tail[5].model_copy(
        update={
            "from_state": "VERIFYING",
            "prev_event_hash": tail[4].event_hash,
        }
    )
    pin = pin.model_copy(update={"history_tail": tuple(tail)})
    engine, files, _, state, _, _, _ = _wired(monkeypatch, pin)

    with pytest.raises(ValueError, match="unapproved state transition"):
        _install_approved_fixture(engine, files, pin)

    assert state["locks"] == []
    assert state["began"] == 0


def test_drain_failure_prevents_install(monkeypatch: pytest.MonkeyPatch) -> None:
    pin = _pin()
    engine, files, _, state, _, _, drained = _wired(monkeypatch, pin)
    drained.side_effect = ValueError("not drained")

    with pytest.raises(ValueError, match="not drained"):
        _install_approved_fixture(engine, files, pin)

    assert state["install_sql"] == []
    assert state["committed"] == 0
    assert state["rolled_back"] is True


def test_provision_identity_mismatch_prevents_barrier_and_install(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin = _pin()
    engine, files, _, state, _, barrier, _ = _wired(
        monkeypatch,
        pin,
        identity=(
            "t18p_operator",
            "t18p_operator",
            "ai_investment_test",
            "127.0.0.1/32",
            63371,
            16384,
            "read committed",
            "off",
        ),
    )

    with pytest.raises(ValueError, match="provision or physical endpoint"):
        _install_approved_fixture(engine, files, pin)

    barrier.assert_not_called()
    assert state["install_sql"] == []
    assert state["committed"] == 0


def test_post_install_gate_or_history_drift_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin = _pin()
    engine, files, _, state, _, _, _ = _wired(
        monkeypatch,
        pin,
        after_gate=_gate().model_copy(
            update={
                "runtime_session": RuntimeSession(
                    nonce=None,
                    root_process_identity=None,
                    backend_identity=None,
                    start_epoch=None,
                    state="NONE",
                    outcome=None,
                    verification_hash=None,
                )
            }
        ),
    )
    with pytest.raises(ValueError, match="immutable gate or history"):
        _install_approved_fixture(engine, files, pin)
    assert state["committed"] == 0
    assert state["rolled_back"] is True

    engine, files, _, state, _, _, _ = _wired(
        monkeypatch,
        pin,
        after_events=[
            *_known_events(),
            _event(
                7,
                "SESSION_BEGIN",
                "CLOSED",
                "CLOSED",
                3,
                3,
                "7" * 64,
                LAST_HASH,
                session=True,
            ),
        ],
    )
    with pytest.raises(ValueError, match="immutable gate or history|history count"):
        _install_approved_fixture(engine, files, pin)
    assert state["committed"] == 0


def test_role_drift_after_install_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    pin = _pin()
    engine, files, _, state, _, _, _ = _wired(
        monkeypatch,
        pin,
        roles=[
            [("t18p_operator", True, False, False, False, False, False)],
            [("t18p_operator", False, False, False, False, False, False)],
        ],
    )

    with pytest.raises(ValueError, match="role state"):
        _install_approved_fixture(engine, files, pin)

    assert state["committed"] == 0


def test_privilege_activation_after_install_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin = _pin()
    engine, files, _, state, _, _, _ = _wired(
        monkeypatch,
        pin,
        violations=[("function", "t18p_operator", "platform.maintenance_issue_release_v2")],
    )

    with pytest.raises(ValueError, match="unexpected SQL privileges"):
        _install_approved_fixture(engine, files, pin)

    assert state["committed"] == 0


def test_commit_failure_is_reported_as_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    pin = _pin()
    engine, files, _, state, _, _, _ = _wired(monkeypatch, pin, commit_error=True)

    with pytest.raises(module.InstallCommitUnknown) as captured:
        _install_approved_fixture(engine, files, pin)

    assert captured.value.reference == pin.reference
    assert captured.value.gate == pin.gate
    assert captured.value.last_event_hash == pin.last_event_hash
    assert state["committed"] == 0


def test_pin_requires_an_external_reference() -> None:
    with pytest.raises(ValidationError):
        module.HistoricalOverlayPin(
            reference="",
            checkout_commit=CHECKOUT_COMMIT,
            checkout_tree=CHECKOUT_TREE,
            issuer_dn=ISSUER,
            client_serial=SERIAL,
            gate=_gate(),
            event_count=6,
            history_tail=tuple(_tail_event(event) for event in _known_events()),
            last_event_hash=LAST_HASH,
            approved_exception=_tail_event(_known_events()[1]),
            assets=_assets(),
        )


def test_invalid_tls_serial_fails_before_locks(monkeypatch: pytest.MonkeyPatch) -> None:
    pin = _pin().model_copy(update={"client_serial": "0"})
    engine, files, _, state, _, _, _ = _wired(monkeypatch, pin)

    with pytest.raises(ValueError, match="client_serial"):
        _install_approved_fixture(engine, files, pin)

    assert state["locks"] == []


def test_lock_busy_prevents_any_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    pin = _pin()
    engine, files, _, state, _, _, _ = _wired(monkeypatch, pin, busy="operator")

    with pytest.raises(LockBusy):
        _install_approved_fixture(engine, files, pin)

    assert state["began"] == 0
    assert state["install_sql"] == []


def test_result_and_module_expose_no_authority_or_cli_surface() -> None:
    assert set(module.HistoricalOverlayInstall.model_fields) == {
        "reference",
        "gate",
        "event_count",
        "last_event_hash",
        "installed",
        "checkout_commit",
        "checkout_tree",
    }
    for name in ("main", "main_cli", "argparse", "open_gate", "activate", "admit", "decide"):
        assert not hasattr(module, name)
    source = Path(module.__file__).read_text(encoding="utf-8")
    assert "__main__" not in source
    assert "GRANT EXECUTE ON FUNCTION platform.maintenance_issue_release_v2" not in source


@pytest.mark.parametrize(
    ("members", "message"),
    [
        (("t18p_tls",), "Partial overlay"),
        (module._OVERLAY_MARKERS, "already exist"),
    ],
)
def test_existing_footprints_are_classified_before_ddl(
    monkeypatch: pytest.MonkeyPatch, members: tuple[str, ...], message: str
) -> None:
    pin = _pin()
    engine, files, _, state, *_ = _wired(monkeypatch, pin, before_members=members)
    with pytest.raises(ValueError, match=message):
        _install_approved_fixture(engine, files, pin)
    assert state["install_sql"] == []
    assert state["rolled_back"] is True


def test_incomplete_post_install_footprint_is_rolled_back(monkeypatch: pytest.MonkeyPatch) -> None:
    pin = _pin()
    engine, files, _, state, *_ = _wired(monkeypatch, pin, after_members=("t18p_tls",))
    with pytest.raises(ValueError, match="footprint is incomplete"):
        _install_approved_fixture(engine, files, pin)
    assert state["rolled_back"] is True
    assert state["committed"] == 0


def test_constraint_only_partial_installation_stops_before_ddl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin = _pin()
    engine, files, _, state, *_ = _wired(monkeypatch, pin, changed_constraint=True)
    with pytest.raises(ValueError, match="baseline event-kind constraint"):
        _install_approved_fixture(engine, files, pin)
    assert not state["install_sql"]


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"after_actor": "unexpected-actor"}, "immutable gate"),
        ({"after_memberships": ((2, 3, 4, False, False, True),)}, "role state or memberships"),
    ],
)
def test_full_gate_row_and_role_membership_drift_are_rejected(
    monkeypatch: pytest.MonkeyPatch, overrides: dict[str, Any], message: str
) -> None:
    pin = _pin()
    engine, files, _, state, *_ = _wired(monkeypatch, pin, **overrides)
    with pytest.raises(ValueError, match=message):
        _install_approved_fixture(engine, files, pin)
    assert state["committed"] == 0 and state["rolled_back"]
