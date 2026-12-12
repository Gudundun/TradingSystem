"""Read-only structural checks for the T18 v2 reconciliation SQL candidate."""

import json
import re
from hashlib import sha256
from pathlib import Path
from typing import Any

SQL_PATH = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "trading_system"
    / "platform"
    / "maintenance_reconcile_v2.sql"
)
SQL = SQL_PATH.read_text(encoding="utf-8")

TOP_LEVEL_KEYS = {
    "contract",
    "gate_contract",
    "resource",
    "operation_id",
    "release_hash",
    "session",
    "verified_at",
    "verified_principal",
    "checks",
    "evidence",
}
SESSION_KEYS = {"nonce", "start_epoch", "root_process_identity", "backend_identity"}
CHECK_KEYS = {
    "writers_ended",
    "database_drained",
    "owner_state_verified",
    "in_flight_verified",
    "cas_verified",
}
EVIDENCE_HASH_KEYS = {
    "writers_evidence_sha256",
    "database_evidence_sha256",
    "owner_evidence_sha256",
    "in_flight_evidence_sha256",
    "cas_evidence_sha256",
}
EVIDENCE_KEYS = {"begin_event_hash", "close_event_hash"} | EVIDENCE_HASH_KEYS

SID = "S-1-5-21-1111111111-2222222222-3333333333-1001"
NONCE = "00000000-0000-4000-8000-000000000001"
HASH = "a" * 64
TIMESTAMP = "2026-12-05T00:00:00Z"
TIMESTAMP_PATTERN = (
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"([.][0-9]{1,6})?(Z|[+-][0-9]{2}:[0-9]{2})$"
)


def _function_body() -> str:
    start = SQL.index("CREATE FUNCTION platform.maintenance_reconcile_session_v2(")
    end = SQL.index("$fn$;", start) + len("$fn$;")
    return SQL[start:end]


def _key_array(marker: str) -> set[str]:
    match = re.search(re.escape(marker) + r"\s*ARRAY\[(.*?)\]", SQL, re.DOTALL)
    assert match is not None
    return set(re.findall(r"'([a-z0-9_]+)'", match.group(1)))


def _sample_evidence() -> dict[str, Any]:
    return {
        "contract": "t18.personal-session-reconciliation@2",
        "gate_contract": "t18.personal-maintenance@2",
        "resource": {
            "environment": "TEST",
            "incarnation": NONCE,
            "database": {"name": "ai_investment_test", "oid": 1, "app_role": "ts_test"},
            "cluster": {
                "system_identifier": "1",
                "data_directory": "D:/pg",
                "host": "127.0.0.1",
                "port": 63371,
            },
            "cas": {"root": "D:/cas", "file_identity": "synthetic", "nonce": NONCE},
        },
        "operation_id": NONCE,
        "release_hash": HASH,
        "session": {
            "nonce": NONCE,
            "start_epoch": 4,
            "root_process_identity": {"pid": 1},
            "backend_identity": {"pid": 2},
        },
        "verified_at": TIMESTAMP,
        "verified_principal": SID,
        "checks": {key: True for key in CHECK_KEYS},
        "evidence": {key: HASH for key in EVIDENCE_KEYS},
    }


def test_sql_is_a_single_invoker_only_function() -> None:
    body = _function_body()

    assert SQL.count("CREATE FUNCTION") == 1
    assert "SECURITY DEFINER" not in SQL
    assert "SECURITY INVOKER" in body
    assert "LANGUAGE plpgsql" in body
    assert "SET search_path = pg_catalog, pg_temp" in body
    assert "SET TimeZone = 'UTC'" in body
    assert "RETURNS text" in body


def test_signature_binds_the_exact_target_and_evidence() -> None:
    start = SQL.index("CREATE FUNCTION platform.maintenance_reconcile_session_v2(")
    end = SQL.index(") RETURNS text", start)
    signature = re.sub(r"\s+", " ", SQL[start:end].split("(", 1)[1]).strip()

    assert signature == (
        "expected_incarnation uuid, expected_epoch bigint, expected_operation uuid, "
        "expected_nonce uuid, original_reconciliation text, expected_evidence_sha256 text, "
        "verified_principal text"
    )


