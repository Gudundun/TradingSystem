"""Offline boundary tests for the two T18 migration phase registrations."""

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
from typing import Any, Literal, cast
from unittest.mock import Mock

import pytest
from sqlalchemy import Connection, Engine
from sqlalchemy.exc import DBAPIError

from tests.test_t18p_contracts import NOW, gate
from tests.test_t18p_manifest import contents
from trading_system.platform import maintenance_close
from trading_system.platform import maintenance_migration_stage as stage
from trading_system.platform.maintenance_contracts import (
    GateSnapshot,
    RuntimeSession,
)
from trading_system.platform.maintenance_io import MaintenanceFiles
from trading_system.platform.release_manifest import (
    ReleaseManifest,
    canonical_bytes,
    canonical_digest,
    seal_release,
)

HASH = "a" * 64
EVENT_HASH = "d" * 64
ToState = Literal["MIGRATING", "VERIFYING"]


def _release() -> ReleaseManifest:
    return seal_release(contents())


def _empty_session() -> RuntimeSession:
    return RuntimeSession(
        nonce=None,
        root_process_identity=None,
        backend_identity=None,
        start_epoch=None,
        state="NONE",
        outcome=None,
        verification_hash=None,
    )


def _closed(release: ReleaseManifest) -> GateSnapshot:
    return GateSnapshot.model_validate(
        {
            **gate().model_dump(),
            "state": "CLOSED",
            "epoch": 0,
            "resource": release.config_profile.resource.model_dump(),
            "operation_id": None,
            "from_release_hash": None,
            "to_release_hash": None,
            "last_verified_hash": None,
            "runtime_session": _empty_session().model_dump(),
        }
    )


def _intent(release: ReleaseManifest, closed: GateSnapshot) -> stage.MigrationIntent:
    return stage.MigrationIntent(
        contract=stage.INTENT_CONTRACT,
        intent_id="00000000-0000-0000-0000-000000000010",
        resource=closed.resource,
        operation_id=release.operation_id,
        from_epoch=closed.epoch,
        from_release_hash=closed.to_release_hash,
        to_release_hash=release.manifest_hash,
        observed_schema_revision=release.observed_schema_revision,
        target_schema_revision=release.target_revision,
        migration_chain=release.migration_chain,
        approval=stage.MigrationApprovalRef(
            kind="MIGRATION_APPROVAL",
            approval_id="00000000-0000-0000-0000-000000000011",
            sha256="c" * 64,
        ),
        approved_by="S-1-5-21-123-456-789-1001",
        approved_at=release.created_at,
    )


def _migrating(closed: GateSnapshot, intent: stage.MigrationIntent) -> GateSnapshot:
    return closed.model_copy(
        update={
            "state": "MIGRATING",
            "epoch": closed.epoch + 1,
            "operation_id": intent.operation_id,
            "from_release_hash": intent.from_release_hash,
            "to_release_hash": intent.to_release_hash,
        }
    )


def _outcome(
    release: ReleaseManifest,
    intent: stage.MigrationIntent,
    *,
    observed: str | None = None,
) -> stage.MigrationOutcome:
    return stage.MigrationOutcome(
        contract=stage.OUTCOME_CONTRACT,
        intent_sha256=intent.evidence_sha256(),
        resource=release.config_profile.resource,
        operation_id=release.operation_id,
        observed_schema_revision=observed or release.target_revision,
        target_schema_revision=release.target_revision,
        migration_chain=release.migration_chain,
        schema_inventory_sha256=canonical_digest({"synthetic": "schema"}),
        measured_at=release.created_at,
        measured_by="t18p_operator",
    )


def _receipt(
    expected: GateSnapshot,
    to_state: ToState,
    evidence: str,
) -> stage.MigrationStageReceipt:
    operation_id = _release().operation_id
    return stage.MigrationStageReceipt(
        resource=expected.resource,
        operation_id=operation_id,
        from_state=cast(Literal["CLOSED", "MIGRATING"], expected.state),
        to_state=to_state,
        expected_epoch=expected.epoch,
        actual_epoch=expected.epoch + 1,
        event_hash=EVENT_HASH,
        evidence_sha256=evidence,
    )


