"""Offline target-side Owner recomputation against a pinned source closure."""

from __future__ import annotations

import hashlib
import inspect
import shutil
import sys
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_t18p_owner_closure_readback as _readback  # type: ignore[import-not-found]

from trading_system.platform import recovery as recovery_module
from trading_system.platform import recovery_contracts as contracts_module
from trading_system.platform.maintenance_contracts import (
    CASIdentity,
    ClusterIdentity,
    DatabaseIdentity,
    ResourceIdentity,
)
from trading_system.platform.maintenance_recovery_checks import (
    LearningOwnerOriginIntegrity,
    LearningOwnerTransactionIdentity,
    LearningPublicationIntegrity,
    MonitoringHistoryIntegrity,
    MonitoringMainHistoryIntegrity,
    VerifiedLearningOrigin,
)
from trading_system.platform.recovery_contracts import (
    ContractError,
    IntegrityFailure,
    canonical_digest,
)

_REVISION_0025 = _readback._REVISION_0025
_REVISION_0026 = _readback._REVISION_0026
_build_set = _readback._build_set
_document = _readback._document
_scheduler_integrity = _readback._scheduler_integrity
_TARGET_OID = 7654321
_TARGET_SYSTEM_IDENTIFIER = "54321"
_TARGET_ROLE = "ts_target_read"


def _target_resource(cas_root: Path, pgdata: Path) -> ResourceIdentity:
    return ResourceIdentity(
        environment="TEST",
        incarnation=str(uuid.uuid4()),
        database=DatabaseIdentity(name="ai_investment_test", oid=_TARGET_OID, app_role="ts_test"),
        cluster=ClusterIdentity(
            system_identifier=_TARGET_SYSTEM_IDENTIFIER,
            data_directory=pgdata.as_posix(),
            host="127.0.0.1",
            port=63372,
        ),
        cas=CASIdentity(
            root=cas_root.as_posix(),
            file_identity=recovery_module._directory_file_identity(cas_root),
            nonce=str(uuid.uuid4()),
        ),
    )


def _prepare_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source_set: Path,
) -> ResourceIdentity:
    root = tmp_path / "target"
    pgdata = root / "cluster"
    cas_root = root / "storage" / "objects"
    pgdata.mkdir(parents=True)
    cas_root.mkdir(parents=True)
    monkeypatch.setattr(
        contracts_module,
        "PERSONAL_TARGET_ROOT",
        PureWindowsPath(root.as_posix()),
    )
    monkeypatch.setattr(
        contracts_module,
        "PERSONAL_TARGET_PGDATA",
        PureWindowsPath(pgdata.as_posix()),
    )
    monkeypatch.setattr(
        contracts_module,
        "PERSONAL_TARGET_CAS_ROOT",
        PureWindowsPath(cas_root.as_posix()),
    )
    manifest = contracts_module.load_personal_manifest(
        source_set / "manifest.json",
    )
    for item in manifest.cas.objects:
        source = source_set / "cas" / item.key
        destination = cas_root / item.key
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(source.read_bytes())
    return _target_resource(cas_root, pgdata)


def _source_sql_closure(document: dict[str, Any]) -> dict[str, Any]:
    closure = {
        key: value
        for key, value in document.items()
        if key
        not in {
            "sql_closure_sha256",
            "staged_cas_binding",
            "owner_evidence_segments",
            "learning_owner_origins",
            "closure_sha256",
        }
    }
    closure["closure_sha256"] = canonical_digest(closure)
    if closure["closure_sha256"] != document["sql_closure_sha256"]:
        raise AssertionError("source SQL closure is inconsistent")
    return closure


def _reseal_sql_closure(closure: dict[str, Any]) -> dict[str, Any]:
    resealed = {key: value for key, value in closure.items() if key != "closure_sha256"}
    resealed["closure_sha256"] = canonical_digest(resealed)
    return resealed


