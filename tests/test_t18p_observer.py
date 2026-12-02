"""Check the observer's evidence policy without starting a database."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest
from sqlalchemy import Connection

from tests.test_t18p_contracts import HASH, NONCE, OTHER, active, backend, gate, resource, root
from trading_system.platform import maintenance_observer as observer
from trading_system.platform.maintenance_lifecycle import StartupEvidence


def _history(*, ended: bool = True) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for seq, (kind, old_state, state, epoch) in enumerate(
        (
            ("INSTALL", None, "CLOSED", 0),
            ("STATE_TRANSITION", "CLOSED", "MIGRATING", 1),
            ("STATE_TRANSITION", "MIGRATING", "VERIFYING", 2),
            ("STATE_TRANSITION", "VERIFYING", "READY_TO_RELEASE", 3),
            ("STATE_TRANSITION", "READY_TO_RELEASE", "OPEN", 4),
            ("SESSION_BEGIN", "OPEN", "OPEN", 4),
            ("SESSION_END", "OPEN", "OPEN", 4),
        ),
        start=1,
    ):
        session_event = kind.startswith("SESSION_")
        rows.append(
            {
                "event_seq": seq,
                "event_kind": kind,
                "from_state": old_state,
                "to_state": state,
                "expected_epoch": epoch - 1 if kind == "STATE_TRANSITION" else epoch,
                "actual_epoch": epoch,
                "operation_key": NONCE,
                "resource_key": NONCE,
                "gate_contract": gate().gate_contract,
                "result": "APPLIED",
                "release_hash": HASH,
                "evidence_sha256": HASH if kind == "STATE_TRANSITION" else None,
                "authorization_id": OTHER if old_state == "READY_TO_RELEASE" else None,
                "verified_hash": True,
                "event_hash": f"{seq:064x}",
                "prev_event_hash": rows[-1]["event_hash"] if rows else None,
                "nonce_key": NONCE if session_event else None,
                "session_start_epoch": 4 if session_event else None,
                "root_process_identity": root().model_dump(mode="json") if session_event else None,
                "backend_identity": backend().model_dump(mode="json") if session_event else None,
            }
        )
    return rows if ended else rows[:-1]


class Harness:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, ended: bool = True) -> None:
        session = active().model_copy(update={"start_epoch": 4})
        if ended:
            session = session.model_copy(update={"state": "CLEAN", "outcome": "COMPLETED"})
        self.snapshot = gate().model_copy(update={"epoch": 4, "runtime_session": session})
        self.gate = Mock(side_effect=lambda _: self.snapshot)
        monkeypatch.setattr(observer, "read_gate", self.gate)
        self.rows = _history(ended=ended)
        self.group_ended = Mock(return_value=True)
        self.backend_ended = True
        self.live_role = "t18p_observer"
        self.connection = MagicMock(spec=Connection)
        self.connection.dialect = SimpleNamespace(name="postgresql")
        self.connection.connection = SimpleNamespace(
            driver_connection=SimpleNamespace(autocommit=False)
        )
        self.connection.in_transaction.return_value = False
        self.connection.execute.side_effect = self._execute
        self.statements: list[str] = []

    def _execute(self, statement: object, params: object = None) -> Mock:
        sql = str(statement)
        self.statements.append(sql.strip())
        result = Mock()
        identity = self.snapshot.resource
        if "FROM pg_catalog.pg_database" in sql:
            result.one.return_value = (
                self.live_role,
                self.live_role,
                identity.database.name,
                identity.database.oid,
                identity.cluster.port,
                identity.cluster.host,
                "repeatable read",
                "on",
            )
        if "FROM platform.maintenance_events" in sql:
            result.mappings.return_value = self.rows
        if "FROM pg_catalog.pg_stat_activity" in sql:
            assert params == {"pid": backend().pid}
            result.scalar_one.return_value = self.backend_ended
        return result

    def start(self, *, verification: str = HASH) -> StartupEvidence:
        return observer.observe_maintenance_start(
            self.connection,
            resource=resource(),
            windows_group_ended=self.group_ended,
            expected_release_hash=HASH,
            expected_verification_hash=verification,
        )

    def read_session(self, nonce: str = NONCE) -> observer.SessionReadback:
        return observer.observe_maintenance_session(
            self.connection,
            resource=resource(),
            nonce=nonce,
            windows_group_ended=self.group_ended,
        )


def test_start_verified_release_and_previous_exit_in_one_read_only_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = Harness(monkeypatch)
    evidence = harness.start()
    assert evidence.gate == harness.snapshot
    assert evidence.predecessor_hash == harness.rows[-1]["event_hash"]
    harness.group_ended.assert_called_once_with(root())
    harness.connection.begin.assert_called_once_with()
    assert harness.statements[0] == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
    assert all(statement.startswith(("SELECT", "SET")) for statement in harness.statements)


@pytest.mark.parametrize("missing", ["windows", "backend"])
def test_start_refuses_unproved_prior_writers(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    harness = Harness(monkeypatch)
    if missing == "windows":
        harness.group_ended.return_value = None
    else:
        harness.backend_ended = False
    with pytest.raises(ValueError, match="departure is unproved"):
        harness.start()


def test_start_refuses_caller_role_before_gate_read(monkeypatch: pytest.MonkeyPatch) -> None:
    harness = Harness(monkeypatch)
    harness.live_role = "t18p_operator"
    with pytest.raises(ValueError, match="does not match"):
        harness.start()
    harness.gate.assert_not_called()


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"verified_hash": False}, "hash-chain"),
        ({"prev_event_hash": HASH}, "hash-chain"),
        ({"actual_epoch": 3}, "discontinuous"),
        ({"root_process_identity": {"pid": 999}}, "validation error"),
    ],
)
def test_start_rejects_conflicting_history(
    monkeypatch: pytest.MonkeyPatch, change: dict[str, Any], error: str
) -> None:
    harness = Harness(monkeypatch)
    harness.rows[-1].update(change)
    with pytest.raises(ValueError, match=error):
        harness.start()
    harness.group_ended.assert_not_called()


def test_start_rejects_wrong_verification_and_active_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = Harness(monkeypatch)
    with pytest.raises(ValueError, match="verified OPEN"):
        harness.start(verification="b" * 64)
    harness = Harness(monkeypatch, ended=False)
    with pytest.raises(ValueError, match="clean session"):
        harness.start()
    harness.group_ended.assert_not_called()


@pytest.mark.parametrize("ended", [True, False])
def test_readback_distinguishes_terminal_commit_from_active_session(
    monkeypatch: pytest.MonkeyPatch, ended: bool
) -> None:
    harness = Harness(monkeypatch, ended=ended)
    readback = harness.read_session()
    assert readback.begin_event_hash == harness.rows[5]["event_hash"]
    assert readback.terminal_event_hash == (harness.rows[-1]["event_hash"] if ended else None)
    assert readback.gate.runtime_session.state == ("CLEAN" if ended else "ACTIVE")
    assert readback.writers_ended is True
    with pytest.raises(ValueError, match="cannot establish"):
        harness.read_session(OTHER)