@contextmanager
def _test_operator_transaction(
    engine: Engine,
    files: MaintenanceFiles,
    identity_digest: str,
    expected: GateSnapshot,
) -> Iterator[Connection]:
    if files.expected.incarnation != expected.resource.incarnation or files.root != (
        Path(expected.resource.cluster.data_directory).parent / "maintenance-control"
    ):
        raise ValueError("Migration phase requires the admitted maintenance control root")
    with files.lock("operator", identity_digest), files.lock("lifecycle", identity_digest):
        with engine.begin() as connection:
            if maintenance_close._read_operator(connection, expected) != expected:
                raise ValueError("Migration gate changed before the transaction barrier")
            maintenance_close._lock_database_barrier(connection, expected.resource.incarnation)
            with files.lock("cas", identity_digest):
                if maintenance_close._read_operator(connection, expected) != expected:
                    raise ValueError("Migration gate changed under the database barrier")
                maintenance_close._verify_drained(connection, expected)
                yield connection


def _record_closed(
    engine: Any,
    files: Any,
    expected: GateSnapshot,
    intent: stage.MigrationIntent,
    release: ReleaseManifest,
    *,
    schema_engine: Any,
    approved_digest: str,
    before_write: Callable[[], None],
) -> stage.MigrationStageReceipt:
    validated = stage._validate_intent(expected, intent, release, source_state="CLOSED")
    with _test_operator_transaction(engine, files, HASH, expected) as connection:
        return stage._record_closed_to_migrating_locked(
            connection,
            expected,
            validated,
            schema_engine=schema_engine,
            approved_digest=approved_digest,
            before_write=before_write,
        )


def _record_verifying(
    engine: Any,
    files: Any,
    expected: GateSnapshot,
    intent: stage.MigrationIntent,
    release: ReleaseManifest,
    *,
    schema_engine: Any,
    approved_digest: str,
    before_write: Callable[[], None],
) -> tuple[stage.MigrationStageReceipt, stage.MigrationOutcome]:
    validated = stage._validate_intent(expected, intent, release, source_state="MIGRATING")
    with _test_operator_transaction(engine, files, HASH, expected) as connection:
        return stage._record_migrating_to_verifying_locked(
            connection,
            expected,
            validated,
            schema_engine=schema_engine,
            approved_digest=approved_digest,
            before_write=before_write,
        )


def _trace_lock(
    trace: list[str],
) -> Callable[[str, str], AbstractContextManager[None]]:
    @contextmanager
    def lock(kind: str, digest: str) -> Iterator[None]:
        assert digest == HASH
        trace.append(kind)
        try:
            yield
        finally:
            trace.append(f"release {kind}")

    return lock


def test_intent_rejects_same_revision_or_revision_outside_chain() -> None:
    release = _release()
    closed = _closed(release)
    intent = _intent(release, closed)
    data = intent.model_dump()
    with pytest.raises(ValueError, match="different schema revision"):
        stage.MigrationIntent.model_validate(
            {
                **data,
                "observed_schema_revision": data["target_schema_revision"],
                "target_schema_revision": data["target_schema_revision"],
            }
        )
    with pytest.raises(ValueError, match="outside"):
        stage.MigrationIntent.model_validate({**data, "observed_schema_revision": "unknown"})


def test_release_with_mismatched_tested_sha_is_rejected() -> None:
    release = seal_release(contents().model_copy(update={"tested_sha": "a" * 40}))
    closed = _closed(release)
    intent = _intent(release, closed)
    with pytest.raises(ValueError, match="does not match the migration intent"):
        stage._validate_intent(closed, intent, release, source_state="CLOSED")


def test_migrating_phase_must_directly_follow_the_intent_epoch() -> None:
    release = _release()
    closed = _closed(release)
    intent = _intent(release, closed)
    skipped = closed.model_copy(update={"state": "MIGRATING", "epoch": closed.epoch + 2})
    with pytest.raises(ValueError, match="directly follow"):
        stage._validate_intent(skipped, intent, release, source_state="MIGRATING")


