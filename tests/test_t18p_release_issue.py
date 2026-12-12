from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from tests.test_t18p_contracts import HASH, NONCE, gate, resource, root
from tests.test_t18p_manifest import contents, refresh_synthetic_evidence
from trading_system.platform import maintenance_observer, maintenance_release_issue
from trading_system.platform.maintenance_contracts import GateSnapshot, RuntimeSession
from trading_system.platform.maintenance_release import (
    IndependentReleaseOriginal,
    ReconciledSessionOriginal,
    VerifiedRecoveryOriginal,
    verify_release_original,
    verify_verifying_original,
)
from trading_system.platform.release_manifest import (
    ReleaseContents,
    ReleaseManifest,
    canonical_bytes,
    seal_release,
)

SID = "S-1-5-21-123-456-789-1001"


def _manifests() -> tuple[ReleaseManifest, ReleaseManifest]:
    data = contents().model_dump()
    data["observed_schema_revision"] = data["target_revision"]
    declared = seal_release(ReleaseContents.model_validate(data))
    data["created_at"] = declared.created_at + timedelta(minutes=1)
    actual = seal_release(ReleaseContents.model_validate(data))
    return declared, actual


def _evidence(actual: ReleaseManifest, declared: ReleaseManifest) -> IndependentReleaseOriginal:
    return IndependentReleaseOriginal(
        contract="t18.personal-independent-release-verification@2",
        gate_contract="t18.personal-maintenance@2",
        resource=actual.config_profile.resource,
        operation_id=actual.operation_id,
        release_hash=declared.manifest_hash,
        measured_release_hash=actual.manifest_hash,
        verified_at=actual.created_at + timedelta(minutes=1),
        recovery_originals=(),
    )


def _ready(declared: ReleaseManifest, original: bytes) -> GateSnapshot:
    session = RuntimeSession(
        nonce=None,
        root_process_identity=None,
        backend_identity=None,
        start_epoch=None,
        state="NONE",
        outcome=None,
        verification_hash=None,
    )
    return GateSnapshot.model_validate(
        {
            **gate().model_dump(),
            "state": "READY_TO_RELEASE",
            "operation_id": declared.operation_id,
            "to_release_hash": declared.manifest_hash,
            "last_verified_hash": sha256(original).hexdigest(),
            "resource": declared.config_profile.resource.model_dump(),
            "runtime_session": session.model_dump(),
        }
    )


def _verifying(declared: ReleaseManifest, **updates: Any) -> GateSnapshot:
    session = RuntimeSession(
        nonce=None,
        root_process_identity=None,
        backend_identity=None,
        start_epoch=None,
        state="NONE",
        outcome=None,
        verification_hash=None,
    )
    data: dict[str, Any] = {
        **gate().model_dump(),
        "state": "VERIFYING",
        "operation_id": declared.operation_id,
        "to_release_hash": declared.manifest_hash,
        "last_verified_hash": None,
        "resource": declared.config_profile.resource.model_dump(),
        "runtime_session": session.model_dump(),
    }
    data.update(updates)
    return GateSnapshot.model_validate(data)


def test_exact_durable_ready_verification_is_rechecked() -> None:
    declared, actual = _manifests()
    evidence = _evidence(actual, declared)
    original = evidence.original_bytes()
    ready = _ready(declared, original)
    assert declared.manifest_hash != actual.manifest_hash
    assert verify_release_original(ready, declared, actual, original) == evidence
    with pytest.raises(ValueError, match="recorded READY"):
        verify_release_original(ready, declared, actual, original + b" ")
    with pytest.raises(ValueError, match="exact measured release"):
        verify_release_original(ready, declared, declared, original)


def test_verifying_gate_verifies_exact_original_without_ready_pin() -> None:
    declared, actual = _manifests()
    evidence = _evidence(actual, declared)
    original = evidence.original_bytes()
    verifying = _verifying(declared)
    assert verifying.last_verified_hash is None
    assert verify_verifying_original(verifying, declared, actual, original) == evidence


def test_verifying_gate_accepts_clean_completed_session() -> None:
    declared, actual = _manifests()
    evidence = _evidence(actual, declared)
    original = evidence.original_bytes()
    completed = gate().runtime_session.model_copy(update={"state": "CLEAN", "outcome": "COMPLETED"})
    verifying = _verifying(declared, runtime_session=completed.model_dump())
    assert verify_verifying_original(verifying, declared, actual, original) == evidence


