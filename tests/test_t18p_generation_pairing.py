"""Offline T18 v2 new-generation pairing and appended state-machine checks.

These tests never open a database. They pin the additive rebind SQL asset,
exercise the production multi-generation observer readback, validate the
pairing contracts, and drive the target pairing verifier and its CLOSED
wrapper with in-memory history and reader doubles.
"""

from __future__ import annotations

import hashlib
import io
import re
import sys
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final, cast
from unittest.mock import MagicMock, Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import Connection

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_t18p_owner_closure_readback as _readback  # type: ignore[import-not-found]
import test_t18p_unified_target_verify as _unified  # type: ignore[import-not-found]

from trading_system.platform import maintenance_migration_stage as stage
from trading_system.platform import maintenance_observer as observer
from trading_system.platform import recovery as recovery_module
from trading_system.platform import recovery_contracts as contracts_module
from trading_system.platform.maintenance_contracts import (
    BackendIdentity,
    CASIdentity,
    ClusterIdentity,
    DatabaseIdentity,
    GateSnapshot,
    ResourceIdentity,
    RootIdentity,
    RuntimeSession,
)
from trading_system.platform.maintenance_recovery_checks import (
    LearningOwnerTransactionIdentity,
)
from trading_system.platform.maintenance_release import ReleaseAuthorization
from trading_system.platform.recovery_contracts import (
    PERSONAL_GENERATION_PAIRING_VERSION,
    ContractError,
    IntegrityFailure,
    PersonalGenerationPairingCoverage,
    PersonalGenerationPairingReceipt,
    PersonalTargetCreationIntent,
    PersonalTargetVerificationCoverage,
    PersonalTargetVerificationReceipt,
    document_digest,
    new_personal_target_intent,
)

CONTRACT: Final = "t18.personal-maintenance@2"
SID = "S-1-5-21-1111111111-2222222222-3333333333-1001"
NOW = datetime(2026, 12, 9, 2, tzinfo=UTC)

SOURCE_INCARNATION = "11111111-1111-4111-8111-111111111111"
TARGET_INCARNATION = "22222222-2222-4222-8222-222222222222"
SOURCE_OPERATION = "33333333-3333-4333-8333-333333333333"
TARGET_OPERATION = "44444444-4444-4444-8444-444444444444"
SOURCE_SESSION_NONCE = "55555555-5555-4555-8555-555555555555"
TARGET_SESSION_NONCE = "66666666-6666-4666-8666-666666666666"
SOURCE_AUTHORIZATION = "77777777-7777-4777-8777-777777777777"
TARGET_AUTHORIZATION = "88888888-8888-4888-8888-888888888888"
TARGET_APPROVAL = "99999999-9999-4999-8999-999999999990"
UNRELATED = "99999999-9999-4999-8999-999999999999"

SOURCE_OID = 16384
TARGET_OID = 24680
SOURCE_SYSTEM_IDENTIFIER = "12345"
TARGET_SYSTEM_IDENTIFIER = "54321"

SOURCE_RELEASE = "a1" * 32
SOURCE_EVIDENCE = "b1" * 32
TARGET_RELEASE = "c1" * 32
TARGET_EVIDENCE = "d1" * 32
TARGET_REBIND_LOG = "e1" * 32

SQL_PATH = Path(recovery_module.__file__).with_name("maintenance_rebind_v2.sql")
REBIND_SQL = SQL_PATH.read_text(encoding="utf-8")
REBIND_SQL_SHA256 = hashlib.sha256(SQL_PATH.read_bytes()).hexdigest()
SQL_FLAT = " ".join(REBIND_SQL.split())

EVENT_KINDS = (
    "INSTALL",
    "STATE_TRANSITION",
    "SESSION_BEGIN",
    "SESSION_END",
    "SESSION_RECONCILED",
    "REJECTION",
    "RELEASE_AUTHORIZED",
    "RESTORE_REBIND",
)
FIVE_FUNCTIONS = (
    "maintenance_gate_identity_v2",
    "maintenance_chain_event_v2",
    "maintenance_require_event_v2",
    "maintenance_require_release_owner_v2",
    "session_begin_v2",
)
REBIND_SIGNATURE = "uuid, bigint, text, uuid, jsonb, text, text, text"


# --------------------------------------------------------------------------
# Group 1: additive SQL asset structure and static safety boundary.
# --------------------------------------------------------------------------


def _rebind_function_body() -> str:
    start = REBIND_SQL.index("CREATE FUNCTION platform.maintenance_rebind_target_v2(")
    end = REBIND_SQL.index("$fn$;", start) + len("$fn$;")
    return REBIND_SQL[start:end]


def test_rebind_sql_declares_eight_event_kinds_and_one_unique_index() -> None:
    for kind in EVENT_KINDS:
        assert f"'{kind}'" in REBIND_SQL
    assert REBIND_SQL.count("CREATE UNIQUE INDEX maintenance_event_rebind") == 1
    assert "WHERE result = 'APPLIED' AND event_kind = 'RESTORE_REBIND'" in SQL_FLAT
    index_at = REBIND_SQL.index("CREATE UNIQUE INDEX maintenance_event_rebind")
    constraint_at = REBIND_SQL.index("maintenance_events_event_kind_check")
    assert constraint_at < index_at


def test_rebind_sql_replaces_five_functions_and_adds_one_controlled_entrypoint() -> None:
    for name in FIVE_FUNCTIONS:
        assert f"CREATE OR REPLACE FUNCTION platform.{name}(" in REBIND_SQL
    assert REBIND_SQL.count("CREATE OR REPLACE FUNCTION") == 5
    assert REBIND_SQL.count("CREATE FUNCTION platform.maintenance_rebind_target_v2(") == 1
    assert "CREATE OR REPLACE FUNCTION platform.maintenance_rebind_target_v2(" not in REBIND_SQL


def test_rebind_entrypoint_is_invoker_only_with_exact_eight_parameter_signature() -> None:
    body = _rebind_function_body()

    assert "SECURITY INVOKER" in body
    assert "SECURITY DEFINER" not in body
    assert "LANGUAGE plpgsql" in body
    assert "SET search_path = pg_catalog, pg_temp" in body
    assert "SET TimeZone = 'UTC'" in body
    assert "RETURNS text" in body

    head, tail = body.split("CREATE FUNCTION platform.maintenance_rebind_target_v2(", 1)
    assert head.strip() == ""
    parameters = tail.split(") RETURNS text", 1)[0]
    lines = [line.strip().rstrip(",") for line in parameters.splitlines() if line.strip()]
    assert lines == [
        "expected_source_incarnation uuid",
        "expected_source_tail_seq bigint",
        "expected_source_tail_hash text",
        "restore_operation_id uuid",
        "target_resource jsonb",
        "verification_receipt_sha256 text",
        "restore_intent_sha256 text",
        "verified_principal text",
    ]
    assert len(lines) == 8


def test_rebind_entrypoint_is_owned_by_the_gate_owner_and_revoked_from_every_caller() -> None:
    assert (
        "ALTER FUNCTION platform.maintenance_rebind_target_v2("
        f"{REBIND_SIGNATURE}) OWNER TO t18p_gate_owner" in SQL_FLAT
    )
    for name in FIVE_FUNCTIONS[:-1]:
        assert f"ALTER FUNCTION platform.{name}() OWNER TO t18p_gate_owner" in SQL_FLAT
    assert (
        "ALTER FUNCTION platform.session_begin_v2(jsonb, bigint, text, uuid, jsonb) "
        "OWNER TO t18p_gate_owner" in SQL_FLAT
    )

    assert "REVOKE ALL ON FUNCTION" in SQL_FLAT
    revoked = SQL_FLAT.split("REVOKE ALL ON FUNCTION", 1)[1]
    for name in (*FIVE_FUNCTIONS[:-1], "maintenance_rebind_target_v2"):
        assert name in revoked
    assert (
        "platform.maintenance_rebind_target_v2("
        f"{REBIND_SIGNATURE}) FROM PUBLIC, ts_test, t18p_session, t18p_observer, t18p_operator"
        in SQL_FLAT
    )
    assert (
        "REVOKE ALL ON FUNCTION platform.session_begin_v2(jsonb, bigint, text, uuid, jsonb) "
        "FROM PUBLIC, ts_test, t18p_observer, t18p_operator" in SQL_FLAT
    )
    assert (
        "GRANT EXECUTE ON FUNCTION platform.session_begin_v2(jsonb, bigint, text, uuid, jsonb) "
        "TO t18p_session" in SQL_FLAT
    )
    assert "TO PUBLIC" not in SQL_FLAT


def test_rebind_sql_pins_endpoint_roles_and_database_barrier_guards() -> None:
    for required in (
        "inet_server_port() IS DISTINCT FROM 63372",
        "cluster_doc->>'port' IS DISTINCT FROM '63372'",
        "session_user <> 't18p_operator'",
        "current_user <> 't18p_gate_owner'",
        "current_database() <> 'ai_investment_test'",
        "platform.maintenance_release_holds_database_barrier_v2(expected_source_incarnation) "
        "IS NOT TRUE",
        "platform.maintenance_release_holds_database_barrier_v2(target_incarnation) IS NOT TRUE",
        "maintenance_release_writer_role_state_v2(false) IS NOT TRUE",
        "FROM pg_prepared_xacts WHERE database = current_database()",
        "rolname = 't18p_gate_owner' AND NOT rolcanlogin",
        "GRANT EXECUTE ON FUNCTION platform.maintenance_cluster_identity_v2() TO t18p_gate_owner;",
        "maintenance_release_v2.sql prerequisite is not installed",
        "OLD.state <> 'CLOSED'",
        "OLD.runtime_session->>'state' NOT IN ('NONE', 'CLEAN')",
        "gate.state IS DISTINCT FROM 'CLOSED'",
        "gate.runtime_session->>'state' NOT IN ('NONE', 'CLEAN')",
        "NEW.from_state <> 'CLOSED'",
    ):
        assert required in SQL_FLAT
    rebind_body = SQL_FLAT[
        SQL_FLAT.index("CREATE FUNCTION platform.maintenance_rebind_target_v2(") :
    ]
    assert rebind_body.index("FROM platform.maintenance_gate WHERE gate_id = 1 FOR UPDATE") < (
        rebind_body.index("maintenance_release_holds_database_barrier_v2")
    )
    assert rebind_body.index("maintenance_release_holds_database_barrier_v2") < (
        rebind_body.index("maintenance_release_writer_role_state_v2(false)")
    )


def test_rebind_sql_enforces_jsonb_types_and_source_target_separation() -> None:
    for required in (
        "jsonb_typeof(target_resource) IS DISTINCT FROM 'object'",
        "jsonb_typeof(target_resource->'incarnation') IS DISTINCT FROM 'string'",
        "jsonb_typeof(db_doc->'name') IS DISTINCT FROM 'string'",
        "jsonb_typeof(db_doc->'oid') IS DISTINCT FROM 'number'",
        "jsonb_typeof(db_doc->'app_role') IS DISTINCT FROM 'string'",
        "jsonb_typeof(cluster_doc->'system_identifier') IS DISTINCT FROM 'string'",
        "jsonb_typeof(cluster_doc->'port') IS DISTINCT FROM 'number'",
        "jsonb_typeof(cas_doc->'root') IS DISTINCT FROM 'string'",
        "jsonb_typeof(cas_doc->'file_identity') IS DISTINCT FROM 'string'",
        "jsonb_typeof(cas_doc->'nonce') IS DISTINCT FROM 'string'",
        "target_incarnation = expected_source_incarnation",
        "tail.resource_incarnation IS DISTINCT FROM expected_source_incarnation",
        "cluster_doc->>'system_identifier' IS NOT DISTINCT FROM "
        "gate.cluster_identity->>'system_identifier'",
        "replace(lower(cas_doc->>'root'), '\\', '/') IS NOT DISTINCT FROM "
        "replace(lower(gate.cas_root_identity->>'root'), '\\', '/')",
        "replace(lower(cluster_doc->>'data_directory'), '\\', '/') IS DISTINCT FROM "
        "replace(lower(actual_data_dir), '\\', '/')",
        "target_incarnation::text IS NOT DISTINCT FROM gate.cas_root_identity->>'nonce'",
        "cas_doc->>'nonce' IS NOT DISTINCT FROM expected_source_incarnation::text",
        "prior.resource_incarnation = target_incarnation",
    ):
        assert required in SQL_FLAT