def test_closed_registration_rejects_actual_revision_outside_intent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = _release()
    expected = _closed(release)
    intent = _intent(release, expected)
    files, engine, connection = Mock(), Mock(), Mock()
    files.root = Path(expected.resource.cluster.data_directory).parent / "maintenance-control"
    files.expected.incarnation = expected.resource.incarnation
    files.lock.side_effect = _trace_lock([])

    @contextmanager
    def begin() -> Iterator[Mock]:
        yield connection

    engine.begin.side_effect = begin
    measurement = Mock()
    monkeypatch.setattr(stage, "_schema_snapshot", lambda *_: nullcontext(measurement))
    monkeypatch.setattr(stage, "_verify_approval_original", Mock())
    monkeypatch.setattr(maintenance_close, "_read_operator", Mock(return_value=expected))
    monkeypatch.setattr(maintenance_close, "_lock_database_barrier", Mock())
    monkeypatch.setattr(maintenance_close, "_verify_drained", Mock())
    monkeypatch.setattr(stage, "_read_schema_revision", Mock(return_value=release.target_revision))
    advance = Mock()
    monkeypatch.setattr(stage, "_advance_migration_stage", advance)

    with pytest.raises(ValueError, match="approved CLOSED source"):
        _record_closed(
            engine,
            files,
            expected,
            intent,
            release,
            schema_engine=Mock(),
            approved_digest=intent.approval.sha256,
            before_write=lambda: None,
        )
    advance.assert_not_called()
    connection.commit.assert_not_called()


def test_drain_failure_stops_before_the_phase_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = _release()
    expected = _closed(release)
    intent = _intent(release, expected)
    files, engine, connection = Mock(), Mock(), Mock()
    files.root = Path(expected.resource.cluster.data_directory).parent / "maintenance-control"
    files.expected.incarnation = expected.resource.incarnation
    files.lock.side_effect = _trace_lock([])

    @contextmanager
    def begin() -> Iterator[Mock]:
        yield connection

    engine.begin.side_effect = begin
    monkeypatch.setattr(maintenance_close, "_read_operator", Mock(return_value=expected))
    monkeypatch.setattr(maintenance_close, "_lock_database_barrier", Mock())
    monkeypatch.setattr(
        maintenance_close, "_verify_drained", Mock(side_effect=ValueError("not drained"))
    )
    advance = Mock()
    monkeypatch.setattr(stage, "_advance_migration_stage", advance)

    with pytest.raises(ValueError, match="not drained"):
        _record_closed(
            engine,
            files,
            expected,
            intent,
            release,
            schema_engine=Mock(),
            approved_digest=intent.approval.sha256,
            before_write=lambda: None,
        )
    advance.assert_not_called()
    connection.commit.assert_not_called()


def test_closed_to_migrating_holds_locks_and_records_exact_intent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = _release()
    expected = _closed(release)
    intent = _intent(release, expected)
    receipt = _receipt(expected, "MIGRATING", intent.evidence_sha256())
    trace: list[str] = []
    files, engine, connection = Mock(), Mock(), Mock()
    files.root = Path(expected.resource.cluster.data_directory).parent / "maintenance-control"
    files.expected.incarnation = expected.resource.incarnation
    files.lock.side_effect = _trace_lock(trace)

    @contextmanager
    def begin() -> Iterator[Mock]:
        trace.append("transaction")
        yield connection

    engine.begin.side_effect = begin
    measurement = Mock()
    monkeypatch.setattr(stage, "_schema_snapshot", lambda *_: nullcontext(measurement))
    monkeypatch.setattr(stage, "_verify_approval_original", Mock())
    monkeypatch.setattr(maintenance_close, "_read_operator", Mock(return_value=expected))
    monkeypatch.setattr(
        maintenance_close,
        "_lock_database_barrier",
        Mock(side_effect=lambda *_: trace.append("db barrier")),
    )
    monkeypatch.setattr(
        maintenance_close, "_verify_drained", Mock(side_effect=lambda *_: trace.append("drained"))
    )
    monkeypatch.setattr(
        stage, "_read_schema_revision", Mock(return_value=intent.observed_schema_revision)
    )

    def advance(*_: object, **__: object) -> stage.MigrationStageReceipt:
        trace.append("advance")
        return receipt

    advance_mock = Mock(side_effect=advance)
    monkeypatch.setattr(stage, "_advance_migration_stage", advance_mock)
    retain = Mock(side_effect=lambda *_: trace.append("retain"))
    monkeypatch.setattr(stage, "_retain_phase_original", retain)
    connection.commit.side_effect = lambda: trace.append("commit")

    assert (
        _record_closed(
            engine,
            files,
            expected,
            intent,
            release,
            schema_engine=Mock(),
            approved_digest=intent.approval.sha256,
            before_write=lambda: trace.append("before_write"),
        )
        == receipt
    )
    assert trace == [
        "operator",
        "lifecycle",
        "transaction",
        "db barrier",
        "cas",
        "drained",
        "drained",
        "before_write",
        "retain",
        "advance",
        "commit",
        "release cas",
        "release lifecycle",
        "release operator",
    ]
    retain.assert_called_once_with(
        expected, intent.model_dump(mode="json"), intent.evidence_sha256()
    )
    assert advance_mock.call_args.args[2:] == ("MIGRATING", intent.evidence_sha256())
    assert advance_mock.call_args.kwargs == {"intent": intent}