def test_verifying_gate_rejects_other_states_and_active_sessions() -> None:
    declared, actual = _manifests()
    original = _evidence(actual, declared).original_bytes()
    with pytest.raises(ValueError, match="recorded VERIFYING gate"):
        verify_verifying_original(_ready(declared, original), declared, actual, original)
    with pytest.raises(ValueError, match="recorded VERIFYING gate"):
        verify_verifying_original(_verifying(declared, state="CLOSED"), declared, actual, original)
    with pytest.raises(ValueError, match="recorded VERIFYING gate"):
        verify_verifying_original(
            _verifying(declared, runtime_session=gate().runtime_session.model_dump()),
            declared,
            actual,
            original,
        )


def test_verifying_gate_rejects_unbound_reconciled_summary() -> None:
    declared, actual = _manifests()
    original = _evidence(actual, declared).original_bytes()
    reconciled = gate().runtime_session.model_copy(
        update={
            "state": "CLEAN",
            "outcome": "RECONCILED",
            "verification_hash": HASH,
        }
    )
    verifying = _verifying(declared, runtime_session=reconciled.model_dump())
    with pytest.raises(ValueError, match="RECONCILED"):
        verify_verifying_original(verifying, declared, actual, original)


def test_reconciled_original_pins_prior_verification_separately_from_release() -> None:
    declared, actual = _manifests()
    session = gate().runtime_session.model_copy(
        update={"state": "CLEAN", "outcome": "RECONCILED", "verification_hash": HASH}
    )
    assert session.nonce is not None
    verifying = _verifying(declared, runtime_session=session.model_dump())
    reference = ReconciledSessionOriginal(
        session_nonce=session.nonce, verification_hash=HASH, event_hash="6" * 64
    )
    evidence = _evidence(actual, declared).model_copy(update={"reconciled_session": reference})
    original = evidence.original_bytes()
    assert verify_verifying_original(verifying, declared, actual, original) == evidence
    ready = _ready(declared, original).model_copy(update={"runtime_session": session})
    assert verify_release_original(ready, declared, actual, original) == evidence

    wrong_session = reference.model_copy(update={"verification_hash": "7" * 64})
    wrong_original = evidence.model_copy(update={"reconciled_session": wrong_session})
    with pytest.raises(ValueError, match="prior RECONCILED"):
        verify_verifying_original(verifying, declared, actual, wrong_original.original_bytes())
    with pytest.raises(ValueError, match="Unexpected RECONCILED"):
        verify_verifying_original(_verifying(declared), declared, actual, original)


def test_reconciled_history_uses_utc_before_hash_readback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    declared, actual = _manifests()
    verify = _verifying(declared)
    session_nonce = gate().runtime_session.nonce
    assert session_nonce is not None
    evidence = _evidence(actual, declared).model_copy(
        update={
            "reconciled_session": ReconciledSessionOriginal(
                session_nonce=session_nonce, verification_hash=HASH, event_hash="6" * 64
            )
        }
    )
    connection = Mock()

    def read_history(conn: object, _: object) -> tuple[object, list[object]]:
        assert conn is connection
        assert str(connection.execute.call_args.args[0]) == "SET LOCAL TIME ZONE 'UTC'"
        return verify, []

    monkeypatch.setattr(maintenance_observer, "_read_history", read_history)
    terminal = {
        "event_hash": "6" * 64,
        "actual_epoch": verify.epoch - 1,
        "recorded_at": evidence.verified_at,
    }
    monkeypatch.setattr(maintenance_observer, "_session_events", lambda *_: ({}, terminal))
    maintenance_observer.verify_reconciled_release_history(connection, verify, evidence)
    terminal["actual_epoch"] = verify.epoch
    with pytest.raises(ValueError, match="prior durable RECONCILED"):
        maintenance_observer.verify_reconciled_release_history(connection, verify, evidence)


@pytest.mark.parametrize("field", ["to_release_hash", "operation_id", "from_release_hash"])
def test_verifying_gate_requires_exact_target_and_source_binding(field: str) -> None:
    declared, actual = _manifests()
    original = _evidence(actual, declared).original_bytes()
    values: dict[str, object] = {
        "to_release_hash": "f" * 64,
        "operation_id": "00000000-0000-0000-0000-000000000009",
        "from_release_hash": "b" * 64,
    }
    with pytest.raises(ValueError, match="recorded VERIFYING gate"):
        verify_verifying_original(
            _verifying(declared, **{field: values[field]}), declared, actual, original
        )