def test_rebind_sql_never_mutates_history_roles_or_reopens_the_gate() -> None:
    assert re.search(r"\bDELETE\s+FROM\s+platform\.maintenance_events\b", REBIND_SQL, re.I) is None
    assert re.search(r"\bUPDATE\s+platform\.maintenance_events\b", REBIND_SQL, re.I) is None
    assert re.search(r"\bTRUNCATE\b", REBIND_SQL, re.I) is None
    assert re.search(r"\bDROP\s+TRIGGER\b", REBIND_SQL, re.I) is None
    assert re.search(r"\bDROP\s+(?:TABLE|SCHEMA|DATABASE|FUNCTION)\b", REBIND_SQL, re.I) is None
    assert re.search(r"\b(?:CREATE|ALTER|DROP)\s+ROLE\b", REBIND_SQL, re.I) is None
    assert re.search(r"\bSET\s+ROLE\b", REBIND_SQL, re.I) is None
    assert re.search(r"\bALTER\s+DEFAULT\s+PRIVILEGES\b", REBIND_SQL, re.I) is None
    assert re.search(r"\bGRANT\b[^;]*\bTO\s+PUBLIC\b", REBIND_SQL, re.I | re.S) is None
    assert re.search(r"\(\s*'CLOSED'\s*,\s*'OPEN'\s*\)", REBIND_SQL, re.I) is None


def test_rebind_sql_only_declares_the_rebind_boundary_as_a_new_generation() -> None:
    assert "RESTORE_REBIND" in REBIND_SQL
    assert "maintenance gate must start closed" in REBIND_SQL
    assert "maintenance generation rebind must land on a verified closed epoch 0" in SQL_FLAT
    assert "new generation must begin with a controlled RESTORE_REBIND event" in SQL_FLAT
    assert "invalid maintenance generation rebind event" in SQL_FLAT
    assert "restored gate or retained history tail does not match pinned source" in SQL_FLAT


def test_qualify_rebind_sql_asset_accepts_the_real_pinned_file() -> None:
    sql, digest = recovery_module._qualify_rebind_sql_asset(REBIND_SQL_SHA256)

    assert digest == REBIND_SQL_SHA256
    assert sql == SQL_PATH.read_bytes().decode("utf-8")


@pytest.mark.parametrize("digest", ["not-a-digest", "", "A" * 64, "0" * 63, "g" * 64, 17, None])
def test_qualify_rebind_sql_asset_rejects_a_non_str_or_malformed_digest(digest: object) -> None:
    with pytest.raises(ContractError, match="rebind SQL digest is invalid"):
        recovery_module._qualify_rebind_sql_asset(cast(Any, digest))


def test_qualify_rebind_sql_asset_rejects_a_different_trusted_pin() -> None:
    wrong = "0" * 64 if REBIND_SQL_SHA256 != "0" * 64 else "1" * 64

    with pytest.raises(IntegrityFailure, match="does not match the trusted pin"):
        recovery_module._qualify_rebind_sql_asset(wrong)


class _FakeSQLPath:
    def __init__(self, data: bytes, *, symlink: bool = False, regular: bool = True) -> None:
        self._data = data
        self._symlink = symlink
        self._regular = regular

    def with_name(self, name: str) -> _FakeSQLPath:
        return self

    def is_symlink(self) -> bool:
        return self._symlink

    def is_junction(self) -> bool:
        return False

    def open(self, mode: str = "rb") -> io.BytesIO:
        return io.BytesIO(self._data)


def _inject_sql(
    monkeypatch: pytest.MonkeyPatch,
    tampered: str,
    *,
    symlink: bool = False,
    regular: bool = True,
) -> str:
    data = tampered.encode("utf-8")
    fake = _FakeSQLPath(data, symlink=symlink, regular=regular)
    monkeypatch.setattr(recovery_module, "Path", lambda *args, **kwargs: fake)
    monkeypatch.setattr(recovery_module, "ensure_no_symlink", lambda path, label: path)
    monkeypatch.setattr(recovery_module, "is_regular_file", lambda path: regular)
    return hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize(
    ("injected", "match"),
    [
        (
            "\nSELECT 1; GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA platform TO t18p_operator;\n",
            "unexpected GRANT",
        ),
        ("\nALTER TABLE platform.maintenance_events DISABLE TRIGGER ALL;\n", "disable triggers"),
        ("\nSET LOCAL session_replication_role = 'replica';\n", "disable triggers"),
        (
            "\nALTER TABLE platform.maintenance_gate ADD COLUMN extra text;\n",
            "alter platform.maintenance_gate",
        ),
        ("\nCREATE TABLE platform.rogue (id int);\n", "create tables or databases"),
    ],
)
def test_qualify_rebind_sql_asset_rejects_midline_grants_and_trigger_bypass(
    monkeypatch: pytest.MonkeyPatch,
    injected: str,
    match: str,
) -> None:
    with pytest.raises(ContractError, match=match):
        recovery_module._qualify_rebind_sql_asset(_inject_sql(monkeypatch, REBIND_SQL + injected))


def test_qualify_rebind_sql_asset_rejects_symlink_and_non_regular_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ContractError, match="must not be a link"):
        recovery_module._qualify_rebind_sql_asset(
            _inject_sql(monkeypatch, REBIND_SQL, symlink=True)
        )
    with pytest.raises(ContractError, match="must be a regular file"):
        recovery_module._qualify_rebind_sql_asset(
            _inject_sql(monkeypatch, REBIND_SQL, regular=False)
        )


def test_qualify_rebind_sql_asset_rejects_tampered_history_mutation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tampered = REBIND_SQL + "\nDELETE FROM platform.maintenance_events WHERE 1 = 1;\n"

    with pytest.raises(ContractError, match="cannot mutate maintenance history"):
        recovery_module._qualify_rebind_sql_asset(_inject_sql(monkeypatch, tampered))


def test_qualify_rebind_sql_asset_rejects_a_dropped_immutability_trigger(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tampered = REBIND_SQL + "\nDROP TRIGGER maintenance_immutable ON platform.maintenance_events;\n"

    with pytest.raises(ContractError, match="cannot drop triggers"):
        recovery_module._qualify_rebind_sql_asset(_inject_sql(monkeypatch, tampered))


def test_qualify_rebind_sql_asset_rejects_role_creation_and_public_grants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ContractError, match="cannot create, alter, drop, or assume roles"):
        recovery_module._qualify_rebind_sql_asset(
            _inject_sql(monkeypatch, REBIND_SQL + "\nCREATE ROLE synthetic_caller LOGIN;\n")
        )
    with pytest.raises(ContractError, match="cannot grant privileges to PUBLIC"):
        recovery_module._qualify_rebind_sql_asset(
            _inject_sql(
                monkeypatch,
                REBIND_SQL + "\nGRANT SELECT ON platform.maintenance_events TO PUBLIC;\n",
            )
        )


def test_qualify_rebind_sql_asset_rejects_a_missing_required_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tampered = REBIND_SQL.replace("inet_server_port() IS DISTINCT FROM 63372", "TRUE")
    assert tampered != REBIND_SQL

    with pytest.raises(ContractError, match="missing required guard"):
        recovery_module._qualify_rebind_sql_asset(_inject_sql(monkeypatch, tampered))


def test_qualify_rebind_sql_asset_rejects_a_reintroduced_legacy_edge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tampered = REBIND_SQL.replace(
        "('READY_TO_RELEASE','OPEN')", "('READY_TO_RELEASE','OPEN'), ('CLOSED', 'OPEN')"
    )
    assert tampered != REBIND_SQL

    with pytest.raises(ContractError, match="historical CLOSED -> OPEN edge"):
        recovery_module._qualify_rebind_sql_asset(_inject_sql(monkeypatch, tampered))


# --------------------------------------------------------------------------
# Shared generation history fixtures for the observer and stage checks.
# --------------------------------------------------------------------------


_SOURCE_RESOURCE = ResourceIdentity(
    environment="TEST",
    incarnation=SOURCE_INCARNATION,
    database=DatabaseIdentity(name="ai_investment_test", oid=SOURCE_OID, app_role="ts_test"),
    cluster=ClusterIdentity(
        system_identifier=SOURCE_SYSTEM_IDENTIFIER,
        data_directory=(contracts_module._PERSONAL_SOURCE_ROOT / "cluster").as_posix(),
        host="127.0.0.1",
        port=63371,
    ),
    cas=CASIdentity(
        root=(contracts_module._PERSONAL_SOURCE_ROOT / "storage" / "objects").as_posix(),
        file_identity="synthetic-source:cas",
        nonce=str(uuid4()),
    ),
)

_TARGET_RESOURCE = ResourceIdentity(
    environment="TEST",
    incarnation=TARGET_INCARNATION,
    database=DatabaseIdentity(name="ai_investment_test", oid=TARGET_OID, app_role="ts_test"),
    cluster=ClusterIdentity(
        system_identifier=TARGET_SYSTEM_IDENTIFIER,
        data_directory=contracts_module.PERSONAL_TARGET_PGDATA.as_posix(),
        host="127.0.0.1",
        port=63372,
    ),
    cas=CASIdentity(
        root=contracts_module.PERSONAL_TARGET_CAS_ROOT.as_posix(),
        file_identity="100:9",
        nonce=str(uuid4()),
    ),
)


def _source_resource() -> ResourceIdentity:
    return _SOURCE_RESOURCE


def _target_resource() -> ResourceIdentity:
    return _TARGET_RESOURCE


def _root() -> RootIdentity:
    return RootIdentity(
        pid=100, started_at=NOW, principal="SYNTHETIC", code_sha="b" * 40, workers=()
    )


def _backend(oid: int, system_identifier: str) -> BackendIdentity:
    return BackendIdentity(
        pid=200,
        started_at=NOW,
        session_user="t18p_session",
        database_oid=oid,
        cluster_system_identifier=system_identifier,
    )


class _Events:
    """Deterministic append-only maintenance_events rows for one tenant history."""

    def __init__(
        self,
        resource_key: str,
        *,
        oid: int,
        system_identifier: str,
        rows: list[dict[str, Any]] | None = None,
    ) -> None:
        self.resource_key = resource_key
        self.rows: list[dict[str, Any]] = [] if rows is None else rows
        self.prev: str | None = self.rows[-1]["event_hash"] if self.rows else None
        self.root = _root()
        self.backend = _backend(oid, system_identifier)

    def add(
        self,
        kind: str,
        *,
        from_state: str | None,
        to_state: str,
        expected_epoch: int,
        actual_epoch: int,
        operation: str,
        result: str = "APPLIED",
        release_hash: str | None = None,
        evidence: str | None = None,
        log_hash: str | None = None,
        authorization_id: str | None = None,
        actor: str = SID,
        nonce: str | None = None,
        session_epoch: int | None = None,
        event_id: str | None = None,
        resource_key: str | None = None,
        event_hash: str | None = None,
    ) -> dict[str, Any]:
        seq = len(self.rows) + 1
        key = self.resource_key if resource_key is None else resource_key
        digest = (
            event_hash
            or hashlib.sha256(f"{key}|{seq}|{kind}|{to_state}|{actual_epoch}".encode()).hexdigest()
        )
        row: dict[str, Any] = {
            "event_seq": seq,
            "event_id": event_id or str(uuid4()),
            "event_kind": kind,
            "gate_contract": CONTRACT,
            "result": result,
            "from_state": from_state,
            "to_state": to_state,
            "expected_epoch": expected_epoch,
            "actual_epoch": actual_epoch,
            "operation_key": operation,
            "resource_key": key,
            "release_hash": release_hash,
            "evidence_sha256": evidence,
            "log_sha256": log_hash,
            "authorization_id": authorization_id,
            "actor": actor,
            "recorded_at": NOW + timedelta(seconds=seq),
            "prev_event_hash": self.prev,
            "event_hash": digest,
            "verified_hash": True,
            "nonce_key": nonce,
            "session_start_epoch": session_epoch,
            "root_process_identity": self.root.model_dump(mode="json") if nonce else None,
            "backend_identity": self.backend.model_dump(mode="json") if nonce else None,
        }
        self.rows.append(row)
        self.prev = digest
        return row


def _authorization(
    resource: ResourceIdentity,
    *,
    authorization_id: str,
    operation: str,
    ready_epoch: int,
    release_hash: str,
    verification_hash: str,
) -> ReleaseAuthorization:
    return ReleaseAuthorization(
        contract="t18.personal-release-authorization@2",
        authorization_id=authorization_id,
        resource=resource,
        ready_epoch=ready_epoch,
        operation_id=operation,
        release_hash=release_hash,
        verification_hash=verification_hash,
        principal=SID,
        expires_at=NOW + timedelta(minutes=30),
    )


def _source_authorization() -> ReleaseAuthorization:
    return _authorization(
        _source_resource(),
        authorization_id=SOURCE_AUTHORIZATION,
        operation=SOURCE_OPERATION,
        ready_epoch=3,
        release_hash=SOURCE_RELEASE,
        verification_hash=SOURCE_EVIDENCE,
    )


def _target_authorization() -> ReleaseAuthorization:
    return _authorization(
        _target_resource(),
        authorization_id=TARGET_AUTHORIZATION,
        operation=TARGET_OPERATION,
        ready_epoch=3,
        release_hash=TARGET_RELEASE,
        verification_hash=TARGET_EVIDENCE,
    )


