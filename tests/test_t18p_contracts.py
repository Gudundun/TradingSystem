"""Pure shapes and matching prerequisites; no locks, files or backend evidence."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import SecretStr, ValidationError

from trading_system.platform.maintenance_contracts import (
    BackendIdentity,
    ClosingRef,
    GateSnapshot,
    ResourceIdentity,
    RootIdentity,
    RuntimeSession,
    session_end_matches,
)

NOW = datetime(2026, 11, 25, 8, tzinfo=UTC)
NONCE = "00000000-0000-0000-0000-000000000001"
OTHER = "00000000-0000-0000-0000-000000000002"
HASH = "a" * 64


def resource() -> ResourceIdentity:
    return ResourceIdentity.model_validate(
        {
            "environment": "TEST",
            "incarnation": NONCE,
            "database": {"name": "synthetic_test", "oid": 16384, "app_role": "ts_test"},
            "cluster": {
                "system_identifier": "7000000001",
                "data_directory": "C:/unqualified/source/cluster",
                "host": "127.0.0.1",
                "port": 63001,
            },
            "cas": {
                "root": "C:/unqualified/source/cas",
                "file_identity": "synthetic-volume:file",
                "nonce": NONCE,
            },
        }
    )


def root() -> RootIdentity:
    return RootIdentity(
        pid=100, started_at=NOW, principal="SYNTHETIC", code_sha="b" * 40, workers=()
    )


def backend() -> BackendIdentity:
    return BackendIdentity(
        pid=200,
        started_at=NOW,
        session_user="t18p_session",
        database_oid=16384,
        cluster_system_identifier="7000000001",
    )


def active() -> RuntimeSession:
    return RuntimeSession(
        nonce=NONCE,
        root_process_identity=root(),
        backend_identity=backend(),
        start_epoch=5,
        state="ACTIVE",
        outcome=None,
        verification_hash=None,
    )


def gate() -> GateSnapshot:
    return GateSnapshot(
        gate_contract="t18.personal-maintenance@2",
        state="OPEN",
        epoch=5,
        resource=resource(),
        operation_id=NONCE,
        from_release_hash=None,
        to_release_hash=HASH,
        last_verified_hash=HASH,
        runtime_session=active(),
    )


@pytest.mark.parametrize(
    "change",
    [
        {"environment": "PROD"},
        {"incarnation": "unknown"},
        {"unregistered_member": True},
        {"database": {"name": "synthetic_test", "oid": True, "app_role": "ts_test"}},
        {"database": {"name": "synthetic_test", "oid": "16384", "app_role": "ts_test"}},
    ],
)
def test_resource_is_closed_and_does_not_coerce(change: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ResourceIdentity.model_validate({**resource().model_dump(), **change})


@pytest.mark.parametrize("missing", ["database", "cluster", "cas", "incarnation"])
def test_resource_requires_every_identity(missing: str) -> None:
    data = resource().model_dump()
    del data[missing]
    with pytest.raises(ValidationError):
        ResourceIdentity.model_validate(data)


@pytest.mark.parametrize("path", ["relative/cas", "C:/x/../cas", "//server/share/cas"])
def test_paths_are_syntax_only_but_local_and_absolute(path: str) -> None:
    data = resource().model_dump()
    data["cas"]["root"] = path
    with pytest.raises(ValidationError):
        ResourceIdentity.model_validate(data)


@pytest.mark.parametrize(
    "secret",
    ["password=synthetic-private", "Bearer synthetic-private", "postgresql://u:p@localhost/db"],
)
def test_secret_values_rejected_without_echo(secret: str) -> None:
    data = resource().model_dump()
    data["cas"]["file_identity"] = secret
    with pytest.raises(ValidationError) as caught:
        ResourceIdentity.model_validate(data)
    assert secret not in str(caught.value)


def test_secret_object_and_unknown_credential_fields_rejected() -> None:
    for value in (SecretStr("synthetic-private"), {"api_key": "synthetic-private"}):
        with pytest.raises(ValueError):
            ResourceIdentity.model_validate(value)


@pytest.mark.parametrize(
    "change",
    [
        {"state": "NONE"},
        {"state": "CLEAN", "outcome": None},
        {"state": "CLEAN", "outcome": "RECONCILED", "verification_hash": None},
        {"state": "CLEAN", "outcome": "COMPLETED", "verification_hash": HASH},
        {"outcome": "COMPLETED"},
        {"nonce": None},
        {"start_epoch": -1},
        {"state": "UNKNOWN"},
    ],
)
def test_session_lifecycle_shapes_refuse_unknown_or_false_completion(
    change: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        RuntimeSession.model_validate({**active().model_dump(), **change})


def test_none_completed_and_reconciled_are_distinct() -> None:
    empty = RuntimeSession(
        nonce=None,
        root_process_identity=None,
        backend_identity=None,
        start_epoch=None,
        state="NONE",
        outcome=None,
        verification_hash=None,
    )
    assert empty.state == "NONE"
    completed = RuntimeSession.model_validate(
        {**active().model_dump(), "state": "CLEAN", "outcome": "COMPLETED"}
    )
    reconciled = RuntimeSession.model_validate(
        {
            **active().model_dump(),
            "state": "CLEAN",
            "outcome": "RECONCILED",
            "verification_hash": HASH,
        }
    )
    assert completed != reconciled


def test_gate_rejects_foreign_backend_and_future_epoch() -> None:
    data = gate().model_dump()
    data["runtime_session"]["backend_identity"]["database_oid"] = 99
    with pytest.raises(ValidationError):
        GateSnapshot.model_validate(data)
    with pytest.raises(ValidationError):
        GateSnapshot.model_validate({**gate().model_dump(), "epoch": 4})


def test_timestamp_requires_zone_and_normalizes_offset() -> None:
    offset = NOW.astimezone(datetime.fromisoformat("2026-01-01T00:00:00+08:00").tzinfo)
    assert root().model_dump()["started_at"] == offset
    assert RootIdentity.model_validate({**root().model_dump(), "started_at": offset}) == root()
    with pytest.raises(ValidationError):
        RootIdentity.model_validate({**root().model_dump(), "started_at": NOW.replace(tzinfo=None)})


def test_matching_only_allows_original_open_or_exact_closing() -> None:
    args: dict[str, Any] = {
        "resource": resource(),
        "nonce": NONCE,
        "root": root(),
        "backend": backend(),
    }
    assert session_end_matches(gate(), **args, closing=None)
    closing = ClosingRef(resource=resource(), from_epoch=5, to_epoch=6, release_hash=HASH)
    closing_gate = GateSnapshot.model_validate(
        {**gate().model_dump(), "state": "CLOSING", "epoch": 6}
    )
    assert session_end_matches(closing_gate, **args, closing=closing)
    assert not session_end_matches(closing_gate, **args, closing=None)
    assert not session_end_matches(gate(), **{**args, "nonce": OTHER}, closing=None)
    for changed_resource in (
        resource().model_copy(update={"incarnation": OTHER}),
        ResourceIdentity.model_validate(
            {
                **resource().model_dump(),
                "database": {"name": "other", "oid": 99, "app_role": "ts_test"},
            }
        ),
    ):
        assert not session_end_matches(
            gate(), **{**args, "resource": changed_resource}, closing=None
        )
    changed_backend = backend().model_copy(update={"started_at": NOW + timedelta(seconds=1)})
    assert not session_end_matches(gate(), **{**args, "backend": changed_backend}, closing=None)


def test_finished_session_cannot_be_ended_twice_and_model_copy_is_revalidated() -> None:
    clean = active().model_copy(update={"state": "CLEAN", "outcome": "COMPLETED"})
    finished = gate().model_copy(update={"runtime_session": clean})
    assert not session_end_matches(
        finished, resource=resource(), nonce=NONCE, root=root(), backend=backend(), closing=None
    )
    invalid = gate().model_copy(update={"epoch": -1})
    with pytest.raises(ValidationError):
        session_end_matches(
            invalid, resource=resource(), nonce=NONCE, root=root(), backend=backend(), closing=None
        )


def test_closing_requires_direct_epoch_relation() -> None:
    with pytest.raises(ValidationError):
        ClosingRef(resource=resource(), from_epoch=5, to_epoch=7, release_hash=HASH)
