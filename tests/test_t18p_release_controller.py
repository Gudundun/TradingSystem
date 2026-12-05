from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import DBAPIError

from tests.test_t18p_contracts import HASH, active
from tests.test_t18p_release_issue import SID, _manifests, _ready, _verifying
from trading_system.platform import maintenance_release_controller as controller
from trading_system.platform.maintenance_release import ReleaseAuthorization
from trading_system.platform.maintenance_release_transport import (
    CONSUME_TRANSPORT,
    ISSUE_TRANSPORT,
    READY_TRANSPORT,
    RECONCILE_TRANSPORT,
    TEST_DATABASE,
    TEST_HOST,
    TEST_PORT,
)
from trading_system.platform.release_manifest import canonical_bytes


@pytest.mark.parametrize("operation", ["ready", "issue", "consume"])
@pytest.mark.parametrize("failure", [None, "sid", "original", "clock", "commit"])
def test_ready_writer_keeps_all_checks_and_commit_on_the_controlled_path(
    monkeypatch: pytest.MonkeyPatch, failure: str | None, operation: str
) -> None:
    release, measured = _manifests()
    original = b'{"original":"from CAS"}'
    expected = _verifying(release) if operation == "ready" else _ready(release, original)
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
    proof = Mock(
        verified_at=now + timedelta(seconds=int(failure == "clock")),
        operation_id=expected.operation_id,
    )
    authority = ReleaseAuthorization(
        contract="t18.personal-release-authorization@2",
        authorization_id=release.operation_id,
        resource=resource,
        ready_epoch=expected.epoch,
        operation_id=release.operation_id,
        release_hash=release.manifest_hash,
        verification_hash=expected.last_verified_hash or HASH,
        principal=SID,
        expires_at=now + timedelta(minutes=5),
    )
    transport = {"ready": READY_TRANSPORT, "issue": ISSUE_TRANSPORT, "consume": CONSUME_TRANSPORT}[
        operation
    ]

    def scalar(statement: object, params: object = None) -> object:
        assert held == ["operator", "lifecycle", "tls", "cas"]
        if "clock_timestamp()" in str(statement):
            return now
        assert transport in str(statement)
        bound: dict[str, object] = {"original": original.decode(), "principal": SID}
        if operation == "ready":
            bound.update(
                resource=resource.incarnation,
                epoch=expected.epoch,
                operation=expected.operation_id,
            )
        else:
            bound["authorization"] = authority.original_bytes().decode()
        assert params == bound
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
    drain = Mock()
    monkeypatch.setattr(controller, "_verify_drained", drain)
    monkeypatch.setattr(
        controller, "verify_maintenance_cas", lambda _: Mock(read=Mock(return_value=original))
    )
    verify = Mock(return_value=proof)
    if failure == "original":
        verify.side_effect = ValueError("original mismatch")
    monkeypatch.setattr(controller, "verify_verifying_original", verify)
    monkeypatch.setattr(controller, "verify_release_original", verify)
    monkeypatch.setattr(controller, "prepare_release_authorization", Mock(return_value=authority))
    monkeypatch.setattr(controller, "verify_reconciled_release_history", Mock())
    ready = controller.ReleaseController(files, HASH, SID, "fixture")

    def run() -> str:
        if operation == "issue":
            result, event = ready.issue_release(
                expected,
                release,
                measured,
                verification_receipt_digest=HASH,
                expires_at=authority.expires_at,
            )
            assert result == authority
            return event
        if operation == "consume":
            return ready.consume_release(
                expected, release, measured, authority, verification_receipt_digest=HASH
            )
        return ready.record_ready(expected, release, measured, verification_receipt_digest=HASH)

    if failure == "commit":
        if operation == "ready":
            with pytest.raises(controller.ReadyCommitUnknown) as result:
                run()
            assert result.value.operation_id == expected.operation_id
            assert result.value.event_hash == HASH
        else:
            with pytest.raises(controller.ReleaseCommitUnknown) as release_result:
                run()
            assert release_result.value.authorization == authority
            assert release_result.value.event_hash == HASH
            assert release_result.value.consumed is (operation == "consume")
        connection.commit.assert_called_once_with()
    elif failure:
        with pytest.raises(ValueError):
            run()
        connection.commit.assert_not_called()
    else:
        assert run() == HASH
        connection.commit.assert_called_once_with()
    if failure == "sid":
        connect.assert_not_called()
    else:
        assert connect.call_args.kwargs["connect_args"]["sslmode"] == "verify-full"
        assert connect.call_args.kwargs["connect_args"]["hostaddr"] == TEST_HOST
        barrier.assert_called_once_with(connection, resource.incarnation)
        drain.assert_called_once_with(
            connection, expected, writer_logins_restored=operation == "consume"
        )
        files.read_receipt.assert_called_once_with(
            expected.operation_id, HASH, HASH, reconciliation_nonce=None
        )
        engine.dispose.assert_called_once_with()
    if failure in {"sid", "original", "clock"}:
        assert not any(transport in str(call.args[0]) for call in connection.scalar.call_args_list)
    assert not held