def _source_events() -> _Events:
    authorization = _source_authorization()
    log_hash = hashlib.sha256(authorization.original_bytes()).hexdigest()
    events = _Events(SOURCE_INCARNATION, oid=SOURCE_OID, system_identifier=SOURCE_SYSTEM_IDENTIFIER)
    events.add(
        "INSTALL",
        from_state=None,
        to_state="CLOSED",
        expected_epoch=0,
        actual_epoch=0,
        operation=SOURCE_OPERATION,
    )
    events.add(
        "STATE_TRANSITION",
        from_state="CLOSED",
        to_state="MIGRATING",
        expected_epoch=0,
        actual_epoch=1,
        operation=SOURCE_OPERATION,
        release_hash=SOURCE_RELEASE,
        evidence=SOURCE_EVIDENCE,
    )
    events.add(
        "STATE_TRANSITION",
        from_state="MIGRATING",
        to_state="VERIFYING",
        expected_epoch=1,
        actual_epoch=2,
        operation=SOURCE_OPERATION,
        release_hash=SOURCE_RELEASE,
        evidence=SOURCE_EVIDENCE,
    )
    events.add(
        "STATE_TRANSITION",
        from_state="VERIFYING",
        to_state="READY_TO_RELEASE",
        expected_epoch=2,
        actual_epoch=3,
        operation=SOURCE_OPERATION,
        release_hash=SOURCE_RELEASE,
        evidence=SOURCE_EVIDENCE,
    )
    events.add(
        "RELEASE_AUTHORIZED",
        from_state="READY_TO_RELEASE",
        to_state="READY_TO_RELEASE",
        expected_epoch=3,
        actual_epoch=3,
        operation=SOURCE_OPERATION,
        release_hash=SOURCE_RELEASE,
        evidence=SOURCE_EVIDENCE,
        log_hash=log_hash,
        actor=SID,
        event_id=SOURCE_AUTHORIZATION,
    )
    events.add(
        "STATE_TRANSITION",
        from_state="READY_TO_RELEASE",
        to_state="OPEN",
        expected_epoch=3,
        actual_epoch=4,
        operation=SOURCE_OPERATION,
        release_hash=SOURCE_RELEASE,
        evidence=SOURCE_EVIDENCE,
        log_hash=log_hash,
        authorization_id=SOURCE_AUTHORIZATION,
    )
    events.add(
        "SESSION_BEGIN",
        from_state="OPEN",
        to_state="OPEN",
        expected_epoch=4,
        actual_epoch=4,
        operation=SOURCE_OPERATION,
        release_hash=SOURCE_RELEASE,
        nonce=SOURCE_SESSION_NONCE,
        session_epoch=4,
    )
    events.add(
        "SESSION_END",
        from_state="OPEN",
        to_state="OPEN",
        expected_epoch=4,
        actual_epoch=4,
        operation=SOURCE_OPERATION,
        release_hash=SOURCE_RELEASE,
        nonce=SOURCE_SESSION_NONCE,
        session_epoch=4,
    )
    events.add(
        "STATE_TRANSITION",
        from_state="OPEN",
        to_state="CLOSING",
        expected_epoch=4,
        actual_epoch=5,
        operation=SOURCE_OPERATION,
        release_hash=SOURCE_RELEASE,
    )
    events.add(
        "STATE_TRANSITION",
        from_state="CLOSING",
        to_state="CLOSED",
        expected_epoch=5,
        actual_epoch=6,
        operation=SOURCE_OPERATION,
        release_hash=SOURCE_RELEASE,
    )
    return events


def _session(
    state: str, *, epoch: int, nonce: str, oid: int, system_identifier: str
) -> RuntimeSession:
    if state == "NONE":
        return RuntimeSession(
            nonce=None,
            root_process_identity=None,
            backend_identity=None,
            start_epoch=None,
            state="NONE",
            outcome=None,
            verification_hash=None,
        )
    return RuntimeSession(
        nonce=nonce,
        root_process_identity=_root(),
        backend_identity=_backend(oid, system_identifier),
        start_epoch=epoch,
        state=cast(Any, state),
        outcome="COMPLETED" if state == "CLEAN" else None,
        verification_hash=None,
    )


def _gate(
    *,
    state: str,
    epoch: int,
    operation: str | None,
    to_release: str | None,
    last_verified: str | None,
    session: RuntimeSession,
) -> GateSnapshot:
    return GateSnapshot(
        gate_contract=CONTRACT,
        state=cast(Any, state),
        epoch=epoch,
        resource=_target_resource(),
        operation_id=operation,
        from_release_hash=None,
        to_release_hash=to_release,
        last_verified_hash=last_verified,
        runtime_session=session,
    )


def _history(end: str) -> tuple[GateSnapshot, list[dict[str, Any]]]:
    """Build a two-generation history ending in the requested Gen 2 boundary."""
    source = _source_events()
    target = _Events(
        TARGET_INCARNATION,
        oid=TARGET_OID,
        system_identifier=TARGET_SYSTEM_IDENTIFIER,
        rows=source.rows,
    )
    target.add(
        "RESTORE_REBIND",
        from_state="CLOSED",
        to_state="CLOSED",
        expected_epoch=0,
        actual_epoch=0,
        operation=TARGET_OPERATION,
        evidence=TARGET_EVIDENCE,
        log_hash=TARGET_REBIND_LOG,
        actor=SID,
    )
    target.add(
        "STATE_TRANSITION",
        from_state="CLOSED",
        to_state="MIGRATING",
        expected_epoch=0,
        actual_epoch=1,
        operation=TARGET_OPERATION,
        release_hash=TARGET_RELEASE,
        evidence=TARGET_EVIDENCE,
        authorization_id=TARGET_APPROVAL,
    )
    migrating = _gate(
        state="MIGRATING",
        epoch=1,
        operation=TARGET_OPERATION,
        to_release=TARGET_RELEASE,
        last_verified=TARGET_EVIDENCE,
        session=_session(
            "NONE", epoch=0, nonce="", oid=TARGET_OID, system_identifier=TARGET_SYSTEM_IDENTIFIER
        ),
    )
    if end == "migrating":
        return migrating, target.rows

    target.add(
        "STATE_TRANSITION",
        from_state="MIGRATING",
        to_state="VERIFYING",
        expected_epoch=1,
        actual_epoch=2,
        operation=TARGET_OPERATION,
        release_hash=TARGET_RELEASE,
        evidence=TARGET_EVIDENCE,
    )
    target.add(
        "STATE_TRANSITION",
        from_state="VERIFYING",
        to_state="READY_TO_RELEASE",
        expected_epoch=2,
        actual_epoch=3,
        operation=TARGET_OPERATION,
        release_hash=TARGET_RELEASE,
        evidence=TARGET_EVIDENCE,
    )
    none_session = _session(
        "NONE", epoch=0, nonce="", oid=TARGET_OID, system_identifier=TARGET_SYSTEM_IDENTIFIER
    )
    ready = _gate(
        state="READY_TO_RELEASE",
        epoch=3,
        operation=TARGET_OPERATION,
        to_release=TARGET_RELEASE,
        last_verified=TARGET_EVIDENCE,
        session=none_session,
    )
    if end == "ready":
        return ready, target.rows

    authorization = _target_authorization()
    log_hash = hashlib.sha256(authorization.original_bytes()).hexdigest()
    target.add(
        "RELEASE_AUTHORIZED",
        from_state="READY_TO_RELEASE",
        to_state="READY_TO_RELEASE",
        expected_epoch=3,
        actual_epoch=3,
        operation=TARGET_OPERATION,
        release_hash=TARGET_RELEASE,
        evidence=TARGET_EVIDENCE,
        log_hash=log_hash,
        event_id=TARGET_AUTHORIZATION,
    )
    if end == "issuance":
        return ready, target.rows

    target.add(
        "STATE_TRANSITION",
        from_state="READY_TO_RELEASE",
        to_state="OPEN",
        expected_epoch=3,
        actual_epoch=4,
        operation=TARGET_OPERATION,
        release_hash=TARGET_RELEASE,
        evidence=TARGET_EVIDENCE,
        log_hash=log_hash,
        authorization_id=TARGET_AUTHORIZATION,
    )
    opened = _gate(
        state="OPEN",
        epoch=4,
        operation=TARGET_OPERATION,
        to_release=TARGET_RELEASE,
        last_verified=TARGET_EVIDENCE,
        session=none_session,
    )
    if end == "open_none":
        return opened, target.rows

    target.add(
        "SESSION_BEGIN",
        from_state="OPEN",
        to_state="OPEN",
        expected_epoch=4,
        actual_epoch=4,
        operation=TARGET_OPERATION,
        release_hash=TARGET_RELEASE,
        nonce=TARGET_SESSION_NONCE,
        session_epoch=4,
    )
    if end == "open_active":
        return (
            _gate(
                state="OPEN",
                epoch=4,
                operation=TARGET_OPERATION,
                to_release=TARGET_RELEASE,
                last_verified=TARGET_EVIDENCE,
                session=_session(
                    "ACTIVE",
                    epoch=4,
                    nonce=TARGET_SESSION_NONCE,
                    oid=TARGET_OID,
                    system_identifier=TARGET_SYSTEM_IDENTIFIER,
                ),
            ),
            target.rows,
        )

    if end == "closed_reconciled":
        target.add(
            "STATE_TRANSITION",
            from_state="OPEN",
            to_state="CLOSING",
            expected_epoch=4,
            actual_epoch=5,
            operation=TARGET_OPERATION,
            release_hash=TARGET_RELEASE,
        )
        target.add(
            "STATE_TRANSITION",
            from_state="CLOSING",
            to_state="CLOSED",
            expected_epoch=5,
            actual_epoch=6,
            operation=TARGET_OPERATION,
            release_hash=TARGET_RELEASE,
        )
        target.add(
            "SESSION_RECONCILED",
            from_state="CLOSED",
            to_state="CLOSED",
            expected_epoch=6,
            actual_epoch=6,
            operation=TARGET_OPERATION,
            release_hash=TARGET_RELEASE,
            evidence=TARGET_EVIDENCE,
            nonce=TARGET_SESSION_NONCE,
            session_epoch=4,
        )
        return (
            _gate(
                state="CLOSED",
                epoch=6,
                operation=TARGET_OPERATION,
                to_release=TARGET_RELEASE,
                last_verified=TARGET_EVIDENCE,
                session=_session(
                    "ACTIVE",
                    epoch=4,
                    nonce=TARGET_SESSION_NONCE,
                    oid=TARGET_OID,
                    system_identifier=TARGET_SYSTEM_IDENTIFIER,
                ),
            ),
            target.rows,
        )

    assert end == "open_clean"
    target.add(
        "SESSION_END",
        from_state="OPEN",
        to_state="OPEN",
        expected_epoch=4,
        actual_epoch=4,
        operation=TARGET_OPERATION,
        release_hash=TARGET_RELEASE,
        nonce=TARGET_SESSION_NONCE,
        session_epoch=4,
    )
    return (
        _gate(
            state="OPEN",
            epoch=4,
            operation=TARGET_OPERATION,
            to_release=TARGET_RELEASE,
            last_verified=TARGET_EVIDENCE,
            session=_session(
                "CLEAN",
                epoch=4,
                nonce=TARGET_SESSION_NONCE,
                oid=TARGET_OID,
                system_identifier=TARGET_SYSTEM_IDENTIFIER,
            ),
        ),
        target.rows,
    )


class _RowsConnection:
    def __init__(self, rows: Sequence[Mapping[str, Any]]) -> None:
        self._rows = rows

    def execute(self, statement: object, parameters: object = None) -> Any:
        result = Mock()
        result.mappings.return_value = self._rows
        return result


def _read(
    rows: Sequence[Mapping[str, Any]],
    gate: GateSnapshot,
) -> tuple[GateSnapshot, list[Any]]:
    return observer._read_history(cast(Connection, _RowsConnection(rows)), gate.resource)


class _ObserverHarness:
    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        gate: GateSnapshot,
        rows: list[dict[str, Any]],
        *,
        live_role: str = "t18p_observer",
        backend_ended: bool = True,
    ) -> None:
        self.snapshot = gate
        self.rows = rows
        self.live_role = live_role
        self.backend_ended = backend_ended
        self.group_ended = Mock(return_value=True)
        self.connection = MagicMock(spec=Connection)
        self.connection.dialect = SimpleNamespace(name="postgresql")
        self.connection.connection = SimpleNamespace(
            driver_connection=SimpleNamespace(autocommit=False)
        )
        self.connection.in_transaction.return_value = False
        self.connection.execute.side_effect = self._execute
        self.statements: list[str] = []
        monkeypatch.setattr(observer, "read_gate", Mock(return_value=gate))
        monkeypatch.setattr(observer, "verify_maintenance_cluster", Mock())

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
            assert params == {"pid": 200}
            result.scalar_one.return_value = self.backend_ended
        return result