class _TargetFakes:
    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        revision: str,
        sql_closure: dict[str, Any],
        timezone: str = "Asia/Shanghai",
    ) -> None:
        self.connection: Any = object()
        self.driver: Any = SimpleNamespace(execute=self._execute)
        self.commands: list[str] = []
        self.row_security = "off"
        self.sql_closure = sql_closure
        self.owner_transaction = LearningOwnerTransactionIdentity(
            backend_pid=43,
            virtual_transaction="3/27",
            current_role=_TARGET_ROLE,
            session_role=_TARGET_ROLE,
        )
        self.identity = {
            "database": "ai_investment_test",
            "database_oid": _TARGET_OID,
            "role": _TARGET_ROLE,
            "system_identifier": _TARGET_SYSTEM_IDENTIFIER,
            "data_directory": "synthetic",
            "host": "127.0.0.1",
            "port": 63372,
            "server_version_num": 180000,
        }
        self.identity_calls = 0
        self.identity_drift_at: int | None = None
        self.reference_calls: list[dict[str, Any]] = []
        self.owner_identity_calls = 0
        self.owner_identity_drift_at: int | None = None
        self.transaction = ("on", "repeatable read")
        self.monitoring = MonitoringHistoryIntegrity(revision, (), (), ())
        self.origins = LearningOwnerOriginIntegrity(revision, ())
        self.main = MonitoringMainHistoryIntegrity(revision, ())
        self.publications = LearningPublicationIntegrity(revision, (), ())
        self.scheduler = _scheduler_integrity(revision, timezone)
        self.revision = revision
        self.timezone = timezone

        monkeypatch.setattr(recovery_module, "_owner_mode_driver", lambda connection: self.driver)
        monkeypatch.setattr(
            recovery_module,
            "_personal_target_transaction",
            lambda driver: self.transaction,
        )
        monkeypatch.setattr(
            recovery_module,
            "_owner_capture_transaction_identity",
            self._owner_transaction_identity,
        )
        monkeypatch.setattr(
            recovery_module,
            "_capture_transaction_identity",
            lambda driver: (
                self.owner_transaction.backend_pid,
                self.owner_transaction.virtual_transaction,
                self.owner_transaction.current_role,
                self.owner_transaction.session_role,
            ),
        )
        monkeypatch.setattr(
            recovery_module,
            "_personal_target_identity",
            self._target_identity,
        )
        monkeypatch.setattr(recovery_module, "reference_closure", self._reference_closure)
        monkeypatch.setattr(
            recovery_module,
            "verify_learning_owner_origins",
            lambda connection, cas, readers, *, expected_driver, expected_transaction: self.origins,
        )
        monkeypatch.setattr(recovery_module, "_learning_owner_readers", lambda cas: object())
        monkeypatch.setattr(
            recovery_module,
            "verify_monitoring_history",
            lambda connection, cas: self.monitoring,
        )
        monkeypatch.setattr(
            recovery_module,
            "verify_monitoring_main_history",
            lambda connection, cas: self.main,
        )
        monkeypatch.setattr(
            recovery_module,
            "verify_learning_publications",
            lambda connection, cas: self.publications,
        )
        monkeypatch.setattr(
            recovery_module,
            "verify_schedule_snapshot",
            lambda connection, cas, *, source_admission_timezone: self.scheduler,
        )

    def _execute(self, command: str) -> Any:
        self.commands.append(command)
        if command == "SET LOCAL row_security = off":
            return None
        assert command == "SELECT pg_catalog.current_setting('row_security')"
        return SimpleNamespace(fetchone=lambda: (self.row_security,))

    def _owner_transaction_identity(
        self, connection: Any, driver: Any
    ) -> LearningOwnerTransactionIdentity:
        self.owner_identity_calls += 1
        if (
            self.owner_identity_drift_at is not None
            and self.owner_identity_calls >= self.owner_identity_drift_at
        ):
            return LearningOwnerTransactionIdentity(
                backend_pid=44,
                virtual_transaction="4/28",
                current_role=_TARGET_ROLE,
                session_role=_TARGET_ROLE,
            )
        return self.owner_transaction

    def _target_identity(
        self,
        connection: Any,
        *,
        expected: ResourceIdentity,
        expected_role: str,
        expected_database_oid: int,
    ) -> dict[str, Any]:
        self.identity_calls += 1
        if self.identity_drift_at is not None and self.identity_calls >= self.identity_drift_at:
            return {**self.identity, "database_oid": _TARGET_OID + 1}
        return dict(self.identity)

    def _reference_closure(
        self,
        connection: Any,
        inventory: dict[str, Any],
        *,
        closure_mode: str,
    ) -> dict[str, Any]:
        self.reference_calls.append(
            {
                "connection": connection,
                "inventory": inventory,
                "closure_mode": closure_mode,
            }
        )
        return self.sql_closure

    @property
    def sql_closure(self) -> dict[str, Any]:
        return self._sql_closure

    @sql_closure.setter
    def sql_closure(self, value: dict[str, Any]) -> None:
        self._sql_closure = value