@pytest.mark.parametrize("failure", [None, "duplicate_json", "missing_cas", "commit"])
def test_reconciliation_uses_its_own_receipt_and_verifies_every_cas_proof(
    monkeypatch: pytest.MonkeyPatch, failure: str | None
) -> None:
    release, _ = _manifests()
    expected = _verifying(release).model_copy(
        update={"state": "CLOSED", "runtime_session": active()}
    )
    nonce = expected.runtime_session.nonce
    original = canonical_bytes(
        {
            "evidence": {
                f"{item}_evidence_sha256": str(i) * 64
                for i, item in enumerate(("writers", "database", "owner", "in_flight", "cas"), 1)
            },
        }
    )
    if failure == "duplicate_json":
        original = b'{"evidence":{},"evidence":{}}'
    connection = Mock()
    connection.scalar.return_value = HASH
    if failure == "commit":
        connection.commit.side_effect = DBAPIError(None, None, OSError("fixture transport loss"))
    cas = Mock()
    cas.read.return_value = original
    if failure == "missing_cas":
        cas.verify.side_effect = FileNotFoundError("fixture missing evidence")
    monkeypatch.setattr(controller, "verify_maintenance_cas", lambda _: cas)
    files = Mock()
    files.read_receipt.return_value.evidence_sha256 = sha256(original).hexdigest()
    gate = Mock(return_value=nullcontext((connection, Mock(principal=SID), ("code", "tree"))))
    monkeypatch.setattr(controller.ReleaseController, "_locked_gate", gate)
    monkeypatch.setattr(controller.ReleaseController, "_before_write", Mock())
    writer = controller.ReleaseController(files, HASH, SID, "fixture")
    if failure in {"duplicate_json", "missing_cas"}:
        error = ValueError if failure == "duplicate_json" else FileNotFoundError
        with pytest.raises(error):
            writer.record_reconciliation(expected, release, verification_receipt_digest=HASH)
        connection.scalar.assert_not_called()
        connection.commit.assert_not_called()
    elif failure == "commit":
        with pytest.raises(controller.ReconciliationCommitUnknown) as result:
            writer.record_reconciliation(expected, release, verification_receipt_digest=HASH)
        assert result.value.nonce == nonce
        assert result.value.event_hash == HASH
    else:
        assert (
            writer.record_reconciliation(expected, release, verification_receipt_digest=HASH)
            == HASH
        )
        assert [call.args[0] for call in cas.verify.call_args_list] == [
            f"sha256/{str(i) * 2}/{str(i) * 64}" for i in range(1, 6)
        ]
        sql, params = connection.scalar.call_args.args
        assert RECONCILE_TRANSPORT in str(sql)
        assert params["nonce"] == nonce and params["evidence"] == sha256(original).hexdigest()
        connection.commit.assert_called_once_with()
    gate.assert_called_once_with(expected, release, state="CLOSED")
    files.read_receipt.assert_called_once_with(
        expected.operation_id, HASH, HASH, reconciliation_nonce=nonce
    )


def test_reconciliation_rejects_a_changed_manifest_with_the_old_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release, _ = _manifests()
    expected = _verifying(release).model_copy(
        update={"state": "CLOSED", "runtime_session": active()}
    )
    enter = Mock()
    monkeypatch.setattr(controller.ReleaseController, "_locked_gate", enter)
    altered = release.model_copy(update={"code_tree": "0" * 40})
    with pytest.raises(ValueError, match="digest|hash"):
        controller.ReleaseController(Mock(), HASH, SID, "fixture").record_reconciliation(
            expected,
            altered,
            verification_receipt_digest=HASH,
        )
    enter.assert_not_called()