# --------------------------------------------------------------------------
# Group 2: multi-generation observer readback.
# --------------------------------------------------------------------------


def test_read_history_accepts_two_linked_generations(monkeypatch: pytest.MonkeyPatch) -> None:
    gate, rows = _history("open_clean")
    monkeypatch.setattr(observer, "read_gate", Mock(return_value=gate))

    observed_gate, observed = _read(rows, gate)

    assert observed_gate == gate
    assert len(observed) == len(rows)
    rebind = [row for row in observed if row["event_kind"] == "RESTORE_REBIND"]
    assert len(rebind) == 1
    assert rebind[0]["resource_key"] == TARGET_INCARNATION
    assert rebind[0]["prev_event_hash"] == rows[9]["event_hash"]
    assert rebind[0]["from_state"] == "CLOSED"
    assert rebind[0]["to_state"] == "CLOSED"
    assert (rebind[0]["expected_epoch"], rebind[0]["actual_epoch"]) == (0, 0)


def test_generation_events_selects_only_the_active_suffix() -> None:
    _, rows = _history("open_clean")

    active = observer._generation_events(rows, TARGET_INCARNATION)

    assert active == rows[10:]
    assert active[0]["event_kind"] == "RESTORE_REBIND"
    assert {event["resource_key"] for event in active} == {TARGET_INCARNATION}
    with pytest.raises(ValueError, match="hash-chain"):
        observer._generation_events(rows, UNRELATED)


def test_single_generation_history_keeps_its_previous_shape() -> None:
    source = _source_events()

    active = observer._generation_events(source.rows, SOURCE_INCARNATION)

    assert active == source.rows
    assert len(active) == 10


def test_maintenance_start_accepts_gen2_none_session_despite_gen1_sessions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate, rows = _history("open_none")
    harness = _ObserverHarness(monkeypatch, gate, rows)

    evidence = observer.observe_maintenance_start(
        harness.connection,
        resource=_target_resource(),
        windows_group_ended=harness.group_ended,
        expected_release_hash=TARGET_RELEASE,
        expected_verification_hash=TARGET_EVIDENCE,
    )

    assert evidence.gate == gate
    assert evidence.predecessor_hash == rows[-1]["event_hash"]
    harness.group_ended.assert_not_called()
    assert any(row["nonce_key"] == SOURCE_SESSION_NONCE for row in rows)


def test_maintenance_start_accepts_gen2_clean_session_and_proves_departure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate, rows = _history("open_clean")
    harness = _ObserverHarness(monkeypatch, gate, rows)

    evidence = observer.observe_maintenance_start(
        harness.connection,
        resource=_target_resource(),
        windows_group_ended=harness.group_ended,
        expected_release_hash=TARGET_RELEASE,
        expected_verification_hash=TARGET_EVIDENCE,
    )

    assert evidence.gate.runtime_session.nonce == TARGET_SESSION_NONCE
    harness.group_ended.assert_called_once_with(_root())


def test_maintenance_start_rejects_an_active_gen2_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate, rows = _history("open_active")
    harness = _ObserverHarness(monkeypatch, gate, rows)

    with pytest.raises(ValueError, match="clean session"):
        observer.observe_maintenance_start(
            harness.connection,
            resource=_target_resource(),
            windows_group_ended=harness.group_ended,
            expected_release_hash=TARGET_RELEASE,
            expected_verification_hash=TARGET_EVIDENCE,
        )


@pytest.mark.parametrize("end", ["open_active", "open_clean"])
def test_maintenance_session_readback_binds_the_gen2_session(
    monkeypatch: pytest.MonkeyPatch, end: str
) -> None:
    gate, rows = _history(end)
    harness = _ObserverHarness(monkeypatch, gate, rows)

    readback = observer.observe_maintenance_session(
        harness.connection,
        resource=_target_resource(),
        nonce=TARGET_SESSION_NONCE,
        windows_group_ended=harness.group_ended,
    )

    begin = [row for row in rows if row["event_kind"] == "SESSION_BEGIN"][-1]
    assert readback.begin_event_hash == begin["event_hash"]
    assert readback.gate.runtime_session.nonce == TARGET_SESSION_NONCE
    if end == "open_clean":
        assert readback.terminal_event_hash == rows[-1]["event_hash"]
    else:
        assert readback.terminal_event_hash is None
    with pytest.raises(ValueError, match="cannot establish"):
        observer.observe_maintenance_session(
            harness.connection,
            resource=_target_resource(),
            nonce=UNRELATED,
            windows_group_ended=harness.group_ended,
        )


def test_ready_readback_resolves_the_gen2_same_epoch_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate, rows = _history("ready")
    harness = _ObserverHarness(monkeypatch, gate, rows)
    ready_events = [
        row
        for row in rows
        if row["event_kind"] == "STATE_TRANSITION"
        and row["to_state"] == "READY_TO_RELEASE"
        and row["expected_epoch"] == 2
    ]
    assert len(ready_events) == 2
    expected = gate.model_copy(update={"state": "VERIFYING", "epoch": 2})

    observed = observer.observe_maintenance_ready(
        harness.connection, expected, ready_events[-1]["event_hash"]
    )

    assert observed == TARGET_EVIDENCE
    with pytest.raises(ValueError, match="attempted release"):
        observer.observe_maintenance_ready(
            harness.connection, expected, ready_events[0]["event_hash"]
        )


def test_release_readback_uses_the_gen2_authorization_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate, rows = _history("open_none")
    harness = _ObserverHarness(monkeypatch, gate, rows)

    receipt = observer.observe_maintenance_release(harness.connection, _target_authorization())

    assert receipt is not None
    assert receipt.open_epoch == 4
    assert receipt.event_hash == rows[-1]["event_hash"]
    assert receipt.authorization_event_hash == rows[-2]["event_hash"]


def test_issuance_readback_uses_the_gen2_authorization_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate, rows = _history("issuance")
    harness = _ObserverHarness(monkeypatch, gate, rows)

    issued = observer.observe_maintenance_issuance(harness.connection, _target_authorization())

    assert issued == rows[-1]["event_hash"]
    assert observer.observe_maintenance_release(harness.connection, _target_authorization()) is None


def test_reconciliation_readback_uses_the_gen2_terminal_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate, rows = _history("closed_reconciled")
    harness = _ObserverHarness(monkeypatch, gate, rows)

    observed = observer.observe_maintenance_reconciliation(
        harness.connection, gate, rows[-1]["event_hash"]
    )

    assert observed == TARGET_EVIDENCE
    with pytest.raises(ValueError, match="attempted operation"):
        observer.observe_maintenance_reconciliation(
            harness.connection, gate, rows[-2]["event_hash"]
        )


def test_migration_intent_matches_only_the_gen2_registration() -> None:
    gate, rows = _history("migrating")
    migrating = [
        row
        for row in rows
        if row["event_kind"] == "STATE_TRANSITION"
        and row["to_state"] == "MIGRATING"
        and row["actual_epoch"] == 1
    ]
    assert len(migrating) == 2
    intent = cast(
        Any,
        SimpleNamespace(
            operation_id=TARGET_OPERATION,
            from_epoch=0,
            to_release_hash=TARGET_RELEASE,
            approval=SimpleNamespace(approval_id=TARGET_APPROVAL),
            evidence_sha256=lambda: TARGET_EVIDENCE,
        ),
    )

    stage._verify_intent_event(cast(list[Mapping[str, Any]], rows), gate, intent)

    rows[-1]["evidence_sha256"] = TARGET_REBIND_LOG
    with pytest.raises(ValueError, match="durable registration"):
        stage._verify_intent_event(cast(list[Mapping[str, Any]], rows), gate, intent)


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"result": "REJECTED"}, "discontinuous"),
        ({"to_state": "OPEN"}, "discontinuous"),
        ({"from_state": "OPEN"}, "discontinuous"),
        ({"expected_epoch": 1}, "discontinuous"),
        ({"actual_epoch": 1}, "discontinuous"),
        ({"release_hash": TARGET_RELEASE}, "discontinuous"),
        ({"authorization_id": TARGET_AUTHORIZATION}, "discontinuous"),
        ({"evidence_sha256": None}, "discontinuous"),
        ({"evidence_sha256": "A" * 64}, "discontinuous"),
        ({"log_sha256": None}, "discontinuous"),
        ({"log_sha256": "short"}, "discontinuous"),
    ],
)
def test_restore_rebind_rejects_incomplete_or_unauthorized_boundaries(
    monkeypatch: pytest.MonkeyPatch, change: dict[str, Any], error: str
) -> None:
    gate, rows = _history("open_none")
    monkeypatch.setattr(observer, "read_gate", Mock(return_value=gate))
    rebind = [row for row in rows if row["event_kind"] == "RESTORE_REBIND"][0]
    rebind.update(change)

    with pytest.raises(ValueError, match=error):
        _read(rows, gate)


def test_restore_rebind_cannot_replace_the_install(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate, rows = _history("open_none")
    monkeypatch.setattr(observer, "read_gate", Mock(return_value=gate))
    rebind = rows[10]
    orphan = [rebind]
    orphan[0] = {**rebind, "event_seq": 1, "prev_event_hash": None}

    with pytest.raises(ValueError, match="discontinuous"):
        _read(orphan, gate)


@pytest.mark.parametrize("reuse", ["source", "duplicate"])
def test_restore_rebind_rejects_a_reused_resource_incarnation(
    monkeypatch: pytest.MonkeyPatch, reuse: str
) -> None:
    gate, rows = _history("open_none")
    monkeypatch.setattr(observer, "read_gate", Mock(return_value=gate))
    rebind = [row for row in rows if row["event_kind"] == "RESTORE_REBIND"][0]
    if reuse == "source":
        rebind["resource_key"] = SOURCE_INCARNATION
    else:
        duplicate = dict(rebind)
        duplicate.update(
            event_seq=len(rows) + 1,
            prev_event_hash=rows[-1]["event_hash"],
            event_hash="9" * 64,
        )
        rows.append(duplicate)
        gate = gate.model_copy(
            update={"epoch": 0, "state": "CLOSED", "operation_id": TARGET_OPERATION}
        )
        monkeypatch.setattr(observer, "read_gate", Mock(return_value=gate))

    with pytest.raises(ValueError, match="discontinuous"):
        _read(rows, gate)


@pytest.mark.parametrize(
    ("index", "change", "error"),
    [
        (11, {"verified_hash": False}, "hash-chain"),
        (11, {"event_seq": 1}, "hash-chain"),
        (10, {"prev_event_hash": "0" * 64}, "hash-chain"),
        (12, {"resource_key": SOURCE_INCARNATION}, "hash-chain"),
        (11, {"resource_key": ""}, "hash-chain"),
        (11, {"gate_contract": "t18.personal-maintenance@1"}, "hash-chain"),
    ],
)
def test_history_rejects_chain_prefix_and_generation_breaks(
    monkeypatch: pytest.MonkeyPatch, index: int, change: dict[str, Any], error: str
) -> None:
    gate, rows = _history("open_clean")
    monkeypatch.setattr(observer, "read_gate", Mock(return_value=gate))
    rows[index].update(change)

    with pytest.raises(ValueError, match=error):
        _read(rows, gate)


def test_history_rejects_an_unpaired_resource_switch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate, rows = _history("open_clean")
    monkeypatch.setattr(observer, "read_gate", Mock(return_value=gate))
    del rows[10]
    for offset, row in enumerate(rows[10:], start=11):
        row["event_seq"] = offset

    with pytest.raises(ValueError, match="hash-chain"):
        _read(rows, gate)


def test_history_rejects_a_gate_from_another_generation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate, rows = _history("open_clean")
    other = gate.model_copy(update={"resource": _source_resource()})
    monkeypatch.setattr(observer, "read_gate", Mock(return_value=other))

    with pytest.raises(ValueError, match="different resource"):
        _read(rows, gate)


def test_observer_never_writes_or_mutates(monkeypatch: pytest.MonkeyPatch) -> None:
    gate, rows = _history("open_clean")
    harness = _ObserverHarness(monkeypatch, gate, rows)

    observer.observe_maintenance_session(
        harness.connection,
        resource=_target_resource(),
        nonce=TARGET_SESSION_NONCE,
        windows_group_ended=harness.group_ended,
    )

    assert harness.statements[0] == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
    assert all(statement.startswith(("SELECT", "SET")) for statement in harness.statements)


# --------------------------------------------------------------------------
# Group 3: pairing contract models.
# --------------------------------------------------------------------------


def _coverage() -> PersonalGenerationPairingCoverage:
    return PersonalGenerationPairingCoverage(
        scope="CONTROLLED_TARGET_GENERATION_PAIRING",
        prior_history_preserved="IMMUTABLE_PREFIX_AND_CONTINUOUS_HASH_CHAIN",
        new_generation_gate="CLOSED_EPOCH_ZERO_SESSION_NONE",
        appended_state_machine="VERIFIED_RESTORE_REBIND_BOUNDARY",
        target_verification_bound=True,
        restore_intent_bound=True,
        next_allocation="NOT_VERIFIED_NO_NEXTVAL",
        release_or_open="NOT_AUTHORIZED",
        p3="NOT_RUN",
    )


def _pairing_receipt(**overrides: Any) -> PersonalGenerationPairingReceipt:
    values: dict[str, Any] = {
        "pairing_version": PERSONAL_GENERATION_PAIRING_VERSION,
        "schema_revision": "0025_learning_review",
        "restore_operation_id": str(uuid4()),
        "source_resource_incarnation": SOURCE_INCARNATION,
        "target_resource_incarnation": TARGET_INCARNATION,
        "target_database_oid": TARGET_OID,
        "target_cluster_system_identifier": TARGET_SYSTEM_IDENTIFIER,
        "source_manifest_sha256": "1" * 64,
        "verification_receipt_sha256": "2" * 64,
        "restore_intent_sha256": "3" * 64,
        "source_event_count": 2,
        "source_tail_event_seq": 2,
        "source_tail_event_hash": "4" * 64,
        "rebind_event_seq": 3,
        "rebind_event_hash": "5" * 64,
        "target_gate_state": "CLOSED",
        "target_gate_epoch": 0,
        "target_runtime_session_state": "NONE",
        "rebind_sql_sha256": "6" * 64,
        "verified_principal": SID,
        "coverage": _coverage(),
        "pairing_sha256": "0" * 64,
    }
    values.update(overrides)
    draft = PersonalGenerationPairingReceipt.model_construct(**values)
    values["pairing_sha256"] = document_digest(draft, exclude="pairing_sha256")
    return PersonalGenerationPairingReceipt.model_validate(values)


@pytest.mark.parametrize("revision", ["0025_learning_review", "0026_scheduler"])
def test_pairing_receipt_validates_and_carries_its_own_digest(revision: str) -> None:
    receipt = _pairing_receipt(schema_revision=revision)

    assert receipt.schema_revision == revision
    assert receipt.pairing_sha256 == document_digest(receipt, exclude="pairing_sha256")
    assert (
        PersonalGenerationPairingReceipt.model_validate(receipt.model_dump(mode="json")) == receipt
    )
    assert receipt.coverage == _coverage()


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"target_resource_incarnation": SOURCE_INCARNATION}, "must differ"),
        ({"rebind_event_seq": 2}, "strictly follow the retained source tail"),
        ({"source_tail_event_seq": 1}, "cannot be smaller than source event count"),
        ({"rebind_event_hash": "4" * 64}, "must differ from the retained source tail"),
        ({"target_cluster_system_identifier": "not-a-number"}, "system identifier is invalid"),
        ({"verified_principal": "t18p_operator"}, "must be a Windows SID"),
        ({"pairing_sha256": "7" * 64}, "self-digest does not match"),
        ({"target_gate_state": "OPEN"}, "Input should be"),
        ({"target_gate_epoch": 1}, "Input should be"),
        ({"target_runtime_session_state": "CLEAN"}, "Input should be"),
    ],
)
def test_pairing_receipt_rejects_incoherent_or_tampered_content(
    change: dict[str, Any], error: str
) -> None:
    payload = {**_pairing_receipt().model_dump(mode="python"), **change}

    with pytest.raises(ValidationError, match=error):
        PersonalGenerationPairingReceipt.model_validate(payload)