def _install_fakes(
    monkeypatch: pytest.MonkeyPatch,
    *,
    revision: str,
    sql_closure: dict[str, Any],
    timezone: str = "Asia/Shanghai",
) -> _TargetFakes:
    return _TargetFakes(
        monkeypatch,
        revision=revision,
        sql_closure=sql_closure,
        timezone=timezone,
    )


def _call_target(
    fakes: _TargetFakes,
    *,
    source_set: Path,
    manifest_sha256: str,
    source_resource: ResourceIdentity,
    target_resource: ResourceIdentity,
    expected_source_timezone: str | None = None,
) -> Any:
    return recovery_module._compare_personal_owner_closure_on_target(
        fakes.connection,
        set_path=source_set,
        expected_manifest_sha256=manifest_sha256,
        source_resource=source_resource,
        expected_revision=fakes.revision,
        target_resource=target_resource,
        expected_target_role=_TARGET_ROLE,
        expected_target_database_oid=_TARGET_OID,
        expected_source_timezone=expected_source_timezone,
    )


def test_target_entry_requires_internal_source_expectation(tmp_path: Path) -> None:
    signature = inspect.signature(recovery_module._compare_personal_owner_closure_on_target)

    assert "expectation" not in signature.parameters
    assert "expected_manifest_sha256" in signature.parameters
    assert "source_resource" in signature.parameters
    assert "expected_source_timezone" in signature.parameters


def test_target_recompute_matches_same_content_on_distinct_physical_cas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_set, manifest = _build_set(tmp_path / "source", _REVISION_0025)
    target = _prepare_target(tmp_path, monkeypatch, source_set)
    document = _document(source_set)
    fakes = _install_fakes(
        monkeypatch,
        revision=_REVISION_0025,
        sql_closure=_source_sql_closure(document),
    )
    recorded: dict[str, Any] = {}
    original = recovery_module.read_personal_owner_closure

    def wrapped(*args: Any, **kwargs: Any) -> Any:
        recorded["args"] = args
        recorded["kwargs"] = kwargs
        return original(*args, **kwargs)

    monkeypatch.setattr(recovery_module, "read_personal_owner_closure", wrapped)

    comparison = _call_target(
        fakes,
        source_set=source_set,
        manifest_sha256=manifest.manifest_sha256,
        source_resource=manifest.source.resource,
        target_resource=target,
    )

    assert recorded["kwargs"]["expected_manifest_sha256"] == manifest.manifest_sha256
    assert recorded["kwargs"]["expected_resource"] == manifest.source.resource
    assert recorded["kwargs"]["expected_revision"] == _REVISION_0025
    assert comparison.schema_revision == _REVISION_0025
    assert comparison.target_cas_file_identity != manifest.source.resource.cas.file_identity
    assert comparison.target_cas_inventory_sha256 == manifest.cas.inventory_sha256
    assert comparison.target_sql_closure_sha256 == document["sql_closure_sha256"]
    assert (
        comparison.learning_owner_origins_sha256
        == (document["learning_owner_origins"]["owner_segment_sha256"])
    )
    assert comparison.matched_segment_names == (
        "monitoring_history",
        "monitoring_main_history",
        "learning_publications",
    )
    assert fakes.reference_calls[0]["connection"] is fakes.driver
    assert fakes.reference_calls[0]["closure_mode"] == "0025_0026_learning_v2"
    assert set(fakes.reference_calls[0]["inventory"]) == {item.key for item in manifest.cas.objects}
    assert fakes.owner_identity_calls >= 2
    assert comparison.comparison_sha256 == contracts_module.document_digest(
        comparison, exclude="comparison_sha256"
    )