def test_closed_to_migrating_rejects_wrong_phase_before_locks() -> None:
    release = _release()
    intent = _intent(release, _closed(release))
    files = Mock()
    with pytest.raises(ValueError, match="requires CLOSED"):
        _record_closed(
            Mock(),
            files,
            gate(),
            intent,
            release,
            schema_engine=Mock(),
            approved_digest=intent.approval.sha256,
            before_write=lambda: None,
        )
    files.lock.assert_not_called()


def test_migrating_to_verifying_measures_and_records_the_actual_outcome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = _release()
    closed = _closed(release)
    intent = _intent(release, closed)
    expected = _migrating(closed, intent)
    outcome = _outcome(release, intent)
    receipt = _receipt(expected, "VERIFYING", outcome.evidence_sha256())
    trace: list[str] = []
    files, engine, connection = Mock(), Mock(), Mock()
    files.root = Path(expected.resource.cluster.data_directory).parent / "maintenance-control"
    files.expected.incarnation = expected.resource.incarnation
    files.lock.side_effect = _trace_lock(trace)

    @contextmanager
    def begin() -> Iterator[Mock]:
        trace.append("transaction")
        yield connection

    engine.begin.side_effect = begin
    measurement = Mock()
    monkeypatch.setattr(stage, "_schema_snapshot", lambda *_: nullcontext(measurement))
    monkeypatch.setattr(stage, "_verify_approval_original", Mock())
    monkeypatch.setattr(maintenance_close, "_read_operator", Mock(return_value=expected))
    monkeypatch.setattr(
        maintenance_close,
        "_lock_database_barrier",
        Mock(side_effect=lambda *_: trace.append("db barrier")),
    )
    monkeypatch.setattr(
        maintenance_close, "_verify_drained", Mock(side_effect=lambda *_: trace.append("drained"))
    )

    def measure(*_: object) -> tuple[stage.MigrationOutcome, dict[str, str]]:
        trace.append("measure")
        return outcome, {"synthetic": "schema"}

    def advance(*_: object, **__: object) -> stage.MigrationStageReceipt:
        trace.append("advance")
        return receipt

    monkeypatch.setattr(stage, "_verify_registered_intent", Mock())
    measure_mock = Mock(side_effect=measure)
    advance_mock = Mock(side_effect=advance)
    monkeypatch.setattr(stage, "_measure_migration_outcome", measure_mock)
    monkeypatch.setattr(stage, "_advance_migration_stage", advance_mock)
    retain = Mock(side_effect=lambda *_: trace.append("retain"))
    monkeypatch.setattr(stage, "_retain_phase_original", retain)
    connection.commit.side_effect = lambda: trace.append("commit")

    actual_receipt, actual_outcome = _record_verifying(
        engine,
        files,
        expected,
        intent,
        release,
        schema_engine=Mock(),
        approved_digest=intent.approval.sha256,
        before_write=lambda: trace.append("before_write"),
    )
    assert (actual_receipt, actual_outcome) == (receipt, outcome)
    assert retain.call_args.args == (
        expected,
        outcome.model_dump(mode="json"),
        outcome.evidence_sha256(),
    )
    assert measure_mock.call_args.args == (measurement, intent)
    assert advance_mock.call_args.args[2:] == ("VERIFYING", outcome.evidence_sha256())
    assert trace == [
        "operator",
        "lifecycle",
        "transaction",
        "db barrier",
        "cas",
        "drained",
        "measure",
        "drained",
        "before_write",
        "retain",
        "retain",
        "advance",
        "commit",
        "release cas",
        "release lifecycle",
        "release operator",
    ]