def test_verifying_gate_keeps_shared_measurement_and_date_checks() -> None:
    declared, actual = _manifests()
    original = _evidence(actual, declared).original_bytes()
    with pytest.raises(ValueError, match="exact measured release"):
        verify_verifying_original(_verifying(declared), declared, declared, original)
    early = _evidence(actual, declared).model_copy(
        update={"verified_at": actual.created_at - timedelta(seconds=1)}
    )
    with pytest.raises(ValueError, match="exact measured release"):
        verify_verifying_original(_verifying(declared), declared, actual, early.original_bytes())


def test_noncanonical_original_cannot_be_verified_even_if_digest_is_pinned() -> None:
    declared, actual = _manifests()
    original = _evidence(actual, declared).original_bytes() + b"\n"
    with pytest.raises(ValueError, match="exact measured release"):
        verify_release_original(_ready(declared, original), declared, actual, original)


def test_pin_never_turns_changed_runtime_inventory_into_evidence() -> None:
    declared, actual = _manifests()
    data = actual.model_dump(exclude={"manifest_hash", "combination_hash"})
    data["toolchain"]["lock_sha256"] = "f" * 64
    refresh_synthetic_evidence(data)
    drifted = seal_release(ReleaseContents.model_validate(data))
    original = _evidence(drifted, declared).original_bytes()
    with pytest.raises(ValueError, match="exact measured release"):
        verify_release_original(_ready(declared, original), declared, drifted, original)


@pytest.mark.parametrize("stale", ["state", "session", "operation", "original"])
def test_ready_evidence_fails_closed_for_stale_references(stale: str) -> None:
    declared, actual = _manifests()
    original = _evidence(actual, declared).original_bytes()
    ready = _ready(declared, original)
    updates: dict[str, dict[str, Any]] = {
        "state": {"state": "VERIFYING"},
        "session": {"runtime_session": gate().runtime_session},
        "operation": {"operation_id": gate().operation_id},
        "original": {"last_verified_hash": HASH},
    }
    with pytest.raises(ValueError, match="recorded READY"):
        verify_release_original(ready.model_copy(update=updates[stale]), declared, actual, original)


def test_original_recovery_set_and_verification_receipt_cannot_be_omitted() -> None:
    data = contents().model_dump()
    data["observed_schema_revision"] = data["target_revision"]
    data.update(
        backup_required=True,
        backup_reason="AUTHORITY_PRESENT",
        recovery_refs=(
            {
                "set_id": NONCE,
                "original_manifest_hash": HASH,
                "original_code_sha": "a" * 40,
                "source": resource().model_dump(),
                "bound_resource": resource().model_dump(),
                "schema_revision": "base",
                "verification": {"kind": "RECOVERY_VERIFY", "sha256": "c" * 64},
            },
        ),
    )
    measured = seal_release(ReleaseContents.model_validate(data))
    evidence = _evidence(measured, measured)
    without = evidence.original_bytes()
    with pytest.raises(ValueError, match="exact recovery originals"):
        verify_release_original(_ready(measured, without), measured, measured, without)
    with_recovery = evidence.model_copy(
        update={
            "recovery_originals": (
                VerifiedRecoveryOriginal(
                    set_id=NONCE, original_manifest_hash=HASH, verification_hash="c" * 64
                ),
            ),
        }
    ).original_bytes()
    assert verify_release_original(
        _ready(measured, with_recovery), measured, measured, with_recovery
    )
    with pytest.raises(ValueError, match="exact recovery originals"):
        verify_verifying_original(_verifying(measured), measured, measured, without)
    assert verify_verifying_original(_verifying(measured), measured, measured, with_recovery)