def test_target_recompute_0026_uses_explicit_source_timezone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_set, manifest = _build_set(tmp_path / "source", _REVISION_0026, timezone="Asia/Shanghai")
    target = _prepare_target(tmp_path, monkeypatch, source_set)
    document = _document(source_set)
    fakes = _install_fakes(
        monkeypatch,
        revision=_REVISION_0026,
        sql_closure=_source_sql_closure(document),
        timezone="Asia/Shanghai",
    )

    comparison = _call_target(
        fakes,
        source_set=source_set,
        manifest_sha256=manifest.manifest_sha256,
        source_resource=manifest.source.resource,
        target_resource=target,
        expected_source_timezone="Asia/Shanghai",
    )

    scheduler = comparison.owner_evidence_segments["scheduler_snapshot"]
    assert scheduler.source_admission_timezone == "Asia/Shanghai"
    assert comparison.matched_segment_names[-1] == "scheduler_snapshot"


def test_target_recompute_0026_rejects_missing_or_wrong_source_timezone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_set, manifest = _build_set(tmp_path / "source", _REVISION_0026, timezone="Asia/Shanghai")
    target = _prepare_target(tmp_path, monkeypatch, source_set)
    document = _document(source_set)
    fakes = _install_fakes(
        monkeypatch,
        revision=_REVISION_0026,
        sql_closure=_source_sql_closure(document),
        timezone="Asia/Shanghai",
    )

    with pytest.raises(ContractError, match="requires the expected source admission timezone"):
        _call_target(
            fakes,
            source_set=source_set,
            manifest_sha256=manifest.manifest_sha256,
            source_resource=manifest.source.resource,
            target_resource=target,
        )
    with pytest.raises(IntegrityFailure, match="differs from the independent expectation"):
        _call_target(
            fakes,
            source_set=source_set,
            manifest_sha256=manifest.manifest_sha256,
            source_resource=manifest.source.resource,
            target_resource=target,
            expected_source_timezone="UTC",
        )


@pytest.mark.parametrize("mutation", ["missing", "extra"])
def test_target_recompute_rejects_missing_or_extra_cas_objects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mutation: str
) -> None:
    source_set, manifest = _build_set(tmp_path / "source", _REVISION_0025)
    target = _prepare_target(tmp_path, monkeypatch, source_set)
    cas_root = Path(target.cas.root)
    if mutation == "missing":
        for item in manifest.cas.objects:
            (cas_root / item.key).unlink()
    else:
        extra_bytes = b"synthetic extra CAS member"
        digest = hashlib.sha256(extra_bytes).hexdigest()
        extra = cas_root / "sha256" / digest[:2] / digest
        extra.parent.mkdir(parents=True)
        extra.write_bytes(extra_bytes)
    document = _document(source_set)
    fakes = _install_fakes(
        monkeypatch,
        revision=_REVISION_0025,
        sql_closure=_source_sql_closure(document),
    )

    with pytest.raises(IntegrityFailure, match="CAS object count"):
        _call_target(
            fakes,
            source_set=source_set,
            manifest_sha256=manifest.manifest_sha256,
            source_resource=manifest.source.resource,
            target_resource=target,
        )


def test_target_recompute_rejects_target_cas_identity_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_set, manifest = _build_set(tmp_path / "source", _REVISION_0025)
    target = _prepare_target(tmp_path, monkeypatch, source_set)
    mismatched = target.model_copy(
        update={"cas": target.cas.model_copy(update={"file_identity": "1:2"})}
    )
    fakes = _install_fakes(
        monkeypatch,
        revision=_REVISION_0025,
        sql_closure=_source_sql_closure(_document(source_set)),
    )

    with pytest.raises(IntegrityFailure, match="target CAS identity differs"):
        _call_target(
            fakes,
            source_set=source_set,
            manifest_sha256=manifest.manifest_sha256,
            source_resource=manifest.source.resource,
            target_resource=mismatched,
        )


def test_target_recompute_rejects_sql_closure_difference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_set, manifest = _build_set(tmp_path / "source", _REVISION_0025)
    target = _prepare_target(tmp_path, monkeypatch, source_set)
    closure = _source_sql_closure(_document(source_set))
    closure["cas_content"]["content_sha256"] = "0" * 64
    closure = _reseal_sql_closure(closure)
    fakes = _install_fakes(
        monkeypatch,
        revision=_REVISION_0025,
        sql_closure=closure,
    )

    with pytest.raises(IntegrityFailure, match="SQL closure digest differs"):
        _call_target(
            fakes,
            source_set=source_set,
            manifest_sha256=manifest.manifest_sha256,
            source_resource=manifest.source.resource,
            target_resource=target,
        )