def test_advance_writes_only_the_phase_and_atomic_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = _release()
    expected = _closed(release).model_copy(
        update={
            "operation_id": "00000000-0000-0000-0000-000000000099",
            "to_release_hash": "e" * 64,
        }
    )
    intent = _intent(release, expected)
    target = _migrating(expected, intent)
    connection = Mock()
    statements: list[str] = []

    def execute(statement: object, _: object = None) -> Mock:
        statements.append(str(statement))
        result = Mock()
        result.rowcount = 1
        return result

    connection.execute.side_effect = execute
    connection.scalar.return_value = EVENT_HASH
    monkeypatch.setattr(stage, "read_gate", Mock(side_effect=[expected, target]))

    receipt = stage._advance_migration_stage(connection, expected, "MIGRATING", HASH, intent=intent)
    assert receipt.event_hash == EVENT_HASH
    assert receipt.to_state == "MIGRATING"
    assert receipt.operation_id == intent.operation_id
    params = connection.execute.call_args.args[1]
    assert params["old_operation"] == expected.operation_id
    assert params["old_release"] == expected.to_release_hash
    assert params["from_release"] == expected.to_release_hash
    assert params["release"] == release.manifest_hash
    assert statements[0].endswith("FOR UPDATE")
    assert "SET LOCAL synchronous_commit" in statements[1]
    update = statements[2]
    assert "SET state=:after" in update
    assert "last_verified_hash" not in update
    assert "to_release_hash=:release" in update
    insert = str(connection.scalar.call_args.args[0])
    assert "INSERT INTO platform.maintenance_events" in insert
    assert "RETURNING event_hash" in insert
    assert connection.scalar.call_args.args[1]["evidence"] == HASH
    assert connection.scalar.call_args.args[1]["authorization"] == intent.approval.approval_id
    assert all(
        not any(token in statement.upper() for token in ("CREATE ", "ALTER ", "DROP ", "TRUNCATE "))
        for statement in statements
    )


def test_commit_unknown_preserves_receipt_and_definite_constraint_failure_does_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    receipt = _receipt(_closed(_release()), "MIGRATING", HASH)
    connection = Mock()
    connection.commit.side_effect = DBAPIError(
        "COMMIT", {}, RuntimeError("connection lost"), connection_invalidated=True
    )
    with pytest.raises(stage.MigrationStageCommitUnknown) as caught:
        stage._commit_phase(connection, receipt)
    assert caught.value.receipt == receipt

    class CompletionUnknown(RuntimeError):
        sqlstate = "40003"

    connection.commit.side_effect = DBAPIError(
        "COMMIT", {}, CompletionUnknown(), connection_invalidated=False
    )
    with pytest.raises(stage.MigrationStageCommitUnknown) as caught:
        stage._commit_phase(connection, receipt)
    assert caught.value.receipt == receipt

    class ConstraintError(RuntimeError):
        sqlstate = "23514"

    original = ConstraintError("constraint")
    connection.commit.side_effect = DBAPIError("COMMIT", {}, original, connection_invalidated=False)
    with pytest.raises(DBAPIError):
        stage._commit_phase(connection, receipt)


def test_measure_outcome_uses_revision_and_canonical_schema_inventory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = _release()
    intent = _intent(release, _closed(release))
    connection = Mock()
    connection.scalar.side_effect = [NOW, "t18p_operator"]
    monkeypatch.setattr(stage, "_read_schema_revision", Mock(return_value="final"))
    monkeypatch.setattr(stage, "_schema_inventory", Mock(return_value={"synthetic": "schema"}))

    outcome, inventory = stage._measure_migration_outcome(connection, intent)
    assert inventory == {"synthetic": "schema"}
    assert outcome.intent_sha256 == intent.evidence_sha256()
    assert outcome.observed_schema_revision == "final"
    assert outcome.schema_inventory_sha256 == canonical_digest({"synthetic": "schema"})

    monkeypatch.setattr(stage, "_read_schema_revision", Mock(return_value="base"))
    with pytest.raises(ValueError, match="not the approved target"):
        stage._measure_migration_outcome(connection, intent)


def test_schema_revision_distinguishes_empty_from_ambiguous_heads() -> None:
    connection = Mock()
    connection.scalar.return_value = None
    assert stage._read_schema_revision(connection) == "empty"

    connection.scalar.return_value = "public.alembic_version"
    connection.scalars.return_value.all.return_value = ["base", "final"]
    with pytest.raises(ValueError, match="Exactly one"):
        stage._read_schema_revision(connection)