def test_pairing_receipt_rejects_an_extra_field() -> None:
    payload = _pairing_receipt().model_dump(mode="python")
    payload["extra_claim"] = True

    with pytest.raises(ValidationError, match="Extra inputs"):
        PersonalGenerationPairingReceipt.model_validate(payload)


def test_pairing_coverage_is_exact_and_closed() -> None:
    coverage = _coverage()

    assert coverage.model_dump()["release_or_open"] == "NOT_AUTHORIZED"
    assert coverage.model_dump()["p3"] == "NOT_RUN"
    payload = coverage.model_dump(mode="python")
    with pytest.raises(ValidationError, match="Input should be"):
        PersonalGenerationPairingCoverage.model_validate(
            {**payload, "next_allocation": "NEXTVAL_ALLOCATED"}
        )
    with pytest.raises(ValidationError, match="Extra inputs"):
        PersonalGenerationPairingCoverage.model_validate({**payload, "extra": True})


# --------------------------------------------------------------------------
# Group 4 and 5 fixtures: target pairing inputs and the offline target double.
# --------------------------------------------------------------------------


PAIRING_TARGET_OID = 43210
PAIRING_TARGET_SYSTEM_IDENTIFIER = "543210"


def _pairing_target(nonce: str) -> ResourceIdentity:
    return ResourceIdentity(
        environment="TEST",
        incarnation=nonce,
        database=DatabaseIdentity(
            name="ai_investment_test", oid=PAIRING_TARGET_OID, app_role="ts_test"
        ),
        cluster=ClusterIdentity(
            system_identifier=PAIRING_TARGET_SYSTEM_IDENTIFIER,
            data_directory=contracts_module.PERSONAL_TARGET_PGDATA.as_posix(),
            host="127.0.0.1",
            port=63372,
        ),
        cas=CASIdentity(
            root=contracts_module.PERSONAL_TARGET_CAS_ROOT.as_posix(),
            file_identity="100:9",
            nonce=str(uuid4()),
        ),
    )


def _verification_receipt(
    manifest: Any, target: ResourceIdentity
) -> PersonalTargetVerificationReceipt:
    revision = manifest.source.revision
    coverage = PersonalTargetVerificationCoverage(
        scope="CLOSED_TARGET_FIVE_COMPONENT_READBACK",
        source_set_completed=True,
        structure_and_sequences="EXACT_V2_PARAMETERS_OWNERSHIP_AND_STATE",
        permissions="EXACT_OBJECT_ACLS_RAW",
        stable_content="EXACT_NON_GATE_TABLES",
        retained_maintenance_history="EXACT_PREFIX_AND_HASH_CHAIN",
        owner_closure="EXACT_BOUNDED_OWNER_SEGMENTS",
        cluster_roles_and_memberships="NOT_COVERED_SEPARATE_ROLE_CHECK",
        next_allocation="NOT_VERIFIED_NO_NEXTVAL",
        new_generation_state_machine="NOT_VERIFIED",
        full_authority_directory="NOT_COVERED",
        p3="NOT_RUN",
    )
    values: dict[str, Any] = {
        "verification_version": "t18p.target-verification@1",
        "schema_revision": revision,
        "set_id": manifest.set_id,
        "run_id": manifest.run_id,
        "source_manifest_sha256": manifest.manifest_sha256,
        "source_manifest_file_sha256": "9" * 64,
        "source_completion_sha256": "8" * 64,
        "source_resource_incarnation": manifest.source.resource.incarnation,
        "target_resource_incarnation": target.incarnation,
        "target_database_oid": target.database.oid,
        "target_cluster_system_identifier": target.cluster.system_identifier,
        "structure_sequence": _unified._structure(manifest, target, revision),
        "permissions": _unified._permissions(manifest, target, revision),
        "stable_content": _unified._stable_content(manifest, target, revision),
        "maintenance_history": _unified._maintenance_history(manifest, target, revision),
        "owner_closure": _unified._owner_closure(manifest, target, revision),
        "coverage": coverage,
        "verification_sha256": "0" * 64,
    }
    draft = PersonalTargetVerificationReceipt.model_construct(**values)
    values["verification_sha256"] = document_digest(draft, exclude="verification_sha256")
    return PersonalTargetVerificationReceipt.model_validate(values)


@pytest.fixture()
def pairing_fixture(
    tmp_path: Path,
) -> tuple[Any, ResourceIdentity, PersonalTargetVerificationReceipt, PersonalTargetCreationIntent]:
    _, manifest = _readback._build_set(tmp_path, "0025_learning_review")
    target = _pairing_target(str(uuid4()))
    receipt = _verification_receipt(manifest, target)
    intent = new_personal_target_intent(
        manifest.source,
        manifest.manifest_sha256,
        nonce=target.incarnation,
        created_at=manifest.created_at,
        code_sha="a" * 40,
    )
    return manifest, target, receipt, intent


def _pairing_rows(
    receipt: PersonalTargetVerificationReceipt,
    intent: PersonalTargetCreationIntent,
    operation_id: str,
    source: ResourceIdentity,
    target: ResourceIdentity,
) -> list[dict[str, Any]]:
    source_events = _Events(
        source.incarnation,
        oid=source.database.oid,
        system_identifier=source.cluster.system_identifier,
    )
    source_events.add(
        "INSTALL",
        from_state=None,
        to_state="CLOSED",
        expected_epoch=0,
        actual_epoch=0,
        operation=str(uuid4()),
    )
    source_events.add(
        "REJECTION",
        from_state="CLOSED",
        to_state="CLOSED",
        expected_epoch=0,
        actual_epoch=0,
        operation=SOURCE_OPERATION,
        result="REJECTED",
    )
    readback = receipt.maintenance_history
    assert source_events.rows[-1]["event_seq"] == readback.original_last_event_seq
    source_events.rows[-1]["event_hash"] = readback.original_tail_event_hash
    target_events = _Events(
        target.incarnation,
        oid=target.database.oid,
        system_identifier=target.cluster.system_identifier,
        rows=source_events.rows,
    )
    target_events.prev = readback.original_tail_event_hash
    target_events.add(
        "RESTORE_REBIND",
        from_state="CLOSED",
        to_state="CLOSED",
        expected_epoch=0,
        actual_epoch=0,
        operation=operation_id,
        evidence=receipt.verification_sha256,
        log_hash=intent.intent_sha256,
        actor=SID,
    )
    return target_events.rows


def _pairing_gate(
    target: ResourceIdentity,
    receipt: PersonalTargetVerificationReceipt,
    operation_id: str,
    *,
    session: RuntimeSession | None = None,
) -> GateSnapshot:
    return GateSnapshot(
        gate_contract=CONTRACT,
        state="CLOSED",
        epoch=0,
        resource=target,
        operation_id=operation_id,
        from_release_hash=None,
        to_release_hash=None,
        last_verified_hash=receipt.verification_sha256,
        runtime_session=session
        or RuntimeSession(
            nonce=None,
            root_process_identity=None,
            backend_identity=None,
            start_epoch=None,
            state="NONE",
            outcome=None,
            verification_hash=None,
        ),
    )


class _PairingHarness:
    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        rows: Sequence[Mapping[str, Any]],
        gate: GateSnapshot,
        transaction: tuple[str, str] = ("on", "repeatable read"),
        transaction_drift_at: int | None = None,
        identity_drift_at: int | None = None,
        history_error: ValueError | None = None,
        history_override: tuple[GateSnapshot, Sequence[Mapping[str, Any]]] | None = None,
    ) -> None:
        self.gate = gate
        self.rows = rows
        self.transaction = transaction
        self.transaction_drift_at = transaction_drift_at
        self.identity_drift_at = identity_drift_at
        self.history_error = history_error
        self.history_override = history_override
        self.driver_calls: list[bool] = []
        self.transaction_calls = 0
        self.identity_calls = 0
        self.history_calls = 0
        self.initial_transaction = LearningOwnerTransactionIdentity(
            backend_pid=42,
            virtual_transaction="3/27",
            current_role="ts_target_read",
            session_role="ts_target_read",
        )
        self.initial_identity: dict[str, Any] = {
            "database": "ai_investment_test",
            "database_oid": gate.resource.database.oid,
            "role": "ts_target_read",
            "system_identifier": gate.resource.cluster.system_identifier,
            "data_directory": gate.resource.cluster.data_directory,
            "host": "127.0.0.1",
            "port": 63372,
            "server_version_num": 180000,
        }
        self.connection = MagicMock()
        self.connection.execute.return_value = Mock()
        monkeypatch.setattr(recovery_module, "_owner_mode_driver", self.driver)
        monkeypatch.setattr(recovery_module, "_personal_target_transaction", self.settings)
        monkeypatch.setattr(
            recovery_module, "_owner_capture_transaction_identity", self.transaction_identity
        )
        monkeypatch.setattr(recovery_module, "_personal_target_identity", self.identity)
        monkeypatch.setattr(recovery_module, "_read_history", self.read_history)
        monkeypatch.setattr(observer, "read_gate", Mock(return_value=gate))

    def driver(self, connection: Any) -> Any:
        self.driver_calls.append(True)
        return object()

    def settings(self, driver: Any) -> tuple[str, str]:
        return self.transaction

    def transaction_identity(
        self, connection: Any, driver: Any
    ) -> LearningOwnerTransactionIdentity:
        self.transaction_calls += 1
        if (
            self.transaction_drift_at is not None
            and self.transaction_calls >= self.transaction_drift_at
        ):
            return LearningOwnerTransactionIdentity(
                backend_pid=42,
                virtual_transaction="3/99",
                current_role="ts_target_read",
                session_role="ts_target_read",
            )
        return self.initial_transaction

    def identity(
        self,
        driver: Any,
        *,
        expected: ResourceIdentity,
        expected_role: str,
        expected_database_oid: int,
    ) -> dict[str, Any]:
        self.identity_calls += 1
        if self.identity_drift_at is not None and self.identity_calls >= self.identity_drift_at:
            return {**self.initial_identity, "system_identifier": "99999"}
        return dict(self.initial_identity)

    def read_history(self, connection: Any, resource: ResourceIdentity) -> tuple[Any, Any]:
        self.history_calls += 1
        if self.history_error is not None:
            raise self.history_error
        if self.history_override is not None:
            return self.history_override
        return observer._read_history(cast(Connection, _RowsConnection(self.rows)), resource)