def test_exact_operator_gate_owner_and_test_resource_are_required() -> None:
    body = _function_body()

    for literal in (
        "session_user <> 't18p_operator'",
        "current_user <> 't18p_gate_owner'",
        "current_database() <> 'ai_investment_test'",
        "host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1'",
        "rolname = 't18p_gate_owner' AND NOT rolcanlogin",
        "gate.cluster_identity->>'host' <> '127.0.0.1'",
        "gate.cluster_identity->>'port' IS DISTINCT FROM inet_server_port()::text",
        "FROM pg_control_system() AS control",
        "gate.database_identity->>'app_role' <> 'ts_test'",
        "gate.database_identity->>'name' IS DISTINCT FROM current_database()",
        "SELECT oid::text FROM pg_database",
    ):
        assert literal in body


def test_closed_active_session_and_immediate_close_epoch_are_required() -> None:
    body = _function_body()

    for literal in (
        "gate.state <> 'CLOSED'",
        "gate.resource_incarnation IS DISTINCT FROM expected_incarnation",
        "gate.epoch IS DISTINCT FROM expected_epoch",
        "gate.operation_id IS DISTINCT FROM expected_operation",
        "active_session->>'state' IS DISTINCT FROM 'ACTIVE'",
        "active_session->>'nonce' IS DISTINCT FROM expected_nonce::text",
        "active_session->'outcome' IS DISTINCT FROM 'null'::jsonb",
        "active_session->'verification_hash' IS DISTINCT FROM 'null'::jsonb",
        "gate.epoch - start_epoch <> 2",
        "FROM platform.maintenance_gate WHERE gate_id = 1 FOR UPDATE",
    ):
        assert literal in body

    # jsonb_typeof returns text, so it must never be compared to a jsonb literal.
    assert "jsonb_typeof(active_session->'outcome')" not in body
    assert "jsonb_typeof(active_session->'verification_hash')" not in body


def test_durable_begin_closing_and_closed_events_are_required() -> None:
    body = _function_body()

    for literal in (
        "e.event_kind = 'SESSION_BEGIN'",
        "e.from_state = 'OPEN' AND e.to_state = 'OPEN'",
        "e.expected_epoch = start_epoch AND e.actual_epoch = start_epoch",
        "e.from_state = 'OPEN' AND e.to_state = 'CLOSING'",
        "e.expected_epoch = start_epoch AND e.actual_epoch = start_epoch + 1",
        "e.from_state = 'CLOSING' AND e.to_state = 'CLOSED'",
        "durable live session begin evidence is missing",
        "session OPEN to CLOSING evidence is missing",
        "session CLOSING to CLOSED evidence is missing",
        "e.event_kind IN ('SESSION_END', 'SESSION_RECONCILED')",
        "closing_seq <= begin_seq",
        "close_seq <= closing_seq",
        "active session already has a terminal event",
    ):
        assert literal in body


def test_pre_acquired_barrier_and_writer_closure_are_reused() -> None:
    body = _function_body()
    normalized = re.sub(r"\s+", " ", body)

    assert (
        "maintenance_release_holds_database_barrier_v2( gate.resource_incarnation ) IS NOT TRUE"
    ) in normalized
    assert "platform.maintenance_release_writer_role_state_v2(false) IS NOT TRUE" in body
    assert "FROM pg_stat_activity" in body
    assert "pid <> pg_backend_pid()" in body
    assert "FROM pg_prepared_xacts" in body


def test_evidence_keys_are_exactly_closed() -> None:
    assert _key_array("document ?& ") == TOP_LEVEL_KEYS
    assert _key_array("document->'session' ?& ") == SESSION_KEYS
    assert _key_array("document->'checks' ?& ") == CHECK_KEYS
    assert _key_array("document->'evidence' ?& ") == EVIDENCE_KEYS
    assert SQL.count("document - ARRAY[") == 1
    assert SQL.count("(document->'session') - ARRAY[") == 1
    assert SQL.count("(document->'checks') - ARRAY[") == 1
    assert SQL.count("(document->'evidence') - ARRAY[") == 1