def test_prepared_authorization_derives_sid_from_observed_checkout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    declared, actual = _manifests()
    evidence = _evidence(actual, declared)
    original = evidence.original_bytes()
    ready = _ready(declared, original)
    checkout = Mock(return_value=(declared.code_commit, declared.code_tree))
    identity = root().model_copy(update={"principal": SID})
    observe = Mock(return_value=identity)
    recheck = Mock()
    monkeypatch.setattr(maintenance_release_issue, "maintenance_checkout_identity", checkout)
    monkeypatch.setattr(maintenance_release_issue, "observe_windows_root", observe)
    monkeypatch.setattr(maintenance_release_issue, "verify_windows_root", recheck)
    auth = maintenance_release_issue.prepare_release_authorization(
        ready,
        declared,
        actual,
        original,
        observed_at=evidence.verified_at,
        expires_at=evidence.verified_at + timedelta(minutes=1),
    )
    observe.assert_called_once_with(declared.code_commit)
    recheck.assert_called_once_with(identity)
    assert (auth.principal, auth.release_hash, auth.verification_hash) == (
        SID,
        ready.to_release_hash,
        ready.last_verified_hash,
    )
    assert auth.ready_epoch == ready.epoch
    checkout.return_value = ("f" * 40, declared.code_tree)
    with pytest.raises(ValueError, match="Actual maintenance checkout"):
        maintenance_release_issue.prepare_release_authorization(
            ready,
            declared,
            actual,
            original,
            observed_at=evidence.verified_at,
            expires_at=evidence.verified_at + timedelta(minutes=1),
        )
    observe.assert_called_once()


@pytest.mark.parametrize("wrong_contract", [None, "t18.personal-maintenance@1"])
def test_original_requires_explicit_current_gate_contract(wrong_contract: str | None) -> None:
    declared, measured = _manifests()
    raw = _evidence(measured, declared).model_dump(mode="json")
    if wrong_contract is None:
        del raw["gate_contract"]
    else:
        raw["gate_contract"] = wrong_contract
    original = canonical_bytes(raw)
    with pytest.raises(ValueError, match="gate_contract"):
        verify_release_original(_ready(declared, original), declared, measured, original)


def test_release_preflight_pins_database_clock_and_releases_barriers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    declared, measured = _manifests()
    evidence = _evidence(measured, declared)
    original = evidence.original_bytes()
    ready = _ready(declared, original)
    engine, files, conn = Mock(), Mock(), Mock()
    files.root = Path(ready.resource.cluster.data_directory).parent / "maintenance-control"
    conn.execute.return_value.scalar_one.return_value = evidence.verified_at
    steps: list[str] = []

    @contextmanager
    def drained(
        actual_engine: object, actual_files: object, digest: str, expected: GateSnapshot
    ) -> Iterator[Mock]:
        assert (actual_engine, actual_files, digest, expected) == (engine, files, HASH, ready)
        steps.append("locked")
        try:
            yield conn
        finally:
            steps.append("unlocked")

    expected_auth = Mock()

    def prepare(*args: object, observed_at: datetime, expires_at: datetime) -> Mock:
        assert steps == ["locked"]
        assert args == (ready, declared, measured, original)
        assert observed_at == evidence.verified_at
        assert expires_at == evidence.verified_at + timedelta(minutes=1)
        return expected_auth

    monkeypatch.setattr(maintenance_release_issue, "hold_drained_maintenance_snapshot", drained)
    monkeypatch.setattr(maintenance_release_issue, "prepare_release_authorization", prepare)
    actual = maintenance_release_issue.preflight_release_authorization(
        engine,
        files,
        HASH,
        ready,
        declared,
        measured,
        original,
        expires_at=evidence.verified_at + timedelta(minutes=1),
    )
    assert actual is expected_auth
    assert steps == ["locked", "unlocked"]
    assert str(conn.execute.call_args.args[0]) == "SELECT clock_timestamp()"


def test_release_preflight_rejects_unrelated_control_root_before_locking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    declared, measured = _manifests()
    evidence = _evidence(measured, declared)
    original = evidence.original_bytes()
    ready = _ready(declared, original)
    engine, files = Mock(), Mock()
    files.expected.incarnation = ready.resource.incarnation
    files.root = Path(ready.resource.cluster.data_directory).parent / "unrelated-control"
    drained = Mock()
    monkeypatch.setattr(maintenance_release_issue, "hold_drained_maintenance_snapshot", drained)
    with pytest.raises(ValueError, match="admitted maintenance control root"):
        maintenance_release_issue.preflight_release_authorization(
            engine,
            files,
            HASH,
            ready,
            declared,
            measured,
            original,
            expires_at=evidence.verified_at + timedelta(minutes=1),
        )
    drained.assert_not_called()