def _verify_paired(
    harness: _PairingHarness,
    *,
    receipt: PersonalTargetVerificationReceipt,
    intent: PersonalTargetCreationIntent,
    source: ResourceIdentity,
    target: ResourceIdentity,
    operation_id: str,
    expected_role: str = "ts_target_read",
    expected_oid: int | None = None,
    expected_sql_sha256: str = REBIND_SQL_SHA256,
    principal: str = SID,
) -> PersonalGenerationPairingReceipt:
    return recovery_module._verify_paired_personal_target_generation(
        cast(Connection, harness.connection),
        verification_receipt=receipt,
        restore_intent=intent,
        source_resource=source,
        target_resource=target,
        restore_operation_id=operation_id,
        expected_target_role=expected_role,
        expected_target_database_oid=target.database.oid if expected_oid is None else expected_oid,
        expected_rebind_sql_sha256=expected_sql_sha256,
        verified_principal=principal,
    )


def test_paired_target_verification_returns_a_self_digested_receipt(
    monkeypatch: pytest.MonkeyPatch,
    pairing_fixture: tuple[
        Any, ResourceIdentity, PersonalTargetVerificationReceipt, PersonalTargetCreationIntent
    ],
) -> None:
    manifest, target, receipt, intent = pairing_fixture
    operation_id = str(uuid4())
    rows = _pairing_rows(receipt, intent, operation_id, manifest.source.resource, target)
    gate = _pairing_gate(target, receipt, operation_id)
    harness = _PairingHarness(monkeypatch, rows=rows, gate=gate)

    observed = _verify_paired(
        harness,
        receipt=receipt,
        intent=intent,
        source=manifest.source.resource,
        target=target,
        operation_id=operation_id,
    )

    assert harness.driver_calls == [True]
    assert harness.history_calls == 1
    assert harness.transaction_calls == 2
    assert harness.identity_calls == 2
    assert harness.connection.execute.call_args_list[0].args[0].text == "SET LOCAL TIME ZONE 'UTC'"
    assert observed.pairing_version == PERSONAL_GENERATION_PAIRING_VERSION
    assert observed.schema_revision == receipt.schema_revision
    assert observed.restore_operation_id == operation_id
    assert observed.source_resource_incarnation == manifest.source.resource.incarnation
    assert observed.target_resource_incarnation == target.incarnation
    assert observed.target_database_oid == target.database.oid
    assert observed.target_cluster_system_identifier == target.cluster.system_identifier
    assert observed.source_manifest_sha256 == manifest.manifest_sha256
    assert observed.verification_receipt_sha256 == receipt.verification_sha256
    assert observed.restore_intent_sha256 == intent.intent_sha256
    assert observed.source_event_count == receipt.maintenance_history.source_event_count == 2
    assert observed.source_tail_event_seq == 2
    assert observed.source_tail_event_hash == "e" * 64
    assert observed.rebind_event_seq == 3
    assert observed.rebind_event_hash == rows[-1]["event_hash"]
    assert observed.target_gate_state == "CLOSED"
    assert observed.target_gate_epoch == 0
    assert observed.target_runtime_session_state == "NONE"
    assert observed.rebind_sql_sha256 == REBIND_SQL_SHA256
    assert observed.verified_principal == SID
    assert observed.coverage == _coverage()
    assert observed.pairing_sha256 == document_digest(observed, exclude="pairing_sha256")


def test_paired_target_verification_rejects_a_non_receipt_before_target_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = _pairing_target(str(uuid4()))
    harness = _PairingHarness(
        monkeypatch,
        rows=[],
        gate=_pairing_gate(
            target, cast(Any, SimpleNamespace(verification_sha256="0" * 64)), str(uuid4())
        ),
    )

    with pytest.raises(ContractError, match="PersonalTargetVerificationReceipt is required"):
        recovery_module._verify_paired_personal_target_generation(
            cast(Connection, harness.connection),
            verification_receipt=cast(Any, object()),
            restore_intent=cast(Any, object()),
            source_resource=_source_resource(),
            target_resource=target,
            restore_operation_id=str(uuid4()),
            expected_target_role="ts_target_read",
            expected_target_database_oid=target.database.oid,
            expected_rebind_sql_sha256=REBIND_SQL_SHA256,
            verified_principal=SID,
        )

    assert harness.driver_calls == []
    assert harness.history_calls == 0


def test_paired_target_verification_rejects_a_tampered_receipt_before_target_access(
    monkeypatch: pytest.MonkeyPatch,
    pairing_fixture: tuple[
        Any, ResourceIdentity, PersonalTargetVerificationReceipt, PersonalTargetCreationIntent
    ],
) -> None:
    manifest, target, receipt, intent = pairing_fixture
    operation_id = str(uuid4())
    harness = _PairingHarness(
        monkeypatch,
        rows=_pairing_rows(receipt, intent, operation_id, manifest.source.resource, target),
        gate=_pairing_gate(target, receipt, operation_id),
    )
    tampered = receipt.model_copy(update={"verification_sha256": "0" * 64})

    with pytest.raises(IntegrityFailure, match="verification receipt failed validation"):
        _verify_paired(
            harness,
            receipt=tampered,
            intent=intent,
            source=manifest.source.resource,
            target=target,
            operation_id=operation_id,
        )

    assert harness.driver_calls == []
    assert harness.history_calls == 0


def test_paired_target_verification_rejects_an_invalid_or_tampered_intent(
    monkeypatch: pytest.MonkeyPatch,
    pairing_fixture: tuple[
        Any, ResourceIdentity, PersonalTargetVerificationReceipt, PersonalTargetCreationIntent
    ],
) -> None:
    manifest, target, receipt, intent = pairing_fixture
    operation_id = str(uuid4())
    harness = _PairingHarness(
        monkeypatch,
        rows=_pairing_rows(receipt, intent, operation_id, manifest.source.resource, target),
        gate=_pairing_gate(target, receipt, operation_id),
    )

    with pytest.raises(ContractError, match="PersonalTargetCreationIntent is required"):
        _verify_paired(
            harness,
            receipt=receipt,
            intent=cast(Any, object()),
            source=manifest.source.resource,
            target=target,
            operation_id=operation_id,
        )
    with pytest.raises(IntegrityFailure, match="restore intent failed validation"):
        _verify_paired(
            harness,
            receipt=receipt,
            intent=intent.model_copy(update={"code_sha": "zz"}),
            source=manifest.source.resource,
            target=target,
            operation_id=operation_id,
        )
    with pytest.raises(IntegrityFailure, match="restore intent self-digest mismatch"):
        _verify_paired(
            harness,
            receipt=receipt,
            intent=intent.model_copy(update={"intent_sha256": "0" * 64}),
            source=manifest.source.resource,
            target=target,
            operation_id=operation_id,
        )

    assert harness.driver_calls == []
    assert harness.history_calls == 0


def test_paired_target_verification_rejects_overlapping_resources_before_target_access(
    monkeypatch: pytest.MonkeyPatch,
    pairing_fixture: tuple[
        Any, ResourceIdentity, PersonalTargetVerificationReceipt, PersonalTargetCreationIntent
    ],
) -> None:
    manifest, target, receipt, intent = pairing_fixture
    operation_id = str(uuid4())
    harness = _PairingHarness(
        monkeypatch,
        rows=_pairing_rows(receipt, intent, operation_id, manifest.source.resource, target),
        gate=_pairing_gate(target, receipt, operation_id),
    )
    same_cluster = target.model_copy(
        update={
            "cluster": target.cluster.model_copy(
                update={"system_identifier": manifest.source.resource.cluster.system_identifier}
            )
        }
    )

    with pytest.raises(ContractError, match="cluster identity equals the source"):
        _verify_paired(
            harness,
            receipt=receipt,
            intent=intent,
            source=manifest.source.resource,
            target=same_cluster,
            operation_id=operation_id,
        )

    assert harness.driver_calls == []
    assert harness.history_calls == 0


def test_paired_target_verification_rejects_a_mismatched_receipt(
    monkeypatch: pytest.MonkeyPatch,
    pairing_fixture: tuple[
        Any, ResourceIdentity, PersonalTargetVerificationReceipt, PersonalTargetCreationIntent
    ],
) -> None:
    manifest, target, receipt, intent = pairing_fixture
    operation_id = str(uuid4())
    harness = _PairingHarness(
        monkeypatch,
        rows=_pairing_rows(receipt, intent, operation_id, manifest.source.resource, target),
        gate=_pairing_gate(target, receipt, operation_id),
    )
    other_target = _pairing_target(str(uuid4()))
    other_receipt = _verification_receipt(manifest, other_target)

    with pytest.raises(IntegrityFailure, match="does not match the pinned source and target"):
        _verify_paired(
            harness,
            receipt=other_receipt,
            intent=intent,
            source=manifest.source.resource,
            target=target,
            operation_id=operation_id,
        )

    assert harness.driver_calls == []


@pytest.mark.parametrize(
    ("kwargs", "error"),
    [
        ({"operation_id": "not-a-uuid"}, "restore operation_id UUID"),
        ({"expected_role": "ts_test"}, "application writer role"),
        ({"expected_role": "t18p_session"}, "application writer role"),
        ({"expected_oid": 999}, "target database oid must match"),
        ({"principal": "t18p_operator"}, "verified principal must be a Windows SID"),
        ({"expected_sql_sha256": "0" * 64}, "does not match the trusted pin"),
        ({"expected_sql_sha256": "not-a-digest"}, "rebind SQL digest is invalid"),
    ],
)
def test_paired_target_verification_rejects_invalid_preconditions_before_target_access(
    monkeypatch: pytest.MonkeyPatch,
    pairing_fixture: tuple[
        Any, ResourceIdentity, PersonalTargetVerificationReceipt, PersonalTargetCreationIntent
    ],
    kwargs: dict[str, Any],
    error: str,
) -> None:
    manifest, target, receipt, intent = pairing_fixture
    operation_id = str(uuid4())
    harness = _PairingHarness(
        monkeypatch,
        rows=_pairing_rows(receipt, intent, operation_id, manifest.source.resource, target),
        gate=_pairing_gate(target, receipt, operation_id),
    )
    expected = ContractError if "trusted pin" not in error else IntegrityFailure

    with pytest.raises(expected, match=error):
        _verify_paired(
            harness,
            receipt=receipt,
            intent=intent,
            source=manifest.source.resource,
            target=target,
            operation_id=kwargs.get("operation_id", operation_id),
            expected_role=kwargs.get("expected_role", "ts_target_read"),
            expected_oid=kwargs.get("expected_oid"),
            expected_sql_sha256=kwargs.get("expected_sql_sha256", REBIND_SQL_SHA256),
            principal=kwargs.get("principal", SID),
        )

    assert harness.driver_calls == []
    assert harness.history_calls == 0


@pytest.mark.parametrize(
    "transaction",
    [("on", "read committed"), ("off", "repeatable read"), ("off", "serializable")],
)
def test_paired_target_verification_requires_repeatable_read_read_only(
    monkeypatch: pytest.MonkeyPatch,
    pairing_fixture: tuple[
        Any, ResourceIdentity, PersonalTargetVerificationReceipt, PersonalTargetCreationIntent
    ],
    transaction: tuple[str, str],
) -> None:
    manifest, target, receipt, intent = pairing_fixture
    operation_id = str(uuid4())
    harness = _PairingHarness(
        monkeypatch,
        rows=_pairing_rows(receipt, intent, operation_id, manifest.source.resource, target),
        gate=_pairing_gate(target, receipt, operation_id),
        transaction=transaction,
    )

    with pytest.raises(ContractError, match="repeatable-read read-only target transaction"):
        _verify_paired(
            harness,
            receipt=receipt,
            intent=intent,
            source=manifest.source.resource,
            target=target,
            operation_id=operation_id,
        )

    assert harness.history_calls == 0