def test_target_recompute_rejects_owner_origin_or_segment_difference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_set, manifest = _build_set(tmp_path / "source", _REVISION_0025)
    target = _prepare_target(tmp_path, monkeypatch, source_set)
    document = _document(source_set)
    closure = _source_sql_closure(document)

    fakes = _install_fakes(
        monkeypatch,
        revision=_REVISION_0025,
        sql_closure=closure,
    )
    fakes.origins = LearningOwnerOriginIntegrity(
        _REVISION_0025,
        (
            VerifiedLearningOrigin(
                horizon_key="sha256/aa/" + "a" * 64,
                plan_ref="plan:1",
                state_ref="state:1",
                market_ref="market:1",
            ),
        ),
    )
    with pytest.raises(IntegrityFailure, match="Learning Owner origin digest differs"):
        _call_target(
            fakes,
            source_set=source_set,
            manifest_sha256=manifest.manifest_sha256,
            source_resource=manifest.source.resource,
            target_resource=target,
        )

    fakes = _install_fakes(
        monkeypatch,
        revision=_REVISION_0025,
        sql_closure=closure,
    )
    fakes.monitoring = MonitoringHistoryIntegrity(_REVISION_0025, ("synthetic-rule",), (), ())
    with pytest.raises(IntegrityFailure, match="monitoring_history evidence differs"):
        _call_target(
            fakes,
            source_set=source_set,
            manifest_sha256=manifest.manifest_sha256,
            source_resource=manifest.source.resource,
            target_resource=target,
        )


def test_target_recompute_rejects_writable_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_set, manifest = _build_set(tmp_path / "source", _REVISION_0025)
    target = _prepare_target(tmp_path, monkeypatch, source_set)
    fakes = _install_fakes(
        monkeypatch,
        revision=_REVISION_0025,
        sql_closure=_source_sql_closure(_document(source_set)),
    )
    fakes.transaction = ("off", "repeatable read")

    with pytest.raises(ContractError, match="repeatable-read read-only"):
        _call_target(
            fakes,
            source_set=source_set,
            manifest_sha256=manifest.manifest_sha256,
            source_resource=manifest.source.resource,
            target_resource=target,
        )


def test_target_recompute_rejects_target_identity_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_set, manifest = _build_set(tmp_path / "source", _REVISION_0025)
    target = _prepare_target(tmp_path, monkeypatch, source_set)
    fakes = _install_fakes(
        monkeypatch,
        revision=_REVISION_0025,
        sql_closure=_source_sql_closure(_document(source_set)),
    )
    fakes.identity_drift_at = 2

    with pytest.raises(IntegrityFailure, match="target identity changed"):
        _call_target(
            fakes,
            source_set=source_set,
            manifest_sha256=manifest.manifest_sha256,
            source_resource=manifest.source.resource,
            target_resource=target,
        )


def test_target_recompute_rejects_transaction_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_set, manifest = _build_set(tmp_path / "source", _REVISION_0025)
    target = _prepare_target(tmp_path, monkeypatch, source_set)
    fakes = _install_fakes(
        monkeypatch,
        revision=_REVISION_0025,
        sql_closure=_source_sql_closure(_document(source_set)),
    )
    fakes.owner_identity_drift_at = 3

    with pytest.raises(IntegrityFailure, match="transaction changed"):
        _call_target(
            fakes,
            source_set=source_set,
            manifest_sha256=manifest.manifest_sha256,
            source_resource=manifest.source.resource,
            target_resource=target,
        )


def test_target_recompute_rejects_source_target_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_set, manifest = _build_set(tmp_path / "source", _REVISION_0025)
    target = _prepare_target(tmp_path, monkeypatch, source_set)
    reused = target.model_copy(
        update={
            "cluster": target.cluster.model_copy(
                update={"system_identifier": manifest.source.resource.cluster.system_identifier}
            )
        }
    )
    fakes = _install_fakes(
        monkeypatch,
        revision=_REVISION_0025,
        sql_closure=_source_sql_closure(_document(source_set)),
    )

    with pytest.raises(ContractError, match="cluster identity equals the source"):
        _call_target(
            fakes,
            source_set=source_set,
            manifest_sha256=manifest.manifest_sha256,
            source_resource=manifest.source.resource,
            target_resource=reused,
        )
    assert fakes.identity_calls == 0