def test_verifying_preflight_reads_one_snapshot_connection_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    declared, measured = _manifests()
    evidence = _evidence(measured, declared)
    original = evidence.original_bytes()
    verifying = _verifying(declared)
    engine, files, conn = Mock(), Mock(), Mock()
    files.root = Path(verifying.resource.cluster.data_directory).parent / "maintenance-control"
    conn.execute.return_value.scalar_one.return_value = evidence.verified_at
    steps: list[str] = []

    @contextmanager
    def snapshot(
        actual_engine: object, actual_files: object, digest: str, expected: GateSnapshot
    ) -> Iterator[Mock]:
        assert (actual_engine, actual_files, digest, expected) == (
            engine,
            files,
            HASH,
            verifying,
        )
        steps.append("locked")
        try:
            yield conn
        finally:
            steps.append("unlocked")

    monkeypatch.setattr(maintenance_release_issue, "hold_verifying_snapshot", snapshot)
    actual = maintenance_release_issue.preflight_verifying_original(
        engine, files, HASH, verifying, declared, measured, original
    )
    assert actual == evidence
    assert steps == ["locked", "unlocked"]
    assert conn.execute.call_count == 1
    assert str(conn.execute.call_args.args[0]) == "SELECT clock_timestamp()"


def test_verifying_preflight_rejects_original_after_database_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    declared, measured = _manifests()
    evidence = _evidence(measured, declared)
    original = evidence.original_bytes()
    verifying = _verifying(declared)
    engine, files, conn = Mock(), Mock(), Mock()
    files.root = Path(verifying.resource.cluster.data_directory).parent / "maintenance-control"
    conn.execute.return_value.scalar_one.return_value = evidence.verified_at - timedelta(seconds=1)

    @contextmanager
    def snapshot(*_: object) -> Iterator[Mock]:
        yield conn

    monkeypatch.setattr(maintenance_release_issue, "hold_verifying_snapshot", snapshot)
    with pytest.raises(ValueError, match="database clock"):
        maintenance_release_issue.preflight_verifying_original(
            engine, files, HASH, verifying, declared, measured, original
        )


def test_verifying_preflight_requires_exact_state_before_locking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    declared, measured = _manifests()
    original = _evidence(measured, declared).original_bytes()
    files = Mock()
    snapshot = Mock()
    monkeypatch.setattr(maintenance_release_issue, "hold_verifying_snapshot", snapshot)
    with pytest.raises(ValueError, match="requires VERIFYING"):
        maintenance_release_issue.preflight_verifying_original(
            Mock(),
            files,
            HASH,
            _verifying(declared, state="CLOSED"),
            declared,
            measured,
            original,
        )
    snapshot.assert_not_called()


def test_verifying_preflight_rejects_unrelated_control_root_before_locking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    declared, measured = _manifests()
    original = _evidence(measured, declared).original_bytes()
    verifying = _verifying(declared)
    files = Mock()
    files.root = Path(verifying.resource.cluster.data_directory).parent / "unrelated-control"
    snapshot = Mock()
    monkeypatch.setattr(maintenance_release_issue, "hold_verifying_snapshot", snapshot)
    with pytest.raises(ValueError, match="admitted maintenance control root"):
        maintenance_release_issue.preflight_verifying_original(
            Mock(), files, HASH, verifying, declared, measured, original
        )
    snapshot.assert_not_called()


def test_release_verification_accepts_schema_migrating_release_once_target_reached() -> None:
    declared_data = contents().model_dump()
    assert declared_data["observed_schema_revision"] == "base"
    assert declared_data["target_revision"] == "final"
    declared = seal_release(ReleaseContents.model_validate(declared_data))

    measured_data = {**declared_data, "observed_schema_revision": "final"}
    measured = seal_release(ReleaseContents.model_validate(measured_data))
    original = _evidence(measured, declared).original_bytes()

    assert verify_verifying_original(_verifying(declared), declared, measured, original)
    assert verify_release_original(_ready(declared, original), declared, measured, original)

    # Unmigrated measured observation still fails closed.
    unmigrated = seal_release(ReleaseContents.model_validate(declared_data))
    unmigrated_original = _evidence(unmigrated, declared).original_bytes()
    with pytest.raises(ValueError, match="exact measured release"):
        verify_verifying_original(_verifying(declared), declared, unmigrated, unmigrated_original)

    # Any additional drift alongside the expected schema transition still fails closed.
    drifted_data = {**measured_data, "code_commit": "e" * 40, "tested_sha": "e" * 40}
    drifted = seal_release(ReleaseContents.model_validate(drifted_data))
    drifted_original = _evidence(drifted, declared).original_bytes()
    with pytest.raises(ValueError, match="exact measured release"):
        verify_verifying_original(_verifying(declared), declared, drifted, drifted_original)