def test_paired_target_verification_wraps_a_history_failure(
    monkeypatch: pytest.MonkeyPatch,
    pairing_fixture: tuple[
        Any, ResourceIdentity, PersonalTargetVerificationReceipt, PersonalTargetCreationIntent
    ],
) -> None:
    manifest, target, receipt, intent = pairing_fixture
    operation_id = str(uuid4())
    harness = _PairingHarness(
        monkeypatch,
        rows=[],
        gate=_pairing_gate(target, receipt, operation_id),
        history_error=ValueError("synthetic chain break"),
    )

    with pytest.raises(IntegrityFailure, match="paired target maintenance history failed"):
        _verify_paired(
            harness,
            receipt=receipt,
            intent=intent,
            source=manifest.source.resource,
            target=target,
            operation_id=operation_id,
        )


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"state": "OPEN"}, "CLOSED epoch 0 state"),
        ({"epoch": 1}, "CLOSED epoch 0 state"),
        ({"operation_id": UNRELATED}, "CLOSED epoch 0 state"),
        ({"last_verified_hash": "0" * 64}, "CLOSED epoch 0 state"),
        ({"runtime_session": "CLEAN"}, "CLOSED epoch 0 state"),
        ({"to_release_hash": TARGET_RELEASE}, "CLOSED epoch 0 state"),
    ],
)
def test_paired_target_verification_rejects_a_gate_that_moved(
    monkeypatch: pytest.MonkeyPatch,
    pairing_fixture: tuple[
        Any, ResourceIdentity, PersonalTargetVerificationReceipt, PersonalTargetCreationIntent
    ],
    change: dict[str, Any],
    error: str,
) -> None:
    manifest, target, receipt, intent = pairing_fixture
    operation_id = str(uuid4())
    rows = _pairing_rows(receipt, intent, operation_id, manifest.source.resource, target)
    gate = _pairing_gate(target, receipt, operation_id)
    if change.get("runtime_session") == "CLEAN":
        altered = gate.model_copy(
            update={
                "runtime_session": RuntimeSession(
                    nonce=TARGET_SESSION_NONCE,
                    root_process_identity=_root(),
                    backend_identity=_backend(
                        target.database.oid, target.cluster.system_identifier
                    ),
                    start_epoch=0,
                    state="CLEAN",
                    outcome="COMPLETED",
                    verification_hash=None,
                )
            }
        )
    else:
        altered = gate.model_copy(update=change)
    harness = _PairingHarness(
        monkeypatch,
        rows=rows,
        gate=gate,
        history_override=(altered, rows),
    )

    with pytest.raises(IntegrityFailure, match=error):
        _verify_paired(
            harness,
            receipt=receipt,
            intent=intent,
            source=manifest.source.resource,
            target=target,
            operation_id=operation_id,
        )


def test_paired_target_verification_requires_exactly_one_appended_rebind(
    monkeypatch: pytest.MonkeyPatch,
    pairing_fixture: tuple[
        Any, ResourceIdentity, PersonalTargetVerificationReceipt, PersonalTargetCreationIntent
    ],
) -> None:
    manifest, target, receipt, intent = pairing_fixture
    operation_id = str(uuid4())
    rows = _pairing_rows(receipt, intent, operation_id, manifest.source.resource, target)
    gate = _pairing_gate(target, receipt, operation_id)
    harness = _PairingHarness(
        monkeypatch,
        rows=rows,
        gate=gate,
        history_override=(gate, rows[:-1]),
    )

    with pytest.raises(IntegrityFailure, match="exactly the retained prefix plus one"):
        _verify_paired(
            harness,
            receipt=receipt,
            intent=intent,
            source=manifest.source.resource,
            target=target,
            operation_id=operation_id,
        )


def test_paired_target_verification_rejects_a_non_source_prefix(
    monkeypatch: pytest.MonkeyPatch,
    pairing_fixture: tuple[
        Any, ResourceIdentity, PersonalTargetVerificationReceipt, PersonalTargetCreationIntent
    ],
) -> None:
    manifest, target, receipt, intent = pairing_fixture
    operation_id = str(uuid4())
    rows = _pairing_rows(receipt, intent, operation_id, manifest.source.resource, target)
    for row in rows[:2]:
        row["resource_key"] = UNRELATED
    gate = _pairing_gate(target, receipt, operation_id)
    harness = _PairingHarness(monkeypatch, rows=rows, gate=gate)

    with pytest.raises(IntegrityFailure, match="non-source incarnation"):
        _verify_paired(
            harness,
            receipt=receipt,
            intent=intent,
            source=manifest.source.resource,
            target=target,
            operation_id=operation_id,
        )


def test_paired_target_verification_rejects_a_prefix_that_does_not_match_the_receipt(
    monkeypatch: pytest.MonkeyPatch,
    pairing_fixture: tuple[
        Any, ResourceIdentity, PersonalTargetVerificationReceipt, PersonalTargetCreationIntent
    ],
) -> None:
    manifest, target, receipt, intent = pairing_fixture
    operation_id = str(uuid4())
    rows = _pairing_rows(receipt, intent, operation_id, manifest.source.resource, target)
    gate = _pairing_gate(target, receipt, operation_id)
    harness = _PairingHarness(monkeypatch, rows=rows, gate=gate)
    moved = [dict(row) for row in rows]
    for offset, row in enumerate(moved, start=5):
        row["event_seq"] = offset
    moved[-1]["prev_event_hash"] = moved[-2]["event_hash"]
    harness.rows = moved

    with pytest.raises(IntegrityFailure, match="does not match pre-pairing receipt"):
        _verify_paired(
            harness,
            receipt=receipt,
            intent=intent,
            source=manifest.source.resource,
            target=target,
            operation_id=operation_id,
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("event_kind", "STATE_TRANSITION"),
        ("prev_event_hash", "0" * 64),
        ("evidence_sha256", "0" * 64),
        ("log_sha256", "0" * 64),
        ("actor", "S-1-5-21-9999"),
        ("operation_key", UNRELATED),
        ("release_hash", TARGET_RELEASE),
        ("authorization_id", TARGET_AUTHORIZATION),
        ("to_state", "MIGRATING"),
        ("expected_epoch", 1),
        ("actual_epoch", 1),
        ("result", "REJECTED"),
    ],
)
def test_paired_target_verification_rejects_a_wrong_rebind_boundary(
    monkeypatch: pytest.MonkeyPatch,
    pairing_fixture: tuple[
        Any, ResourceIdentity, PersonalTargetVerificationReceipt, PersonalTargetCreationIntent
    ],
    field: str,
    value: object,
) -> None:
    manifest, target, receipt, intent = pairing_fixture
    operation_id = str(uuid4())
    rows = _pairing_rows(receipt, intent, operation_id, manifest.source.resource, target)
    rows[-1][field] = value
    gate = _pairing_gate(target, receipt, operation_id)
    harness = _PairingHarness(monkeypatch, rows=rows, gate=gate, history_override=(gate, rows))

    with pytest.raises(IntegrityFailure, match="RESTORE_REBIND boundary event"):
        _verify_paired(
            harness,
            receipt=receipt,
            intent=intent,
            source=manifest.source.resource,
            target=target,
            operation_id=operation_id,
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("event_kind", "STATE_TRANSITION"),
        ("prev_event_hash", "0" * 64),
        ("operation_key", UNRELATED),
        ("release_hash", TARGET_RELEASE),
        ("authorization_id", TARGET_AUTHORIZATION),
        ("to_state", "MIGRATING"),
        ("result", "REJECTED"),
    ],
)
def test_paired_target_verification_history_guard_rejects_an_unpaired_rebind(
    monkeypatch: pytest.MonkeyPatch,
    pairing_fixture: tuple[
        Any, ResourceIdentity, PersonalTargetVerificationReceipt, PersonalTargetCreationIntent
    ],
    field: str,
    value: object,
) -> None:
    manifest, target, receipt, intent = pairing_fixture
    operation_id = str(uuid4())
    rows = _pairing_rows(receipt, intent, operation_id, manifest.source.resource, target)
    rows[-1][field] = value
    gate = _pairing_gate(target, receipt, operation_id)
    harness = _PairingHarness(monkeypatch, rows=rows, gate=gate)

    with pytest.raises(IntegrityFailure, match="paired target maintenance history failed"):
        _verify_paired(
            harness,
            receipt=receipt,
            intent=intent,
            source=manifest.source.resource,
            target=target,
            operation_id=operation_id,
        )


@pytest.mark.parametrize("drift", ["transaction", "identity"])
def test_paired_target_verification_rejects_post_hoc_drift(
    monkeypatch: pytest.MonkeyPatch,
    pairing_fixture: tuple[
        Any, ResourceIdentity, PersonalTargetVerificationReceipt, PersonalTargetCreationIntent
    ],
    drift: str,
) -> None:
    manifest, target, receipt, intent = pairing_fixture
    operation_id = str(uuid4())
    rows = _pairing_rows(receipt, intent, operation_id, manifest.source.resource, target)
    gate = _pairing_gate(target, receipt, operation_id)
    harness = _PairingHarness(
        monkeypatch,
        rows=rows,
        gate=gate,
        transaction_drift_at=2 if drift == "transaction" else None,
        identity_drift_at=2 if drift == "identity" else None,
    )
    error = (
        "transaction changed during verification"
        if drift == "transaction"
        else ("identity changed during verification")
    )

    with pytest.raises(IntegrityFailure, match=error):
        _verify_paired(
            harness,
            receipt=receipt,
            intent=intent,
            source=manifest.source.resource,
            target=target,
            operation_id=operation_id,
        )


# --------------------------------------------------------------------------
# Group 5: CLOSED wrapper nesting, unwinding and fail-closed behaviour.
# --------------------------------------------------------------------------


def _closed_snapshot(
    target: ResourceIdentity,
    *,
    state: str = "CLOSED",
    epoch: int = 0,
    session: RuntimeSession | None = None,
) -> GateSnapshot:
    return GateSnapshot(
        gate_contract=CONTRACT,
        state=cast(Any, state),
        epoch=epoch,
        resource=target,
        operation_id=str(uuid4()),
        from_release_hash=None,
        to_release_hash=None,
        last_verified_hash="5" * 64,
        runtime_session=session
        or RuntimeSession(
            nonce=None,
            root_process_identity=None,
            backend_identity=None,
            start_epoch=None,
            state="NONE",
            outcome=None,
            verification_hash=None,
        ),
    )


class _FakeConnection:
    def __init__(self, *, close_on_exit: bool = True) -> None:
        self.closed = False
        self.close_on_exit = close_on_exit


def _closed_args(
    *,
    target: ResourceIdentity,
    receipt: PersonalTargetVerificationReceipt,
    intent: PersonalTargetCreationIntent,
    source: ResourceIdentity,
    expected_sql_sha256: str = REBIND_SQL_SHA256,
) -> dict[str, Any]:
    return {
        "verification_receipt": receipt,
        "restore_intent": intent,
        "source_resource": source,
        "restore_operation_id": str(uuid4()),
        "expected_target_role": "ts_target_read",
        "expected_rebind_sql_sha256": expected_sql_sha256,
        "verified_principal": SID,
    }


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"state": "CLOSING"}, "admitted CLOSED epoch 0 NONE snapshot"),
        ({"epoch": 1}, "admitted CLOSED epoch 0 NONE snapshot"),
        (
            {
                "runtime_session": RuntimeSession(
                    nonce=TARGET_SESSION_NONCE,
                    root_process_identity=_root(),
                    backend_identity=_backend(PAIRING_TARGET_OID, PAIRING_TARGET_SYSTEM_IDENTIFIER),
                    start_epoch=0,
                    state="CLEAN",
                    outcome="COMPLETED",
                    verification_hash=None,
                )
            },
            "admitted CLOSED epoch 0 NONE snapshot",
        ),
    ],
)
def test_closed_pairing_wrapper_rejects_a_non_closed_snapshot_before_hold(
    monkeypatch: pytest.MonkeyPatch,
    pairing_fixture: tuple[
        Any, ResourceIdentity, PersonalTargetVerificationReceipt, PersonalTargetCreationIntent
    ],
    change: dict[str, Any],
    error: str,
) -> None:
    manifest, target, receipt, intent = pairing_fixture
    entered: list[str] = []

    @contextmanager
    def hold(*args: Any, **kwargs: Any) -> Iterator[None]:
        entered.append("hold")
        yield

    @contextmanager
    def reader() -> Iterator[Any]:
        entered.append("reader")
        yield _FakeConnection()

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", hold)
    expected = _closed_snapshot(target)
    expected = expected.model_copy(update=change)

    with pytest.raises(ContractError, match=error):
        recovery_module._verify_closed_paired_personal_target_generation(
            cast(Any, object()),
            cast(Any, object()),
            "d" * 64,
            expected,
            reader,
            **_closed_args(
                target=target,
                receipt=receipt,
                intent=intent,
                source=manifest.source.resource,
            ),
        )

    assert entered == []