def test_target_recompute_rejects_filtered_rows_before_sql(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_set, manifest = _build_set(tmp_path / "source", _REVISION_0025)
    target = _prepare_target(tmp_path, monkeypatch, source_set)
    fakes = _install_fakes(
        monkeypatch,
        revision=_REVISION_0025,
        sql_closure=_source_sql_closure(_document(source_set)),
    )
    fakes.row_security = "on"

    with pytest.raises(IntegrityFailure, match="row_security=off is not effective"):
        _call_target(
            fakes,
            source_set=source_set,
            manifest_sha256=manifest.manifest_sha256,
            source_resource=manifest.source.resource,
            target_resource=target,
        )
    assert fakes.commands[0] == "SET LOCAL row_security = off"
    assert not fakes.reference_calls


def test_target_recompute_rejects_same_content_root_replaced_at_final_inventory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_set, manifest = _build_set(tmp_path / "source", _REVISION_0025)
    target = _prepare_target(tmp_path, monkeypatch, source_set)
    fakes = _install_fakes(
        monkeypatch,
        revision=_REVISION_0025,
        sql_closure=_source_sql_closure(_document(source_set)),
    )
    root = Path(target.cas.root).resolve()
    inventory = recovery_module._cas_inventory
    scans = 0

    def replace_at_exit(path: Path, *args: Any, **kwargs: Any) -> Any:
        nonlocal scans
        if path == root:
            scans += 1
            if scans == 2:
                original = root.with_name("original-objects")
                root.rename(original)
                shutil.copytree(original, root)
        return inventory(path, *args, **kwargs)

    monkeypatch.setattr(recovery_module, "_cas_inventory", replace_at_exit)

    with pytest.raises(IntegrityFailure, match="personal target CAS.*identity"):
        _call_target(
            fakes,
            source_set=source_set,
            manifest_sha256=manifest.manifest_sha256,
            source_resource=manifest.source.resource,
            target_resource=target,
        )
    assert scans == 2


@pytest.mark.parametrize("drain_failed", [False, True])
def test_target_closed_wrapper_returns_only_after_reader_closes_and_drain_rechecks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drain_failed: bool
) -> None:
    source_set, manifest = _build_set(tmp_path / "source", _REVISION_0025)
    target = _prepare_target(tmp_path, monkeypatch, source_set)
    gate: Any = SimpleNamespace(resource=target, state="CLOSED")
    reader: Any = object()
    engine: Any = object()
    files: Any = object()
    comparison = object()
    events: list[str] = []

    @contextmanager
    def hold(*args: Any) -> Iterator[None]:
        assert args == (engine, files, "a" * 64, gate)
        events.append("locked")
        yield
        events.append("drain recheck")
        if drain_failed:
            raise ValueError("target is not drained")

    @contextmanager
    def open_reader() -> Iterator[Any]:
        events.append("reader opened")
        try:
            yield reader
        finally:
            events.append("reader closed")

    def compare(connection: Any, **kwargs: Any) -> object:
        assert connection is reader
        assert kwargs["target_resource"] is target
        assert kwargs["expected_target_database_oid"] == target.database.oid
        events.append("compare")
        return comparison

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", hold)
    monkeypatch.setattr(recovery_module, "_compare_personal_owner_closure_on_target", compare)
    kwargs = {
        "set_path": source_set,
        "expected_manifest_sha256": manifest.manifest_sha256,
        "source_resource": manifest.source.resource,
        "expected_revision": _REVISION_0025,
        "expected_target_role": _TARGET_ROLE,
    }
    if drain_failed:
        with pytest.raises(ValueError, match="target is not drained"):
            recovery_module._verify_closed_personal_owner_target(
                engine, files, "a" * 64, gate, open_reader, **kwargs
            )
    else:
        assert (
            recovery_module._verify_closed_personal_owner_target(
                engine, files, "a" * 64, gate, open_reader, **kwargs
            )
            is comparison
        )
    assert events == ["locked", "reader opened", "compare", "reader closed", "drain recheck"]
