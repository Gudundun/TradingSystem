"""Read-only PG18 inspection and deterministic V1 acceptance evaluation."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import psycopg

from trading_system.t19_shadow.pg_store import (
    _read_secret_file,
    prod_shadow_cluster_status,
)
from trading_system.t19_shadow.preflight import EXPECTED_ALEMBIC_HEAD
from trading_system.t23_shadow_scheduler.pg_store import t23_cluster_schema_ready
from trading_system.t24_acceptance.contracts import (
    MATRIX_ITEM_IDS,
    MATRIX_ITEM_TITLES,
    MatrixItemId,
    MatrixItemStatus,
    Pg18HardeningAudit,
    T24AcceptanceReport,
    T24GovernancePolicy,
    T24MatrixItem,
    expected_technical_verdict,
    pg18_audit_ready,
)

T24_TABLES: tuple[str, ...] = (
    "t19_runs",
    "t19_gate_artifacts",
    "t19_gate_decisions",
    "t23_schedules",
    "t23_schedule_state_events",
    "t23_shadow_runs",
)

_T19_GATES: tuple[str, ...] = (
    "GATE_1_EVIDENCE",
    "GATE_2_RESEARCH",
    "GATE_3_DECISION_PLAN",
    "GATE_4_ACTION_LEDGER",
)

_EXPECTED_TRIGGERS: frozenset[tuple[str, str, int, str, str]] = frozenset(
    {
        ("t19_runs", "trg_t19_runs_no_mutation", 27, "public", "t19_reject_mutation"),
        ("t19_runs", "trg_t19_runs_no_truncate", 34, "public", "t19_reject_mutation"),
        (
            "t19_gate_artifacts",
            "trg_t19_gate_artifacts_no_mutation",
            27,
            "public",
            "t19_reject_mutation",
        ),
        (
            "t19_gate_artifacts",
            "trg_t19_gate_artifacts_no_truncate",
            34,
            "public",
            "t19_reject_mutation",
        ),
        (
            "t19_gate_decisions",
            "trg_t19_gate_decisions_no_mutation",
            27,
            "public",
            "t19_reject_mutation",
        ),
        (
            "t19_gate_decisions",
            "trg_t19_gate_decisions_no_truncate",
            34,
            "public",
            "t19_reject_mutation",
        ),
        ("t23_schedules", "trg_t23_schedules_no_mutation", 27, "public", "t23_reject_mutation"),
        ("t23_schedules", "trg_t23_schedules_no_truncate", 34, "public", "t23_reject_mutation"),
        (
            "t23_schedule_state_events",
            "trg_t23_schedule_state_events_no_mutation",
            27,
            "public",
            "t23_reject_mutation",
        ),
        (
            "t23_schedule_state_events",
            "trg_t23_schedule_state_events_no_truncate",
            34,
            "public",
            "t23_reject_mutation",
        ),
        (
            "t23_shadow_runs",
            "trg_t23_shadow_runs_no_mutation",
            27,
            "public",
            "t23_reject_mutation",
        ),
        (
            "t23_shadow_runs",
            "trg_t23_shadow_runs_no_truncate",
            34,
            "public",
            "t23_reject_mutation",
        ),
    }
)

_REQUIRED_APP_PRIVILEGES: frozenset[str] = frozenset({"SELECT", "INSERT"})
_FORBIDDEN_APP_PRIVILEGES: frozenset[str] = frozenset({"UPDATE", "DELETE", "TRUNCATE"})

_AUTOMATED_EVIDENCE: dict[MatrixItemId, str] = {
    "PIT_REPLAY": (
        "T24 PIT replay offline suite passed (caller-supplied automated_checks_passed=True)"
    ),
    "CORRECTED_DATA_REPLAY": (
        "T24 corrected-data replay offline suite passed "
        "(caller-supplied automated_checks_passed=True)"
    ),
    "MIGRATION_UPGRADE": (
        "Alembic single-head and migration upgrade checks passed "
        "(caller-supplied automated_checks_passed=True)"
    ),
    "PROVIDER_FAILURE": (
        "Provider failure fail-closed checks passed (caller-supplied automated_checks_passed=True)"
    ),
    "SECRET_LEAKAGE": (
        "Secret redaction and zero-leak offline checks passed "
        "(caller-supplied automated_checks_passed=True)"
    ),
    "MODE_ISOLATION": (
        "PROD+SHADOW isolation and non-broker checks passed "
        "(caller-supplied automated_checks_passed=True)"
    ),
    "CORPORATE_ACTION_FAIL_CLOSED": (
        "CNINFO fail-closed corporate-action guard checks passed "
        "(caller-supplied automated_checks_passed=True)"
    ),
    "RECOVERY_MATRIX": (
        "Backup, restore, migration admission and recovery checks passed "
        "(caller-supplied automated_checks_passed=True)"
    ),
}


def _canonical_json(payload: Any) -> str:
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _append_once(errors: list[str], message: str) -> None:
    if message not in errors:
        errors.append(message)


def _empty_audit(
    cluster_root: Path,
    *,
    database: str | None,
    app_user: str | None,
    pg_running: bool,
    errors: Sequence[str],
) -> Pg18HardeningAudit:
    return Pg18HardeningAudit(
        cluster_root=str(cluster_root),
        pg_running=pg_running,
        database=database,
        app_user=app_user,
        alembic_version=(),
        alembic_ok=False,
        triggers_count=0,
        triggers_ok=False,
        grants_append_only_ok=False,
        non_shadow_rows=0,
        t19_passed_run_id=None,
        t19_receipt_sha256=None,
        t23_maturity=None,
        t23_succeeded_runs=0,
        errors=tuple(errors),
    )


def _fetch_all(
    connection: Any,
    query: str,
    params: Sequence[Any] | None = None,
) -> list[tuple[Any, ...]]:
    result = connection.execute(query, params) if params is not None else connection.execute(query)
    return cast(list[tuple[Any, ...]], result.fetchall())


def _trigger_rows_ok(rows: Sequence[tuple[Any, ...]]) -> bool:
    actual: set[tuple[str, str, int, str, str]] = set()
    for row in rows:
        if len(row) < 6:
            return False
        if str(row[3]) != "O":
            return False
        actual.add(
            (
                str(row[0]),
                str(row[1]),
                int(row[2]),
                str(row[4]),
                str(row[5]),
            )
        )
    return len(rows) == len(_EXPECTED_TRIGGERS) and actual == set(_EXPECTED_TRIGGERS)


def _grants_append_only_ok(rows: Sequence[tuple[Any, ...]]) -> bool:
    privileges: dict[str, set[str]] = {table: set() for table in T24_TABLES}
    for row in rows:
        if len(row) < 2:
            return False
        table = str(row[0])
        privilege = str(row[1]).upper()
        if table in privileges:
            privileges[table].add(privilege)
    for table in T24_TABLES:
        granted = privileges[table]
        if not _REQUIRED_APP_PRIVILEGES.issubset(granted):
            return False
        if granted & _FORBIDDEN_APP_PRIVILEGES:
            return False
        if granted - _REQUIRED_APP_PRIVILEGES:
            return False
    return True


def _compute_t19_receipt_sha256(
    *,
    run_id: str,
    pdf_sha256: str,
    artifacts: dict[str, str],
    decisions: Sequence[tuple[str, str, str, str, str]],
) -> str:
    receipt_body = {
        "run_id": run_id,
        "pdf_sha256": pdf_sha256,
        "artifacts": {gate: artifacts[gate] for gate in _T19_GATES if gate in artifacts},
        "decisions": [
            {
                "gate": gate,
                "event_id": event_id,
                "verdict": verdict,
                "reviewer": reviewer,
                "artifact_sha256": artifact_sha256,
            }
            for gate, event_id, verdict, reviewer, artifact_sha256 in decisions
        ],
    }
    return _sha256_text(_canonical_json(receipt_body))


def _find_t19_passed_run(
    run_rows: Sequence[tuple[Any, ...]],
    artifact_rows: Sequence[tuple[Any, ...]],
    decision_rows: Sequence[tuple[Any, ...]],
) -> tuple[str | None, str | None]:
    artifacts_by_run: dict[str, dict[str, str]] = {}
    for row in artifact_rows:
        if len(row) < 3:
            continue
        artifacts_by_run.setdefault(str(row[0]), {})[str(row[1])] = str(row[2])

    decisions_by_run: dict[str, list[tuple[str, str, str, str, str]]] = {}
    for row in decision_rows:
        if len(row) < 6:
            continue
        decisions_by_run.setdefault(str(row[0]), []).append(
            (str(row[2]), str(row[1]), str(row[3]), str(row[4]), str(row[5]))
        )

    for row in run_rows:
        if len(row) < 6:
            continue
        run_id = str(row[0])
        environment, portfolio_mode, execution_mode, approval_path = (
            str(row[1]),
            str(row[2]),
            str(row[3]),
            str(row[4]),
        )
        pdf_sha256 = str(row[5])
        if (
            environment != "PROD"
            or portfolio_mode != "SHADOW"
            or execution_mode != "SHADOW"
            or approval_path != "HUMAN"
        ):
            continue
        artifacts = artifacts_by_run.get(run_id, {})
        decisions = decisions_by_run.get(run_id, [])
        if set(artifacts) != set(_T19_GATES) or len(decisions) != len(_T19_GATES):
            continue
        if any(verdict != "APPROVE" for _gate, _event, verdict, _reviewer, _sha in decisions):
            continue
        if {gate for gate, *_rest in decisions} != set(_T19_GATES):
            continue
        if any(
            artifact_sha256 != artifacts.get(gate)
            for gate, _event, _verdict, _reviewer, artifact_sha256 in decisions
        ):
            continue
        receipt = _compute_t19_receipt_sha256(
            run_id=run_id,
            pdf_sha256=pdf_sha256,
            artifacts=artifacts,
            decisions=decisions,
        )
        return run_id, receipt
    return None, None


def inspect_prod_shadow_pg18(
    cluster_root: Path,
    storage_root: Path,
) -> Pg18HardeningAudit:
    """Inspect the independent PG18 cluster strictly read-only.

    ``storage_root`` is accepted for CLI composition compatibility. This inspector
    never opens CAS storage, starts/stops PostgreSQL, or executes write SQL.
    """

    del storage_root
    root = Path(cluster_root)
    try:
        status = prod_shadow_cluster_status(root)
    except Exception as exc:
        return _empty_audit(
            root,
            database=None,
            app_user=None,
            pg_running=False,
            errors=(f"PG_STATUS_UNAVAILABLE:{type(exc).__name__}",),
        )

    running = bool(status.get("running", False))
    resolved_root = Path(str(status.get("cluster_root") or root))
    database_value = status.get("current_database") or status.get("database")
    app_user_value = status.get("current_user") or status.get("app_user")
    database = str(database_value) if database_value is not None else None
    app_user = str(app_user_value) if app_user_value is not None else None
    if not running:
        return _empty_audit(
            resolved_root,
            database=database,
            app_user=app_user,
            pg_running=False,
            errors=("PG_NOT_RUNNING",),
        )
    if not bool(status.get("database_reachable", False)):
        probe_error = str(status.get("database_error") or "DATABASE_UNREACHABLE")
        return _empty_audit(
            resolved_root,
            database=database,
            app_user=app_user,
            pg_running=True,
            errors=(f"PG_DATABASE_UNREACHABLE:{probe_error}",),
        )

    errors: list[str] = []
    if str(status.get("environment", "PROD")) != "PROD":
        _append_once(errors, "PG_ENVIRONMENT_NOT_PROD")
    server_version = str(status.get("server_version") or "")
    if server_version and not server_version.startswith("PostgreSQL 18"):
        _append_once(errors, "PG_SERVER_VERSION_NOT_18")

    t23_privilege_errors: list[Any] = []
    try:
        schema_probe = t23_cluster_schema_ready(resolved_root)
    except Exception as exc:
        _append_once(errors, f"T23_SCHEMA_PROBE_ERROR:{type(exc).__name__}")
    else:
        if not bool(schema_probe.get("ready", False)):
            _append_once(errors, "T23_SCHEMA_NOT_READY")
        for key in ("missing_tables", "missing_triggers", "privilege_errors"):
            values = schema_probe.get(key)
            if isinstance(values, list) and values:
                joined = ",".join(str(value) for value in values)
                _append_once(errors, f"T23_SCHEMA_{key.upper()}:{joined}")
        raw_privilege_errors = schema_probe.get("privilege_errors")
        if isinstance(raw_privilege_errors, list):
            t23_privilege_errors = raw_privilege_errors

    host_value = status.get("host")
    port_value = status.get("port")
    meta_database = status.get("database")
    meta_app_user = status.get("app_user")
    if host_value is None or port_value is None or meta_database is None or meta_app_user is None:
        _append_once(errors, "PG_CLUSTER_METADATA_INCOMPLETE")
        return _empty_audit(
            resolved_root,
            database=database,
            app_user=app_user,
            pg_running=True,
            errors=tuple(errors),
        )

    alembic_versions: tuple[str, ...] = ()
    trigger_rows: list[tuple[Any, ...]] = []
    grant_rows: list[tuple[Any, ...]] = []
    non_shadow_rows = 0
    t19_passed_run_id: str | None = None
    t19_receipt_sha256: str | None = None
    t23_maturity: str | None = None
    t23_succeeded_runs = 0

    try:
        app_password = _read_secret_file(resolved_root / ".app-password")
        with psycopg.connect(
            host=str(host_value),
            port=int(port_value),
            user=str(meta_app_user),
            password=app_password,
            dbname=str(meta_database),
            connect_timeout=10,
            autocommit=True,
            options="-c default_transaction_read_only=on -c timezone=UTC",
        ) as connection:
            try:
                version_rows = _fetch_all(
                    connection,
                    "SELECT version_num FROM public.alembic_version ORDER BY version_num",
                )
                alembic_versions = tuple(str(row[0]) for row in version_rows if row)
            except Exception as exc:
                _append_once(errors, f"PG_ALEMBIC_QUERY_ERROR:{type(exc).__name__}")

            try:
                trigger_rows = _fetch_all(
                    connection,
                    """
                    SELECT c.relname, t.tgname, t.tgtype, t.tgenabled,
                           fn.nspname, p.proname
                    FROM pg_trigger t
                    JOIN pg_class c ON c.oid = t.tgrelid
                    JOIN pg_namespace cn ON cn.oid = c.relnamespace
                    JOIN pg_proc p ON p.oid = t.tgfoid
                    JOIN pg_namespace fn ON fn.oid = p.pronamespace
                    WHERE NOT t.tgisinternal
                      AND cn.nspname = 'public'
                      AND c.relname = ANY(%s)
                    ORDER BY c.relname, t.tgname
                    """,
                    (list(T24_TABLES),),
                )
            except Exception as exc:
                _append_once(errors, f"PG_TRIGGER_QUERY_ERROR:{type(exc).__name__}")

            try:
                grant_rows = _fetch_all(
                    connection,
                    """
                    SELECT table_name, privilege_type
                    FROM information_schema.role_table_grants
                    WHERE table_schema = 'public'
                      AND table_name = ANY(%s)
                      AND grantee = %s
                    ORDER BY table_name, privilege_type
                    """,
                    (list(T24_TABLES), str(meta_app_user)),
                )
            except Exception as exc:
                _append_once(errors, f"PG_GRANT_QUERY_ERROR:{type(exc).__name__}")

            try:
                count_rows = _fetch_all(
                    connection,
                    """
                    SELECT
                        (SELECT count(*) FROM public.t19_runs
                         WHERE environment <> 'PROD'
                            OR portfolio_mode <> 'SHADOW'
                            OR execution_mode <> 'SHADOW'),
                        (SELECT count(*) FROM public.t23_shadow_runs
                         WHERE environment <> 'PROD'
                            OR portfolio_mode <> 'SHADOW'
                            OR execution_mode <> 'SHADOW')
                    """,
                )
                if count_rows:
                    non_shadow_rows = int(count_rows[0][0] or 0) + int(count_rows[0][1] or 0)
            except Exception as exc:
                _append_once(errors, f"PG_NON_SHADOW_QUERY_ERROR:{type(exc).__name__}")

            t19_rows: list[tuple[Any, ...]] = []
            t19_artifact_rows: list[tuple[Any, ...]] = []
            t19_decision_rows: list[tuple[Any, ...]] = []
            t19_query_ok = True
            try:
                t19_rows = _fetch_all(
                    connection,
                    """
                    SELECT run_id, environment, portfolio_mode, execution_mode,
                           approval_path, pdf_sha256
                    FROM public.t19_runs
                    ORDER BY created_at DESC, run_id DESC
                    """,
                )
                t19_artifact_rows = _fetch_all(
                    connection,
                    """
                    SELECT run_id, gate, payload_sha256
                    FROM public.t19_gate_artifacts
                    ORDER BY run_id, gate
                    """,
                )
                t19_decision_rows = _fetch_all(
                    connection,
                    """
                    SELECT run_id, event_id, gate, verdict, reviewer, artifact_sha256
                    FROM public.t19_gate_decisions
                    ORDER BY run_id, decided_at ASC, gate ASC
                    """,
                )
            except Exception as exc:
                t19_query_ok = False
                _append_once(errors, f"PG_T19_CLOSURE_QUERY_ERROR:{type(exc).__name__}")
            if t19_query_ok:
                t19_passed_run_id, t19_receipt_sha256 = _find_t19_passed_run(
                    t19_rows,
                    t19_artifact_rows,
                    t19_decision_rows,
                )

            schedule_count = 0
            t23_runs: list[tuple[Any, ...]] = []
            t23_query_ok = True
            try:
                schedule_rows = _fetch_all(
                    connection,
                    """
                    SELECT count(*)
                    FROM public.t23_schedules
                    WHERE environment = 'PROD'
                      AND portfolio_mode = 'SHADOW'
                      AND execution_mode = 'SHADOW'
                      AND broker_connected = FALSE
                      AND auto_order_execution = FALSE
                      AND human_approval_required_for_action = TRUE
                    """,
                )
                schedule_count = (
                    int(schedule_rows[0][0]) if schedule_rows and schedule_rows[0] else 0
                )
                t23_runs = _fetch_all(
                    connection,
                    """
                    SELECT environment, portfolio_mode, execution_mode,
                           broker_connected, auto_order_execution,
                           human_approval_required_for_action, outcome, dry_run
                    FROM public.t23_shadow_runs
                    """,
                )
            except Exception as exc:
                t23_query_ok = False
                _append_once(errors, f"PG_T23_CLOSURE_QUERY_ERROR:{type(exc).__name__}")
            if t23_query_ok:
                t23_succeeded_runs = sum(
                    1
                    for row in t23_runs
                    if len(row) >= 8
                    and str(row[0]) == "PROD"
                    and str(row[1]) == "SHADOW"
                    and str(row[2]) == "SHADOW"
                    and bool(row[3]) is False
                    and bool(row[4]) is False
                    and bool(row[5]) is True
                    and str(row[6]) == "SUCCEEDED"
                    and bool(row[7]) is False
                )
                if t19_passed_run_id is None:
                    t23_maturity = "BLOCKED_T19_PREREQUISITE"
                elif schedule_count > 0 and t23_succeeded_runs > 0:
                    t23_maturity = "PROD_SHADOW_AUTOMATED"
                else:
                    t23_maturity = "PROD_SHADOW_MANUAL_READY_FOR_T23"
    except Exception as exc:
        _append_once(errors, f"PG_DATABASE_QUERY_ERROR:{type(exc).__name__}")

    alembic_ok = alembic_versions == (EXPECTED_ALEMBIC_HEAD,)
    triggers_ok = _trigger_rows_ok(trigger_rows)
    grants_ok = _grants_append_only_ok(grant_rows) and not t23_privilege_errors

    if not alembic_ok:
        _append_once(errors, "PG_ALEMBIC_HEAD_INVALID")
    if not triggers_ok:
        _append_once(errors, "PG_APPEND_ONLY_TRIGGERS_INVALID")
    if not grants_ok:
        _append_once(errors, "PG_APP_ROLE_GRANTS_INVALID")
    if non_shadow_rows > 0:
        _append_once(errors, "PG_NON_SHADOW_ROWS_PRESENT")
    if t19_passed_run_id is None:
        _append_once(errors, "T19_PROD_SHADOW_MANUAL_PASSED_MISSING")
    if t23_maturity != "PROD_SHADOW_AUTOMATED":
        maturity_label = t23_maturity or "UNKNOWN"
        _append_once(errors, f"T23_MATURITY_NOT_AUTOMATED:{maturity_label}")

    return Pg18HardeningAudit(
        cluster_root=str(resolved_root),
        pg_running=True,
        database=database,
        app_user=app_user,
        alembic_version=alembic_versions,
        alembic_ok=alembic_ok,
        triggers_count=len(trigger_rows),
        triggers_ok=triggers_ok,
        grants_append_only_ok=grants_ok,
        non_shadow_rows=non_shadow_rows,
        t19_passed_run_id=t19_passed_run_id,
        t19_receipt_sha256=t19_receipt_sha256,
        t23_maturity=t23_maturity,
        t23_succeeded_runs=t23_succeeded_runs,
        errors=tuple(errors),
    )


def build_default_matrix_from_audit(
    pg18_audit: Pg18HardeningAudit | None,
    *,
    automated_checks_passed: bool,
) -> tuple[T24MatrixItem, ...]:
    """Build a complete nine-item matrix from caller-supplied test status and PG18 audit."""

    items: list[T24MatrixItem] = []
    for item_id in MATRIX_ITEM_IDS:
        title = MATRIX_ITEM_TITLES[item_id]
        if item_id != "BYD_PROD_SHADOW_CLOSURE":
            status: MatrixItemStatus = "PASS" if automated_checks_passed else "FAIL"
            evidence: tuple[str, ...] = (
                (_AUTOMATED_EVIDENCE[item_id],) if automated_checks_passed else ()
            )
            caveats: tuple[str, ...] = (
                ()
                if automated_checks_passed
                else ("Caller-supplied automated acceptance checks did not pass.",)
            )
        elif pg18_audit is None:
            status = "NOT_RUN"
            evidence = ()
            caveats = ("Live read-only PG18 hardening audit was not supplied.",)
        elif pg18_audit_ready(pg18_audit):
            status = "PASS"
            evidence = (
                f"PG18 cluster_root={pg18_audit.cluster_root}",
                f"database={pg18_audit.database} app_user={pg18_audit.app_user}",
                f"alembic_version={','.join(pg18_audit.alembic_version)}",
                f"append_only_triggers={pg18_audit.triggers_count}/12",
                f"app_role_append_only_grants={pg18_audit.grants_append_only_ok}",
                f"non_shadow_rows={pg18_audit.non_shadow_rows}",
                f"t19_passed_run_id={pg18_audit.t19_passed_run_id}",
                f"t19_receipt_sha256={pg18_audit.t19_receipt_sha256}",
                f"t23_maturity={pg18_audit.t23_maturity}",
                f"t23_succeeded_runs={pg18_audit.t23_succeeded_runs}",
            )
            caveats = ("Technical verification only; final human sign-off remains pending.",)
        else:
            status = "FAIL"
            evidence = (
                f"PG18 cluster_root={pg18_audit.cluster_root}",
                f"pg_running={pg18_audit.pg_running}",
                f"alembic_ok={pg18_audit.alembic_ok}",
                f"append_only_triggers={pg18_audit.triggers_count}/12",
                f"triggers_ok={pg18_audit.triggers_ok}",
                f"grants_append_only_ok={pg18_audit.grants_append_only_ok}",
                f"non_shadow_rows={pg18_audit.non_shadow_rows}",
                f"t19_passed_run_id={pg18_audit.t19_passed_run_id}",
                f"t23_maturity={pg18_audit.t23_maturity}",
                f"t23_succeeded_runs={pg18_audit.t23_succeeded_runs}",
            )
            caveats = pg18_audit.errors or ("PG18 V1 closure red lines did not all pass.",)
        items.append(
            T24MatrixItem(
                item_id=item_id,
                title=title,
                status=status,
                evidence=evidence,
                caveats=caveats,
            )
        )
    return tuple(items)


def compute_report_sha256(report: T24AcceptanceReport) -> str:
    """Hash the canonical JSON report body while excluding report_sha256 itself."""

    body = report.model_dump(mode="json", exclude={"report_sha256"})
    return _sha256_text(_canonical_json(body))


def evaluate_v1_acceptance_matrix(
    *,
    git_head: str,
    policy: T24GovernancePolicy | None = None,
    items: Sequence[T24MatrixItem],
    pg18_audit: Pg18HardeningAudit | None = None,
    evaluated_at: datetime | None = None,
) -> T24AcceptanceReport:
    """Evaluate the frozen V1 matrix and always leave human sign-off pending."""

    matrix = tuple(items)
    effective_policy = policy if policy is not None else T24GovernancePolicy()
    evaluated = evaluated_at if evaluated_at is not None else datetime.now(UTC)
    passed_count = sum(item.status == "PASS" for item in matrix)
    failed_count = sum(item.status == "FAIL" for item in matrix)
    not_run_count = sum(item.status == "NOT_RUN" for item in matrix)
    provisional = T24AcceptanceReport(
        evaluated_at=evaluated,
        git_head=git_head,
        policy=effective_policy,
        items=matrix,
        passed_count=passed_count,
        failed_count=failed_count,
        not_run_count=not_run_count,
        technical_verdict=expected_technical_verdict(matrix, pg18_audit),
        signoff_status="PENDING_USER_SIGNOFF",
        pg18_audit=pg18_audit,
        report_sha256="",
    )
    return provisional.model_copy(update={"report_sha256": compute_report_sha256(provisional)})