def test_closed_pairing_wrapper_rejects_invalid_inputs_before_hold(
    monkeypatch: pytest.MonkeyPatch,
    pairing_fixture: tuple[
        Any, ResourceIdentity, PersonalTargetVerificationReceipt, PersonalTargetCreationIntent
    ],
) -> None:
    manifest, target, receipt, intent = pairing_fixture
    entered: list[str] = []

    @contextmanager
    def hold(*args: Any, **kwargs: Any) -> Iterator[None]:
        entered.append("hold")
        yield

    @contextmanager
    def reader() -> Iterator[Any]:
        entered.append("reader")
        yield _FakeConnection()

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", hold)
    snapshot = _closed_snapshot(target)
    args = _closed_args(
        target=target, receipt=receipt, intent=intent, source=manifest.source.resource
    )

    with pytest.raises(ContractError, match="target reader context manager"):
        recovery_module._verify_closed_paired_personal_target_generation(
            cast(Any, object()),
            cast(Any, object()),
            "d" * 64,
            snapshot,
            cast(Any, "not-callable"),
            **args,
        )

    same_cluster = target.model_copy(
        update={
            "cluster": target.cluster.model_copy(
                update={"system_identifier": manifest.source.resource.cluster.system_identifier}
            )
        }
    )
    with pytest.raises(ContractError, match="cluster identity equals the source"):
        recovery_module._verify_closed_paired_personal_target_generation(
            cast(Any, object()),
            cast(Any, object()),
            "d" * 64,
            _closed_snapshot(same_cluster),
            reader,
            **args,
        )

    with pytest.raises(IntegrityFailure, match="does not match the trusted pin"):
        recovery_module._verify_closed_paired_personal_target_generation(
            cast(Any, object()),
            cast(Any, object()),
            "d" * 64,
            snapshot,
            reader,
            **{**args, "expected_rebind_sql_sha256": "0" * 64},
        )

    assert entered == []


def test_closed_pairing_wrapper_nests_reader_strictly_inside_the_hold(
    monkeypatch: pytest.MonkeyPatch,
    pairing_fixture: tuple[
        Any, ResourceIdentity, PersonalTargetVerificationReceipt, PersonalTargetCreationIntent
    ],
) -> None:
    manifest, target, receipt, intent = pairing_fixture
    events: list[str] = []
    expected_receipt = cast(PersonalGenerationPairingReceipt, object())
    args = _closed_args(
        target=target, receipt=receipt, intent=intent, source=manifest.source.resource
    )
    snapshot = _closed_snapshot(target).model_copy(
        update={
            "operation_id": args["restore_operation_id"],
            "last_verified_hash": receipt.verification_sha256,
        }
    )

    @contextmanager
    def hold(*args: Any, **kwargs: Any) -> Iterator[None]:
        events.append("hold_enter")
        yield
        events.append("hold_exit")

    @contextmanager
    def reader() -> Iterator[Any]:
        events.append("reader_enter")
        connection = _FakeConnection()
        yield connection
        connection.closed = True
        events.append("reader_exit")

    def verify(connection: Any, **kwargs: Any) -> PersonalGenerationPairingReceipt:
        events.append("verify")
        assert kwargs["target_resource"] == target
        assert kwargs["expected_target_database_oid"] == target.database.oid
        assert kwargs["restore_intent"] is intent
        return expected_receipt

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", hold)
    monkeypatch.setattr(recovery_module, "_verify_paired_personal_target_generation", verify)

    observed = recovery_module._verify_closed_paired_personal_target_generation(
        cast(Any, object()),
        cast(Any, object()),
        "d" * 64,
        snapshot,
        reader,
        **args,
    )

    assert observed is expected_receipt
    assert events == ["hold_enter", "reader_enter", "verify", "reader_exit", "hold_exit"]


def test_closed_pairing_wrapper_rejects_mismatched_operation_or_verification_before_hold(
    monkeypatch: pytest.MonkeyPatch,
    pairing_fixture: tuple[
        Any, ResourceIdentity, PersonalTargetVerificationReceipt, PersonalTargetCreationIntent
    ],
) -> None:
    manifest, target, receipt, intent = pairing_fixture
    entered: list[str] = []

    @contextmanager
    def hold(*args: Any, **kwargs: Any) -> Iterator[None]:
        entered.append("hold")
        yield

    @contextmanager
    def reader() -> Iterator[Any]:
        entered.append("reader")
        yield _FakeConnection()

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", hold)
    args = _closed_args(
        target=target, receipt=receipt, intent=intent, source=manifest.source.resource
    )
    bad_snapshot = _closed_snapshot(target).model_copy(
        update={
            "operation_id": str(uuid4()),
            "last_verified_hash": receipt.verification_sha256,
        }
    )
    with pytest.raises(ContractError, match="pinned operation or verification"):
        recovery_module._verify_closed_paired_personal_target_generation(
            cast(Any, object()),
            cast(Any, object()),
            "d" * 64,
            bad_snapshot,
            reader,
            **args,
        )
    assert entered == []


def test_pairing_rejects_restore_intent_mismatched_to_source_or_receipt_with_zero_db_calls(
    monkeypatch: pytest.MonkeyPatch,
    pairing_fixture: tuple[
        Any, ResourceIdentity, PersonalTargetVerificationReceipt, PersonalTargetCreationIntent
    ],
) -> None:
    manifest, target, receipt, intent = pairing_fixture
    operation_id = str(uuid4())
    rows = _pairing_rows(receipt, intent, operation_id, manifest.source.resource, target)
    gate = _pairing_gate(target, receipt, operation_id)
    harness = _PairingHarness(monkeypatch, rows=rows, gate=gate)

    def _redigest_intent(updated: PersonalTargetCreationIntent) -> PersonalTargetCreationIntent:
        return updated.model_copy(
            update={"intent_sha256": document_digest(updated, exclude="intent_sha256")}
        )

    wrong_manifest_intent = _redigest_intent(
        intent.model_copy(update={"source_manifest_sha256": "f" * 64})
    )
    with pytest.raises(IntegrityFailure, match="restore intent does not match the pinned source"):
        _verify_paired(
            harness,
            receipt=receipt,
            intent=wrong_manifest_intent,
            source=manifest.source.resource,
            target=target,
            operation_id=operation_id,
        )

    wrong_revision_intent = _redigest_intent(
        intent.model_copy(
            update={
                "source": intent.source.model_copy(update={"revision": "0026_scheduler"}),
            }
        )
    )
    with pytest.raises(IntegrityFailure, match="restore intent does not match the pinned source"):
        _verify_paired(
            harness,
            receipt=receipt,
            intent=wrong_revision_intent,
            source=manifest.source.resource,
            target=target,
            operation_id=operation_id,
        )

    wrong_source_intent = _redigest_intent(
        intent.model_copy(
            update={
                "source": intent.source.model_copy(
                    update={
                        "resource": manifest.source.resource.model_copy(
                            update={"incarnation": str(uuid4())}
                        )
                    }
                )
            }
        )
    )
    with pytest.raises(IntegrityFailure, match="restore intent does not match the pinned source"):
        _verify_paired(
            harness,
            receipt=receipt,
            intent=wrong_source_intent,
            source=manifest.source.resource,
            target=target,
            operation_id=operation_id,
        )

    assert harness.driver_calls == []


def test_observer_rejects_restore_rebind_from_non_closed_source_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_res = _source_resource()
    target_res = _target_resource()
    gen1 = _Events(
        source_res.incarnation,
        oid=SOURCE_OID,
        system_identifier=SOURCE_SYSTEM_IDENTIFIER,
    )
    gen1.add(
        "INSTALL",
        from_state=None,
        to_state="CLOSED",
        expected_epoch=0,
        actual_epoch=0,
        operation=SOURCE_OPERATION,
    )
    gen1.add(
        "STATE_TRANSITION",
        from_state="CLOSED",
        to_state="MIGRATING",
        expected_epoch=0,
        actual_epoch=1,
        operation=SOURCE_OPERATION,
        release_hash=SOURCE_RELEASE,
        evidence=SOURCE_EVIDENCE,
    )
    gen2 = _Events(
        target_res.incarnation,
        oid=TARGET_OID,
        system_identifier=TARGET_SYSTEM_IDENTIFIER,
        rows=gen1.rows,
    )
    gen2.add(
        "RESTORE_REBIND",
        from_state="MIGRATING",
        to_state="CLOSED",
        expected_epoch=0,
        actual_epoch=0,
        operation=TARGET_OPERATION,
        evidence=TARGET_EVIDENCE,
        log_hash=TARGET_REBIND_LOG,
    )
    gate_snapshot = GateSnapshot(
        gate_contract=CONTRACT,
        state="CLOSED",
        epoch=0,
        resource=target_res,
        operation_id=TARGET_OPERATION,
        from_release_hash=None,
        to_release_hash=None,
        last_verified_hash=TARGET_EVIDENCE,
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
    monkeypatch.setattr(observer, "read_gate", lambda _: gate_snapshot)
    connection = MagicMock(spec=Connection)
    result = MagicMock()
    result.mappings.return_value = gen2.rows
    connection.execute.return_value = result

    with pytest.raises(ValueError, match="lineage is discontinuous"):
        observer._read_history(connection, target_res)


def test_closed_pairing_wrapper_unwinds_and_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    pairing_fixture: tuple[
        Any, ResourceIdentity, PersonalTargetVerificationReceipt, PersonalTargetCreationIntent
    ],
) -> None:
    manifest, target, receipt, intent = pairing_fixture
    args = _closed_args(
        target=target, receipt=receipt, intent=intent, source=manifest.source.resource
    )
    snapshot = _closed_snapshot(target).model_copy(
        update={
            "operation_id": args["restore_operation_id"],
            "last_verified_hash": receipt.verification_sha256,
        }
    )
    events: list[str] = []

    @contextmanager
    def hold_ok(*arguments: Any, **kwargs: Any) -> Iterator[None]:
        events.append("hold_enter")
        try:
            yield
        finally:
            events.append("hold_exit")

    @contextmanager
    def reader_ok() -> Iterator[Any]:
        events.append("reader_enter")
        connection = _FakeConnection()
        try:
            yield connection
        finally:
            connection.closed = True
            events.append("reader_exit")

    def verify_fails(connection: Any, **kwargs: Any) -> PersonalGenerationPairingReceipt:
        events.append("verify_fail")
        raise IntegrityFailure("inner pairing verification failure")

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", hold_ok)
    monkeypatch.setattr(recovery_module, "_verify_paired_personal_target_generation", verify_fails)

    with pytest.raises(IntegrityFailure, match="inner pairing verification failure"):
        recovery_module._verify_closed_paired_personal_target_generation(
            cast(Any, object()),
            cast(Any, object()),
            "d" * 64,
            snapshot,
            reader_ok,
            **args,
        )
    assert events == ["hold_enter", "reader_enter", "verify_fail", "reader_exit", "hold_exit"]

    @contextmanager
    def hold_exit_fails(*arguments: Any, **kwargs: Any) -> Iterator[None]:
        yield
        raise IntegrityFailure("hold exit drain failed")

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", hold_exit_fails)
    monkeypatch.setattr(
        recovery_module,
        "_verify_paired_personal_target_generation",
        lambda connection, **kwargs: cast(PersonalGenerationPairingReceipt, object()),
    )

    with pytest.raises(IntegrityFailure, match="hold exit drain failed"):
        recovery_module._verify_closed_paired_personal_target_generation(
            cast(Any, object()),
            cast(Any, object()),
            "d" * 64,
            snapshot,
            reader_ok,
            **args,
        )

    @contextmanager
    def reader_leaks() -> Iterator[Any]:
        yield _FakeConnection(close_on_exit=False)

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", hold_ok)
    with pytest.raises(IntegrityFailure, match="connection stayed open after reader exit"):
        recovery_module._verify_closed_paired_personal_target_generation(
            cast(Any, object()),
            cast(Any, object()),
            "d" * 64,
            snapshot,
            reader_leaks,
            **args,
        )


def test_sql_event_kinds_match_qualified_asset_contract() -> None:
    sql, digest = recovery_module._qualify_rebind_sql_asset(REBIND_SQL_SHA256)
    match = re.search(
        r"ADD CONSTRAINT maintenance_events_event_kind_check CHECK \(event_kind IN \((.*?)\)\)",
        sql,
        re.S,
    )
    assert digest == REBIND_SQL_SHA256
    assert match is not None
    kinds = tuple(re.findall(r"'([A-Z_]+)'", match.group(1)))
    assert kinds == EVENT_KINDS