def test_evidence_binds_gate_session_release_and_contract() -> None:
    body = _function_body()
    normalized = re.sub(r"\s+", " ", body)

    for literal in (
        "document->>'contract' <> 't18.personal-session-reconciliation@2'",
        "document->>'gate_contract' IS DISTINCT FROM gate.gate_contract",
        "document->>'operation_id' IS DISTINCT FROM gate.operation_id::text",
        "document->>'release_hash' IS DISTINCT FROM gate.to_release_hash",
        "document->'resource' IS DISTINCT FROM jsonb_build_object(",
        "'environment', 'TEST', 'incarnation', gate.resource_incarnation",
        "document->'session' IS DISTINCT FROM jsonb_build_object(",
        "'nonce', active_session->'nonce', 'start_epoch', active_session->'start_epoch'",
        "'root_process_identity', active_session->'root_process_identity'",
        "'backend_identity', active_session->'backend_identity'",
        "(document->'session'->>'start_epoch') !~ '^(0|[1-9][0-9]*)$'",
        "(document->'resource'->'database'->>'oid') !~ '^[1-9][0-9]*$'",
        "(document->'resource'->'cluster'->>'port') !~ '^[1-9][0-9]{0,4}$'",
    ):
        assert literal in normalized


def test_evidence_hash_and_windows_sid_are_preserved() -> None:
    body = _function_body()

    for literal in (
        "encode(sha256(convert_to(original_reconciliation, 'UTF8')), 'hex')",
        "expected_evidence_sha256 !~ '^[0-9a-f]{64}$'",
        "expected_evidence_sha256 IS DISTINCT FROM evidence_hash",
        "verified_principal !~ '^S-1-([0-9]+-)+[0-9]+$'",
        "document->>'verified_principal' IS DISTINCT FROM verified_principal",
        "'APPLIED', verified_principal",
    ):
        assert literal in body


def test_checks_and_prior_event_hashes_are_exact() -> None:
    body = _function_body()

    for key in sorted(CHECK_KEYS):
        assert f"document->'checks'->'{key}' IS DISTINCT FROM 'true'::jsonb" in body
    assert "document->'evidence'->>'begin_event_hash' IS DISTINCT FROM begin_hash" in body
    assert "document->'evidence'->>'close_event_hash' IS DISTINCT FROM close_hash" in body
    for key in sorted(EVIDENCE_HASH_KEYS):
        assert f"(document->'evidence'->>'{key}') !~ '^[0-9a-f]{{64}}$'" in body


def test_evidence_timestamp_is_bounded_by_the_database_clock() -> None:
    body = _function_body()

    assert "isfinite((document->>'verified_at')::timestamptz)" in body
    assert "(document->>'verified_at')::timestamptz < close_recorded" in body
    assert "(document->>'verified_at')::timestamptz < begin_recorded" in body
    assert "(document->>'verified_at')::timestamptz > statement_timestamp()" in body
    assert TIMESTAMP_PATTERN in body


def test_gate_update_changes_only_the_session() -> None:
    body = _function_body()
    match = re.search(r"UPDATE platform\.maintenance_gate(.*?);", body, re.DOTALL)

    assert match is not None
    update = match.group(0)
    set_match = re.search(r"SET(.*?)\s+WHERE gate_id = 1", update, re.DOTALL)
    assert set_match is not None
    set_clause = set_match.group(1)
    assert "runtime_session = active_session || jsonb_build_object(" in set_clause
    assert "'state', 'CLEAN'" in set_clause
    assert "'outcome', 'RECONCILED'" in set_clause
    assert "'verification_hash', evidence_hash" in set_clause
    for field in (
        "state =",
        "epoch =",
        "resource_incarnation =",
        "database_identity =",
        "cluster_identity =",
        "cas_root_identity =",
        "operation_id =",
        "from_release_hash =",
        "to_release_hash =",
        "last_verified_hash =",
        "actor =",
        "reason =",
    ):
        assert field not in set_clause
    for condition in (
        "AND state = 'CLOSED'",
        "AND epoch = expected_epoch",
        "AND resource_incarnation = expected_incarnation",
        "AND operation_id = expected_operation",
        "AND runtime_session->>'state' = 'ACTIVE'",
        "AND runtime_session->>'nonce' = expected_nonce::text",
    ):
        assert condition in update


