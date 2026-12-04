from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import DBAPIError

from tests.test_t18p_contracts import HASH
from tests.test_t18p_release_issue import SID, _manifests, _verifying
from trading_system.platform import maintenance_release_controller as controller
from trading_system.platform.maintenance_release_transport import (
    READY_TRANSPORT,
    TEST_DATABASE,
    TEST_HOST,
    TEST_PORT,
)


@pytest.mark.parametrize("failure", [None, "sid", "original", "clock", "commit"])
def test_ready_writer_keeps_all_checks_and_commit_on_the_controlled_path(
    monkeypatch: pytest.MonkeyPatch, failure: str | None
) -> None:
    release, measured = _manifests()
    expected = _verifying(release)
    resource = expected.resource.model_copy(
        update={
            "cluster": expected.resource.cluster.model_copy(update={"port": TEST_PORT}),
            "database": expected.resource.database.model_copy(update={"name": TEST_DATABASE}),
        }
    )
    expected = expected.model_copy(update={"resource": resource})
    files, engine, connection, tls = Mock(), Mock(), Mock(), Mock()
    files.root = Path(resource.cluster.data_directory).parent / "maintenance-control"
    files.expected.incarnation = resource.incarnation
    files.read_receipt.return_value.evidence_sha256 = HASH
    tls.ca_file, tls.certificate_file, tls.private_key_file = ("ca.crt", "client.crt", "client.key")
    held: list[str] = []

    @contextmanager
    def lock(name: str, digest: str) -> Iterator[None]:
        assert digest == HASH
        held.append(name)
        try:
            yield
        finally:
            assert held.pop() == name

    @contextmanager
    def credentials(root: Path, *, expected_owner_sid: str) -> Iterator[Mock]:
        assert root == files.root.parent and expected_owner_sid == SID
        assert held == ["operator", "lifecycle"]
        held.append("tls")
        try:
            yield tls
        finally:
            assert held.pop() == "tls"

    @contextmanager
    def begin() -> Iterator[Mock]:
        assert held == ["operator", "lifecycle", "tls"]
        yield connection

    now = datetime(2026, 12, 4, tzinfo=UTC)
    original = b'{"original":"from CAS"}'
    proof = Mock(verified_at=now + timedelta(seconds=int(failure == "clock")))

    def scalar(statement: object, params: object = None) -> object:
        assert held == ["operator", "lifecycle", "tls", "cas"]
        if "clock_timestamp()" in str(statement):
            return now
        assert READY_TRANSPORT in str(statement)
        assert params == {
            "resource": resource.incarnation,
            "epoch": expected.epoch,
            "operation": expected.operation_id,
            "original": original.decode(),
            "principal": SID,
        }
        return HASH

    def commit() -> None:
        assert held == ["operator", "lifecycle", "tls", "cas"]
        if failure == "commit":
            raise DBAPIError(None, None, OSError("fixture transport loss"))

    files.lock.side_effect = lock
    engine.begin.side_effect = begin
    connection.scalar.side_effect = scalar
    connection.commit.side_effect = commit
    connect = Mock(return_value=engine)
    barrier = Mock()
    monkeypatch.setattr(controller, "create_engine", connect)
    monkeypatch.setattr(controller, "hold_release_credentials", credentials)
    monkeypatch.setattr(
        controller,
        "maintenance_checkout_identity",
        lambda: (release.code_commit, release.code_tree),
    )
    monkeypatch.setattr(
        controller,
        "observe_windows_root",
        lambda _: Mock(principal=SID + "-9" if failure == "sid" else SID),
    )
    monkeypatch.setattr(controller, "verify_windows_root", Mock())
    monkeypatch.setattr(controller, "_read_operator", lambda *_: expected)
    monkeypatch.setattr(controller, "_lock_database_barrier", barrier)
    monkeypatch.setattr(controller, "_verify_drained", Mock())
    monkeypatch.setattr(
        controller, "verify_maintenance_cas", lambda _: Mock(read=Mock(return_value=original))
    )
    verify = Mock(return_value=proof)
    if failure == "original":
        verify.side_effect = ValueError("original mismatch")
    monkeypatch.setattr(controller, "verify_verifying_original", verify)
    monkeypatch.setattr(controller, "verify_reconciled_release_history", Mock())
    ready = controller.ReleaseController(files, HASH, SID, "fixture")
    if failure == "commit":
        with pytest.raises(controller.ReadyCommitUnknown) as result:
            ready.record_ready(expected, release, measured, verification_receipt_digest=HASH)
        assert result.value.operation_id == expected.operation_id
        assert result.value.event_hash == HASH
        connection.commit.assert_called_once_with()
    elif failure:
        with pytest.raises(ValueError):
            ready.record_ready(expected, release, measured, verification_receipt_digest=HASH)
        connection.commit.assert_not_called()
    else:
        assert (
            ready.record_ready(expected, release, measured, verification_receipt_digest=HASH)
            == HASH
        )
        connection.commit.assert_called_once_with()
    if failure == "sid":
        connect.assert_not_called()
    else:
        assert connect.call_args.kwargs["connect_args"]["sslmode"] == "verify-full"
        assert connect.call_args.kwargs["connect_args"]["hostaddr"] == TEST_HOST
        barrier.assert_called_once_with(connection, resource.incarnation)
        files.read_receipt.assert_called_once_with(expected.operation_id, HASH, HASH)
        engine.dispose.assert_called_once_with()
    if failure in {"sid", "original", "clock"}:
        assert not any(
            READY_TRANSPORT in str(call.args[0]) for call in connection.scalar.call_args_list
        )
    assert not held