def _history_event(
    expected: GateSnapshot,
    to_state: str,
    evidence: str,
    authorization_id: str | None = None,
) -> dict[str, Any]:
    return {
        "event_kind": "STATE_TRANSITION",
        "result": "APPLIED",
        "operation_key": expected.operation_id,
        "resource_key": expected.resource.incarnation,
        "from_state": expected.state,
        "to_state": to_state,
        "expected_epoch": expected.epoch,
        "actual_epoch": expected.epoch + 1,
        "release_hash": expected.to_release_hash,
        "evidence_sha256": evidence,
        "authorization_id": authorization_id,
        "event_hash": EVENT_HASH,
    }


def test_observer_readback_distinguishes_absence_from_exact_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = _release()
    closed = _closed(release)
    intent = _intent(release, closed)
    evidence = intent.evidence_sha256()
    migrating = _migrating(closed, intent)
    connection = Mock()

    @contextmanager
    def snapshot(_: object, __: object) -> Iterator[None]:
        yield

    monkeypatch.setattr(stage, "_observer_snapshot", snapshot)
    monkeypatch.setattr(stage, "verify_maintenance_cluster", Mock())
    read = Mock(
        side_effect=[
            (closed, []),
            (
                migrating,
                [
                    {
                        **_history_event(
                            closed, "MIGRATING", evidence, intent.approval.approval_id
                        ),
                        "operation_key": intent.operation_id,
                        "release_hash": intent.to_release_hash,
                    }
                ],
            ),
        ]
    )
    monkeypatch.setattr(stage, "_read_history", read)
    check_original = Mock()
    monkeypatch.setattr(stage, "_verify_observed_original", check_original)

    assert (
        stage.observe_migration_stage(
            connection,
            closed,
            intent=intent,
            to_state="MIGRATING",
            expected_evidence_sha256=evidence,
        )
        is None
    )
    check_original.assert_not_called()
    receipt = stage.observe_migration_stage(
        connection,
        closed,
        intent=intent,
        to_state="MIGRATING",
        expected_evidence_sha256=evidence,
        event_hash=EVENT_HASH,
    )
    assert receipt is not None
    assert receipt.event_hash == EVENT_HASH
    assert receipt.evidence_sha256 == evidence
    check_original.assert_called_once_with(closed, intent, evidence)


def test_observer_does_not_treat_missing_event_as_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = _release()
    closed = _closed(release)
    intent = _intent(release, closed)
    migrating = _migrating(closed, intent)

    @contextmanager
    def snapshot(_: object, __: object) -> Iterator[None]:
        yield

    monkeypatch.setattr(stage, "_observer_snapshot", snapshot)
    monkeypatch.setattr(stage, "verify_maintenance_cluster", Mock())
    monkeypatch.setattr(stage, "_read_history", Mock(return_value=(migrating, [])))

    with pytest.raises(ValueError, match="lacks its exact applied event"):
        stage.observe_migration_stage(
            Mock(),
            closed,
            intent=intent,
            to_state="MIGRATING",
            expected_evidence_sha256=intent.evidence_sha256(),
        )


def test_verifying_rejects_a_substituted_migration_intent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = _release()
    closed = _closed(release)
    intent = _intent(release, closed)
    expected = _migrating(closed, intent)
    event = {
        "result": "APPLIED",
        "event_kind": "STATE_TRANSITION",
        "from_state": "CLOSED",
        "to_state": "MIGRATING",
        "expected_epoch": intent.from_epoch,
        "actual_epoch": expected.epoch,
        "operation_key": intent.operation_id,
        "release_hash": intent.to_release_hash,
        "authorization_id": intent.approval.approval_id,
        "evidence_sha256": intent.evidence_sha256(),
    }
    monkeypatch.setattr(stage, "_read_history", Mock(return_value=(expected, [event])))

    stage._verify_registered_intent(Mock(), expected, intent)
    event["evidence_sha256"] = "f" * 64
    with pytest.raises(ValueError, match="durable registration"):
        stage._verify_registered_intent(Mock(), expected, intent)


def test_schema_snapshot_rejects_a_pool_that_can_leave_sessions_alive() -> None:
    engine = Mock()
    with pytest.raises(ValueError, match="non-pooled"):
        with stage._schema_snapshot(engine, gate()):
            pytest.fail("Pooled connection passed schema measurement preflight")
    engine.connect.assert_not_called()


def test_stage_writers_are_not_exposed_as_bare_engine_product_paths() -> None:
    assert not hasattr(stage, "record_closed_to_migrating")
    assert not hasattr(stage, "record_migrating_to_verifying")