def test_session_reconciled_event_is_exact_and_same_epoch() -> None:
    body = _function_body()
    match = re.search(
        r"INSERT INTO platform\.maintenance_events\s*\((.*?)\)\s*VALUES\s*\((.*?)\)\s*"
        r"RETURNING event_hash INTO reconciled_hash;",
        body,
        re.DOTALL,
    )

    assert match is not None
    columns, values = match.groups()
    for column in (
        "operation_id",
        "gate_contract",
        "event_kind",
        "from_state",
        "to_state",
        "expected_epoch",
        "actual_epoch",
        "resource_incarnation",
        "release_hash",
        "evidence_sha256",
        "result",
        "actor",
        "reason",
        "session_nonce",
        "root_process_identity",
        "backend_identity",
        "session_start_epoch",
    ):
        assert column in columns
    assert "'SESSION_RECONCILED', 'CLOSED', 'CLOSED'" in values
    assert "gate.epoch, gate.epoch" in values
    assert "gate.resource_incarnation, gate.to_release_hash, evidence_hash" in values
    assert "'APPLIED', verified_principal" in values
    assert "expected_nonce, active_session->'root_process_identity'" in values
    assert "active_session->'backend_identity', start_epoch" in values
    assert "RETURN reconciled_hash;" in body


def test_no_privilege_expansion_or_forbidden_side_effects() -> None:
    for forbidden in (
        "GRANT ",
        "CREATE ROLE",
        "ALTER ROLE",
        "SET ROLE",
        "SECURITY DEFINER",
        "UPDATE platform.maintenance_events",
        "DELETE FROM",
        "TRUNCATE",
        "COMMIT",
        "ROLLBACK",
        "SAVEPOINT",
        "pg_read_file",
        "pg_read_binary_file",
        "COPY ",
        "dblink",
        "http://",
        "https://",
        "EXECUTE ",
    ):
        assert forbidden not in SQL
    assert "ALTER FUNCTION platform.maintenance_reconcile_session_v2(" in SQL
    assert ") OWNER TO t18p_gate_owner;" in SQL
    assert "REVOKE ALL ON FUNCTION platform.maintenance_reconcile_session_v2(" in SQL
    assert "FROM PUBLIC, ts_test, t18p_session, t18p_observer, t18p_operator;" in SQL
    assert "GRANT EXECUTE" not in SQL


def test_sql_does_not_claim_authorship() -> None:
    lower = SQL.lower()
    assert "invoker-only" in lower
    assert "does not" in lower
    assert "claim independent verification" in lower


def test_sample_evidence_matches_the_sql_key_sets() -> None:
    sample = _sample_evidence()

    assert sample["contract"] in SQL
    assert set(sample) == TOP_LEVEL_KEYS
    assert set(sample["session"]) == SESSION_KEYS
    assert set(sample["checks"]) == CHECK_KEYS
    assert set(sample["evidence"]) == EVIDENCE_KEYS
    assert all(sample["checks"].values())
    assert all(re.fullmatch(r"[0-9a-f]{64}", value) for value in sample["evidence"].values())
    assert re.fullmatch(r"S-1-([0-9]+-)+[0-9]+", sample["verified_principal"]) is not None
    assert re.fullmatch(TIMESTAMP_PATTERN, sample["verified_at"]) is not None
    canonical = json.dumps(sample, sort_keys=True, separators=(",", ":")).encode("utf-8")
    assert len(sha256(canonical).hexdigest()) == 64


def test_disjunctive_error_guards_reject_true_or_null_but_allow_false() -> None:
    body = _function_body()
    assert body.count(") IS NOT FALSE THEN") == 4
    assert body.count(") IS NOT TRUE THEN") == 2


def test_reconciliation_original_rejects_duplicate_keys_and_non_text_hashes() -> None:
    body = _function_body()
    assert "IS JSON OBJECT WITH UNIQUE KEYS" in body
    assert "jsonb_typeof(reference.value) IS DISTINCT FROM 'string'" in body


def test_only_the_owner_can_publish_session_lifecycle_events() -> None:
    release_sql = SQL_PATH.with_name("maintenance_release_v2.sql").read_text(encoding="utf-8")
    branch = release_sql.split(
        "ELSIF NEW.event_kind IN ('SESSION_BEGIN', 'SESSION_END', 'SESSION_RECONCILED') THEN",
        maxsplit=1,
    )[1].split("ELSIF", maxsplit=1)[0]
    assert "current_user <> 't18p_gate_owner'" in branch
    assert "ERRCODE = '42501'" in branch