@pytest.mark.parametrize("core", ["closed", "verifying"])
def test_locked_stage_cores_require_the_in_lock_recheck(core: str) -> None:
    release = _release()
    closed = _closed(release)
    intent = _intent(release, closed)
    expected = closed if core == "closed" else _migrating(closed, intent)
    target = getattr(
        stage,
        "_record_closed_to_migrating_locked"
        if core == "closed"
        else "_record_migrating_to_verifying_locked",
    )

    with pytest.raises(TypeError, match="before_write"):
        target(
            Mock(),
            expected,
            intent,
            schema_engine=Mock(),
            approved_digest=intent.approval.sha256,
        )


def test_observer_checks_original_inventory_for_an_applied_stage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = _release()
    closed = _closed(release)
    intent = _intent(release, closed)
    expected = _migrating(closed, intent)
    outcome = _outcome(release, intent)
    digest = outcome.evidence_sha256()
    inventory_digest = outcome.schema_inventory_sha256
    cas = Mock()
    cas.read.side_effect = [
        canonical_bytes(outcome.model_dump(mode="json")),
        FileNotFoundError("missing inventory"),
    ]
    monkeypatch.setattr(stage, "verify_maintenance_cas", Mock(return_value=cas))

    with pytest.raises(FileNotFoundError, match="missing inventory"):
        stage._verify_observed_original(expected, intent, digest)
    assert cas.read.call_args_list[-1].args == (
        f"sha256/{inventory_digest[:2]}/{inventory_digest}",
    )


def test_approval_requires_pinned_original_for_the_exact_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = _release()
    expected = _closed(release)
    intent = _intent(release, expected)
    original = stage.MigrationApprovalOriginal(
        contract="t18.personal-migration-approval@2",
        approval_id=intent.approval.approval_id,
        scope_sha256=canonical_digest(intent.model_dump(mode="json", exclude={"approval"})),
    )
    record = original.model_dump(mode="json")
    approved_digest = canonical_digest(record)
    intent = intent.model_copy(
        update={"approval": intent.approval.model_copy(update={"sha256": approved_digest})}
    )
    cas = Mock()
    cas.read.return_value = canonical_bytes(record)
    monkeypatch.setattr(stage, "verify_maintenance_cas", Mock(return_value=cas))

    with pytest.raises(ValueError, match="pinned approval"):
        stage._verify_approval_original(expected, intent, "d" * 64)
    cas.read.assert_not_called()
    stage._verify_approval_original(expected, intent, approved_digest)
    substituted = intent.model_copy(update={"approved_by": "other"})
    with pytest.raises(ValueError, match="exact migration intent"):
        stage._verify_approval_original(expected, substituted, approved_digest)


def test_verify_commit_can_be_read_after_restart_without_an_attempt_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = _release()
    closed = _closed(release)
    intent = _intent(release, closed)
    expected = _migrating(closed, intent)
    verifying = expected.model_copy(update={"state": "VERIFYING", "epoch": expected.epoch + 1})
    digest = _outcome(release, intent).evidence_sha256()
    event = _history_event(expected, "VERIFYING", digest)
    predecessor = _history_event(
        closed, "MIGRATING", intent.evidence_sha256(), intent.approval.approval_id
    )
    predecessor["operation_key"] = intent.operation_id
    predecessor["release_hash"] = intent.to_release_hash
    connection = Mock()
    check_original = Mock()
    monkeypatch.setattr(stage, "_observer_snapshot", lambda *_: nullcontext())
    monkeypatch.setattr(stage, "verify_maintenance_cluster", Mock())
    monkeypatch.setattr(
        stage, "_read_history", Mock(return_value=(verifying, [predecessor, event]))
    )
    monkeypatch.setattr(stage, "_verify_observed_original", check_original)

    receipt = stage.observe_migration_stage(
        connection, expected, intent=intent, to_state="VERIFYING"
    )
    assert receipt is not None
    assert receipt.evidence_sha256 == digest
    check_original.assert_called_once_with(expected, intent, digest)

    check_original.side_effect = FileNotFoundError("original not retained")
    with pytest.raises(FileNotFoundError, match="original not retained"):
        stage.observe_migration_stage(connection, expected, intent=intent, to_state="VERIFYING")

    check_original.reset_mock(side_effect=True)
    predecessor["evidence_sha256"] = "c" * 64
    with pytest.raises(ValueError, match="durable registration"):
        stage.observe_migration_stage(connection, expected, intent=intent, to_state="VERIFYING")
    check_original.assert_not_called()
