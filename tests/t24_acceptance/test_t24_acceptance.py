"""Offline deterministic acceptance tests for T24 V1 hardening verification."""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import Any, cast

import psycopg
import pytest
from pydantic import ValidationError

from trading_system import cli as cli_module
from trading_system import t24_acceptance_cli
from trading_system.t24_acceptance import verifier as verifier_module
from trading_system.t24_acceptance.contracts import (
    MATRIX_ITEM_IDS,
    MATRIX_ITEM_TITLES,
    MatrixItemId,
    MatrixItemStatus,
    Pg18HardeningAudit,
    T24AcceptanceReport,
    T24GovernancePolicy,
    T24MatrixItem,
)
from trading_system.t24_acceptance.verifier import (
    build_default_matrix_from_audit,
    compute_report_sha256,
    evaluate_v1_acceptance_matrix,
    inspect_prod_shadow_pg18,
)

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
GIT_HEAD = "f751d85cd16b3f1ccc4886b6672aa7fcb96d110f"

T24_TABLES = (
    "t19_runs",
    "t19_gate_artifacts",
    "t19_gate_decisions",
    "t23_schedules",
    "t23_schedule_state_events",
    "t23_shadow_runs",
)

GATES = (
    "GATE_1_EVIDENCE",
    "GATE_2_RESEARCH",
    "GATE_3_DECISION_PLAN",
    "GATE_4_ACTION_LEDGER",
)

T19_RUN_ID = "t19-20261215131712-ed8fc5bb"
PDF_SHA256 = "1" * 64
ARTIFACT_SHAS = {gate: hashlib.sha256(f"artifact:{gate}".encode()).hexdigest() for gate in GATES}
TRIGGER_ROWS: tuple[tuple[Any, ...], ...] = (
    ("t19_runs", "trg_t19_runs_no_mutation", 27, "O", "public", "t19_reject_mutation"),
    ("t19_runs", "trg_t19_runs_no_truncate", 34, "O", "public", "t19_reject_mutation"),
    (
        "t19_gate_artifacts",
        "trg_t19_gate_artifacts_no_mutation",
        27,
        "O",
        "public",
        "t19_reject_mutation",
    ),
    (
        "t19_gate_artifacts",
        "trg_t19_gate_artifacts_no_truncate",
        34,
        "O",
        "public",
        "t19_reject_mutation",
    ),
    (
        "t19_gate_decisions",
        "trg_t19_gate_decisions_no_mutation",
        27,
        "O",
        "public",
        "t19_reject_mutation",
    ),
    (
        "t19_gate_decisions",
        "trg_t19_gate_decisions_no_truncate",
        34,
        "O",
        "public",
        "t19_reject_mutation",
    ),
    ("t23_schedules", "trg_t23_schedules_no_mutation", 27, "O", "public", "t23_reject_mutation"),
    ("t23_schedules", "trg_t23_schedules_no_truncate", 34, "O", "public", "t23_reject_mutation"),
    (
        "t23_schedule_state_events",
        "trg_t23_schedule_state_events_no_mutation",
        27,
        "O",
        "public",
        "t23_reject_mutation",
    ),
    (
        "t23_schedule_state_events",
        "trg_t23_schedule_state_events_no_truncate",
        34,
        "O",
        "public",
        "t23_reject_mutation",
    ),
    (
        "t23_shadow_runs",
        "trg_t23_shadow_runs_no_mutation",
        27,
        "O",
        "public",
        "t23_reject_mutation",
    ),
    (
        "t23_shadow_runs",
        "trg_t23_shadow_runs_no_truncate",
        34,
        "O",
        "public",
        "t23_reject_mutation",
    ),
)


def _item(item_id: MatrixItemId, status: MatrixItemStatus) -> T24MatrixItem:
    return T24MatrixItem(
        item_id=item_id,
        title=MATRIX_ITEM_TITLES[item_id],
        status=status,
        evidence=("synthetic evidence",) if status != "NOT_RUN" else (),
        caveats=(),
    )


def _matrix(
    status: MatrixItemStatus = "PASS",
    *,
    overrides: Mapping[MatrixItemId, MatrixItemStatus] | None = None,
) -> tuple[T24MatrixItem, ...]:
    return tuple(
        _item(item_id, overrides[item_id] if overrides and item_id in overrides else status)
        for item_id in MATRIX_ITEM_IDS
    )


def _audit(**overrides: Any) -> Pg18HardeningAudit:
    payload: dict[str, Any] = {
        "cluster_root": "D:/synthetic-t24-pg18",
        "pg_running": True,
        "database": "ai_investment_prod",
        "app_user": "ts_prod",
        "alembic_version": ("0026_scheduler",),
        "alembic_ok": True,
        "triggers_count": 12,
        "triggers_ok": True,
        "grants_append_only_ok": True,
        "non_shadow_rows": 0,
        "t19_passed_run_id": T19_RUN_ID,
        "t19_receipt_sha256": "b" * 64,
        "t23_maturity": "PROD_SHADOW_AUTOMATED",
        "t23_succeeded_runs": 2,
        "errors": (),
    }
    payload.update(overrides)
    return Pg18HardeningAudit.model_validate(payload)


def _report(
    *,
    items: Sequence[T24MatrixItem] | None = None,
    audit: Pg18HardeningAudit | None = None,
    evaluated_at: datetime = NOW,
) -> T24AcceptanceReport:
    return evaluate_v1_acceptance_matrix(
        git_head=GIT_HEAD,
        items=tuple(items) if items is not None else _matrix(),
        pg18_audit=audit,
        evaluated_at=evaluated_at,
    )


def _t19_receipt_sha() -> str:
    decisions = [
        {
            "gate": gate,
            "event_id": f"event-{index}",
            "verdict": "APPROVE",
            "reviewer": "tanghulu",
            "artifact_sha256": ARTIFACT_SHAS[gate],
        }
        for index, gate in enumerate(GATES, start=1)
    ]
    body = {
        "run_id": T19_RUN_ID,
        "pdf_sha256": PDF_SHA256,
        "artifacts": {gate: ARTIFACT_SHAS[gate] for gate in GATES},
        "decisions": decisions,
    }
    encoded = json.dumps(
        body,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _green_rows() -> dict[str, list[tuple[Any, ...]]]:
    grants = [(table, privilege) for table in T24_TABLES for privilege in ("INSERT", "SELECT")]
    decisions = [
        (T19_RUN_ID, f"event-{index}", gate, "APPROVE", "tanghulu", ARTIFACT_SHAS[gate])
        for index, gate in enumerate(GATES, start=1)
    ]
    artifacts = [(T19_RUN_ID, gate, ARTIFACT_SHAS[gate]) for gate in GATES]
    return {
        "alembic": [("0026_scheduler",)],
        "triggers": list(TRIGGER_ROWS),
        "grants": grants,
        "non_shadow": [(0, 0)],
        "t19_runs": [(T19_RUN_ID, "PROD", "SHADOW", "SHADOW", "HUMAN", PDF_SHA256)],
        "t19_artifacts": artifacts,
        "t19_decisions": decisions,
        "t23_schedules": [(1,)],
        "t23_runs": [
            ("PROD", "SHADOW", "SHADOW", False, False, True, "SUCCEEDED", False),
            ("PROD", "SHADOW", "SHADOW", False, False, True, "SUCCEEDED", False),
        ],
    }


class _FakeResult:
    def __init__(self, rows: Sequence[tuple[Any, ...]]) -> None:
        self._rows = list(rows)

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class _FakeConnection:
    def __init__(self, rows: Mapping[str, Sequence[tuple[Any, ...]]]) -> None:
        self._rows = rows
        self.queries: list[str] = []

    def __enter__(self) -> _FakeConnection:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        del exc_type, exc, tb

    def execute(self, query: str, params: Sequence[Any] | None = None) -> _FakeResult:
        del params
        self.queries.append(query)
        normalized = " ".join(query.split())
        if "information_schema.role_table_grants" in normalized:
            key = "grants"
        elif "FROM pg_trigger t" in normalized:
            key = "triggers"
        elif "portfolio_mode <> 'SHADOW'" in normalized:
            key = "non_shadow"
        elif "FROM public.alembic_version" in normalized:
            key = "alembic"
        elif "FROM public.t19_runs" in normalized:
            key = "t19_runs"
        elif "FROM public.t19_gate_artifacts" in normalized:
            key = "t19_artifacts"
        elif "FROM public.t19_gate_decisions" in normalized:
            key = "t19_decisions"
        elif "FROM public.t23_schedules" in normalized:
            key = "t23_schedules"
        elif "FROM public.t23_shadow_runs" in normalized:
            key = "t23_runs"
        else:
            raise AssertionError(f"Unexpected query: {normalized}")
        return _FakeResult(self._rows[key])


def _green_status(cluster_root: Path) -> dict[str, Any]:
    return {
        "cluster_root": str(cluster_root),
        "host": "127.0.0.1",
        "port": 63373,
        "database": "ai_investment_prod",
        "app_user": "ts_prod",
        "environment": "PROD",
        "running": True,
        "database_reachable": True,
        "current_database": "ai_investment_prod",
        "current_user": "ts_prod",
        "server_version": "PostgreSQL 18.6 on x86_64-pc-windows-msvc",
        "alembic_version": ["0026_scheduler"],
        "t19_runs_count": 1,
    }


def _green_t23_probe() -> dict[str, Any]:
    return {
        "ready": True,
        "missing_tables": [],
        "missing_triggers": [],
        "privilege_errors": [],
    }


def _prepare_inspect(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    rows: dict[str, list[tuple[Any, ...]]] | None = None,
    status_overrides: Mapping[str, Any] | None = None,
    t23_overrides: Mapping[str, Any] | None = None,
) -> tuple[Path, dict[str, list[tuple[Any, ...]]], _FakeConnection]:
    cluster_root = tmp_path / "pg18-cluster"
    cluster_root.mkdir()
    (cluster_root / ".app-password").write_text("synthetic-test-only-password", encoding="utf-8")
    actual_rows = rows if rows is not None else _green_rows()
    status = _green_status(cluster_root)
    if status_overrides:
        status.update(status_overrides)
    t23_probe = _green_t23_probe()
    if t23_overrides:
        t23_probe.update(t23_overrides)
    connection = _FakeConnection(actual_rows)
    monkeypatch.setattr(verifier_module, "prod_shadow_cluster_status", lambda _root: status)
    monkeypatch.setattr(verifier_module, "t23_cluster_schema_ready", lambda _root: t23_probe)

    def fake_connect(**kwargs: Any) -> _FakeConnection:
        del kwargs
        return connection

    monkeypatch.setattr(psycopg, "connect", fake_connect)
    return cluster_root, actual_rows, connection


def _invoke_cli(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: Sequence[str],
) -> tuple[int, dict[str, Any], str]:
    monkeypatch.setattr(sys, "argv", list(argv))
    exit_code = cli_module.main()
    captured = capsys.readouterr()
    text = captured.out.strip()
    parsed: object = json.loads(text)
    assert isinstance(parsed, dict)
    return exit_code, cast(dict[str, Any], parsed), text


def test_governance_policy_defaults_are_permanently_locked() -> None:
    policy = T24GovernancePolicy()
    assert policy.corporate_action_source == "CNINFO_OFFICIAL_NOTICE_MANUAL_FAIL_CLOSED"
    assert policy.held_fill_disposition_authority == "HUMAN_ONLY_EXPLICIT_REASON"
    assert policy.designated_human_operator == "tanghulu"
    assert policy.broker_connected is False
    assert policy.paper_live_enabled is False
    assert policy.investment_value == "UNKNOWN"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("broker_connected", True),
        ("paper_live_enabled", True),
        ("corporate_action_source", "ADJUSTMENT_FACTOR_AUTO_REWRITE"),
        ("held_fill_disposition_authority", "AUTOMATIC_SCHEDULER"),
        ("investment_value", "VALIDATED_RETURN"),
        ("designated_human_operator", ""),
    ],
)
def test_governance_policy_rejects_unsafe_inputs(field: str, value: Any) -> None:
    with pytest.raises(ValidationError):
        T24GovernancePolicy.model_validate({field: value})


def test_governance_policy_forbids_extra_fields() -> None:
    with pytest.raises(ValidationError):
        T24GovernancePolicy.model_validate({"allow_live_trading": True})


def test_governance_policy_model_copy_cannot_enable_broker_or_paper_live() -> None:
    policy = T24GovernancePolicy()
    with pytest.raises(ValidationError):
        policy.model_copy(update={"broker_connected": True})
    with pytest.raises(ValidationError):
        policy.model_copy(update={"paper_live_enabled": True})


def test_governance_policy_model_construct_cannot_bypass_locked_fields() -> None:
    broker_payload: dict[str, Any] = {"broker_connected": True}
    paper_payload: dict[str, Any] = {"paper_live_enabled": True}
    with pytest.raises(ValidationError):
        T24GovernancePolicy.model_construct(**broker_payload)
    with pytest.raises(ValidationError):
        T24GovernancePolicy.model_construct(**paper_payload)


def test_matrix_item_strict_tuple_and_extra_field_rules() -> None:
    with pytest.raises(ValidationError):
        T24MatrixItem.model_validate(
            {
                "item_id": "PIT_REPLAY",
                "title": "PIT",
                "status": "PASS",
                "evidence": ["list-is-not-a-tuple"],
            }
        )
    with pytest.raises(ValidationError):
        T24MatrixItem.model_validate(
            {
                "item_id": "PIT_REPLAY",
                "title": "PIT",
                "status": "PASS",
                "evidence": ("ok",),
                "unexpected": "forbidden",
            }
        )
    with pytest.raises(ValidationError):
        T24MatrixItem.model_validate(
            {
                "item_id": "NOT_A_MATRIX_ITEM",
                "title": "PIT",
                "status": "PASS",
                "evidence": ("ok",),
            }
        )


def test_evaluate_forces_pending_user_signoff_even_when_all_pass() -> None:
    report = _report(audit=_audit())
    assert report.technical_verdict == "TECHNICAL_MATRIX_PASSED"
    assert report.signoff_status == "PENDING_USER_SIGNOFF"


def test_evaluate_api_has_no_signoff_override_parameter() -> None:
    import inspect

    assert "signoff_status" not in inspect.signature(evaluate_v1_acceptance_matrix).parameters


def test_report_rejects_forged_signed_off_literal() -> None:
    payload = _report().model_dump()
    payload["signoff_status"] = "SIGNED_OFF"
    with pytest.raises(ValidationError):
        T24AcceptanceReport.model_validate(payload)


def test_report_model_copy_cannot_forge_signed_off() -> None:
    report = _report(audit=_audit())
    with pytest.raises(ValidationError):
        report.model_copy(update={"signoff_status": "SIGNED_OFF"})


def test_report_model_construct_cannot_forge_signed_off() -> None:
    payload = _report(audit=_audit()).model_dump()
    payload["signoff_status"] = "SIGNED_OFF"
    with pytest.raises(ValidationError):
        T24AcceptanceReport.model_construct(**payload)


def test_matrix_missing_item_is_rejected() -> None:
    items = _matrix()
    with pytest.raises(ValidationError):
        _report(items=items[:-1])


def test_matrix_duplicate_item_is_rejected() -> None:
    items = _matrix()
    duplicated = (*items[:-1], items[0])
    with pytest.raises(ValidationError):
        _report(items=duplicated)


def test_report_counts_must_match_items() -> None:
    payload = _report().model_dump()
    payload["passed_count"] = 8
    with pytest.raises(ValidationError):
        T24AcceptanceReport.model_validate(payload)


def test_report_technical_verdict_cannot_contradict_matrix() -> None:
    payload = _report().model_dump()
    payload["technical_verdict"] = "FAILED"
    with pytest.raises(ValidationError):
        T24AcceptanceReport.model_validate(payload)


def test_evaluate_all_pass_without_pg18_audit_is_technically_passed() -> None:
    report = _report()
    assert report.technical_verdict == "TECHNICAL_MATRIX_PASSED"
    assert (report.passed_count, report.failed_count, report.not_run_count) == (9, 0, 0)


def test_evaluate_all_pass_with_green_pg18_audit_is_technically_passed() -> None:
    report = _report(audit=_audit())
    assert report.technical_verdict == "TECHNICAL_MATRIX_PASSED"
    assert report.pg18_audit is not None


def test_evaluate_not_run_item_is_incomplete() -> None:
    items = _matrix(overrides={"BYD_PROD_SHADOW_CLOSURE": "NOT_RUN"})
    report = _report(items=items)
    assert report.technical_verdict == "INCOMPLETE"
    assert (report.passed_count, report.failed_count, report.not_run_count) == (8, 0, 1)


def test_evaluate_failed_item_is_failed() -> None:
    items = _matrix(overrides={"SECRET_LEAKAGE": "FAIL"})
    report = _report(items=items)
    assert report.technical_verdict == "FAILED"
    assert (report.passed_count, report.failed_count, report.not_run_count) == (8, 1, 0)


def test_pg18_non_shadow_rows_forces_failed_even_with_all_items_pass() -> None:
    report = _report(audit=_audit(non_shadow_rows=1))
    assert report.technical_verdict == "FAILED"


def test_pg18_bad_grants_forces_failed_even_with_all_items_pass() -> None:
    report = _report(audit=_audit(grants_append_only_ok=False))
    assert report.technical_verdict == "FAILED"


def test_pg18_bad_triggers_forces_failed_even_with_all_items_pass() -> None:
    report = _report(audit=_audit(triggers_ok=False, triggers_count=11))
    assert report.technical_verdict == "FAILED"


def test_pg18_hard_violation_overrides_not_run_to_failed() -> None:
    items = _matrix(overrides={"BYD_PROD_SHADOW_CLOSURE": "NOT_RUN"})
    report = _report(items=items, audit=_audit(non_shadow_rows=2))
    assert report.technical_verdict == "FAILED"


def test_pg18_alembic_failure_without_hard_violation_is_incomplete() -> None:
    report = _report(audit=_audit(alembic_ok=False, alembic_version=("0025_learning_review",)))
    assert report.technical_verdict == "INCOMPLETE"


def test_pg18_not_running_with_flags_marked_true_is_incomplete() -> None:
    report = _report(audit=_audit(pg_running=False))
    assert report.technical_verdict == "INCOMPLETE"


def test_pg18_missing_t19_pass_is_incomplete() -> None:
    report = _report(audit=_audit(t19_passed_run_id=None, t19_receipt_sha256=None))
    assert report.technical_verdict == "INCOMPLETE"


def test_pg18_t23_not_automated_is_incomplete() -> None:
    report = _report(
        audit=_audit(
            t23_maturity="PROD_SHADOW_MANUAL_READY_FOR_T23",
            t23_succeeded_runs=0,
        )
    )
    assert report.technical_verdict == "INCOMPLETE"


def test_pg18_errors_make_audit_not_ready() -> None:
    report = _report(audit=_audit(errors=("PG_WARNING_NOT_CLEARED",)))
    assert report.technical_verdict == "INCOMPLETE"


def test_evaluated_at_must_be_timezone_aware() -> None:
    with pytest.raises(ValidationError):
        _report(evaluated_at=datetime(2026, 12, 20, 12, 0))


def test_report_sha256_is_deterministic_for_equal_inputs() -> None:
    first = _report(audit=_audit())
    second = _report(audit=_audit())
    assert first.report_sha256 == second.report_sha256
    assert compute_report_sha256(first) == first.report_sha256


def test_report_sha256_changes_when_evaluated_at_or_status_changes() -> None:
    baseline = _report(audit=_audit())
    later = _report(audit=_audit(), evaluated_at=NOW + timedelta(seconds=1))
    changed_items = _matrix(overrides={"PIT_REPLAY": "FAIL"})
    changed = _report(items=changed_items, audit=_audit())
    assert baseline.report_sha256 != later.report_sha256
    assert baseline.report_sha256 != changed.report_sha256


def test_build_default_matrix_without_pg18_audit_is_complete_but_incomplete_verdict() -> None:
    items = build_default_matrix_from_audit(None, automated_checks_passed=True)
    report = _report(items=items)
    assert len(items) == 9
    assert items[-1].item_id == "BYD_PROD_SHADOW_CLOSURE"
    assert items[-1].status == "NOT_RUN"
    assert report.technical_verdict == "INCOMPLETE"


def test_build_default_matrix_with_green_audit_passes_all_nine() -> None:
    audit = _audit()
    items = build_default_matrix_from_audit(audit, automated_checks_passed=True)
    report = _report(items=items, audit=audit)
    assert all(item.status == "PASS" for item in items)
    assert report.technical_verdict == "TECHNICAL_MATRIX_PASSED"
    assert any(T19_RUN_ID in entry for entry in items[-1].evidence)


def test_build_default_matrix_with_bad_audit_fails_byd_item() -> None:
    audit = _audit(non_shadow_rows=1, errors=("PG_NON_SHADOW_ROWS_PRESENT",))
    items = build_default_matrix_from_audit(audit, automated_checks_passed=True)
    report = _report(items=items, audit=audit)
    assert items[-1].status == "FAIL"
    assert report.technical_verdict == "FAILED"


def test_build_default_matrix_with_failed_automated_checks_fails_eight_items() -> None:
    items = build_default_matrix_from_audit(None, automated_checks_passed=False)
    report = _report(items=items)
    assert [item.status for item in items[:-1]] == ["FAIL"] * 8
    assert items[-1].status == "NOT_RUN"
    assert report.technical_verdict == "FAILED"


def test_inspect_pg18_green_snapshot_is_fully_read_only(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    cluster_root, _rows, connection = _prepare_inspect(monkeypatch, tmp_path)
    audit = inspect_prod_shadow_pg18(cluster_root, tmp_path / "storage")
    assert audit.pg_running is True
    assert audit.database == "ai_investment_prod"
    assert audit.app_user == "ts_prod"
    assert audit.alembic_version == ("0026_scheduler",)
    assert audit.alembic_ok is True
    assert audit.triggers_count == 12
    assert audit.triggers_ok is True
    assert audit.grants_append_only_ok is True
    assert audit.non_shadow_rows == 0
    assert audit.t19_passed_run_id == T19_RUN_ID
    assert audit.t19_receipt_sha256 == _t19_receipt_sha()
    assert audit.t23_maturity == "PROD_SHADOW_AUTOMATED"
    assert audit.t23_succeeded_runs == 2
    assert audit.errors == ()
    assert connection.queries
    assert all(query.lstrip().upper().startswith("SELECT") for query in connection.queries)


def test_inspect_pg18_offline_cluster_degrades_without_connecting(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    cluster_root = tmp_path / "offline-cluster"
    cluster_root.mkdir()
    status = {
        "cluster_root": str(cluster_root),
        "host": "127.0.0.1",
        "port": 63373,
        "database": "ai_investment_prod",
        "app_user": "ts_prod",
        "environment": "PROD",
        "running": False,
        "database_reachable": False,
    }
    monkeypatch.setattr(verifier_module, "prod_shadow_cluster_status", lambda _root: status)

    def fail_connect(**kwargs: Any) -> None:
        del kwargs
        raise AssertionError("offline cluster must not trigger a connection")

    monkeypatch.setattr(psycopg, "connect", fail_connect)
    audit = inspect_prod_shadow_pg18(cluster_root, tmp_path / "storage")
    assert audit.pg_running is False
    assert audit.database == "ai_investment_prod"
    assert audit.app_user == "ts_prod"
    assert audit.triggers_ok is False
    assert audit.errors == ("PG_NOT_RUNNING",)


def test_inspect_pg18_status_exception_degrades_gracefully(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    cluster_root = tmp_path / "broken-cluster"
    cluster_root.mkdir()

    def fail_status(_root: Path) -> dict[str, Any]:
        raise RuntimeError("cluster metadata unavailable")

    monkeypatch.setattr(verifier_module, "prod_shadow_cluster_status", fail_status)
    audit = inspect_prod_shadow_pg18(cluster_root, tmp_path / "storage")
    assert audit.pg_running is False
    assert audit.errors == ("PG_STATUS_UNAVAILABLE:RuntimeError",)


def test_inspect_pg18_unreachable_database_degrades_gracefully(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    cluster_root = tmp_path / "unreachable-cluster"
    cluster_root.mkdir()
    status = {
        "cluster_root": str(cluster_root),
        "host": "127.0.0.1",
        "port": 63373,
        "database": "ai_investment_prod",
        "app_user": "ts_prod",
        "environment": "PROD",
        "running": True,
        "database_reachable": False,
        "database_error": "OperationalError",
        "current_database": "ai_investment_prod",
        "current_user": "ts_prod",
    }
    monkeypatch.setattr(verifier_module, "prod_shadow_cluster_status", lambda _root: status)
    audit = inspect_prod_shadow_pg18(cluster_root, tmp_path / "storage")
    assert audit.pg_running is True
    assert audit.errors == ("PG_DATABASE_UNREACHABLE:OperationalError",)


def test_inspect_pg18_missing_trigger_is_reported(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    rows = _green_rows()
    rows["triggers"] = rows["triggers"][:-1]
    cluster_root, _rows, _connection = _prepare_inspect(monkeypatch, tmp_path, rows=rows)
    audit = inspect_prod_shadow_pg18(cluster_root, tmp_path / "storage")
    assert audit.triggers_count == 11
    assert audit.triggers_ok is False
    assert "PG_APPEND_ONLY_TRIGGERS_INVALID" in audit.errors


def test_inspect_pg18_extra_delete_grant_is_reported(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    rows = _green_rows()
    rows["grants"].append(("t19_runs", "DELETE"))
    cluster_root, _rows, _connection = _prepare_inspect(monkeypatch, tmp_path, rows=rows)
    audit = inspect_prod_shadow_pg18(cluster_root, tmp_path / "storage")
    assert audit.grants_append_only_ok is False
    assert "PG_APP_ROLE_GRANTS_INVALID" in audit.errors


def test_inspect_pg18_non_shadow_rows_are_reported(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    rows = _green_rows()
    rows["non_shadow"] = [(1, 2)]
    cluster_root, _rows, _connection = _prepare_inspect(monkeypatch, tmp_path, rows=rows)
    audit = inspect_prod_shadow_pg18(cluster_root, tmp_path / "storage")
    assert audit.non_shadow_rows == 3
    assert "PG_NON_SHADOW_ROWS_PRESENT" in audit.errors


def test_inspect_pg18_wrong_alembic_head_is_reported(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    rows = _green_rows()
    rows["alembic"] = [("0025_learning_review",)]
    cluster_root, _rows, _connection = _prepare_inspect(monkeypatch, tmp_path, rows=rows)
    audit = inspect_prod_shadow_pg18(cluster_root, tmp_path / "storage")
    assert audit.alembic_version == ("0025_learning_review",)
    assert audit.alembic_ok is False
    assert "PG_ALEMBIC_HEAD_INVALID" in audit.errors


def test_inspect_pg18_t19_rejected_run_blocks_t23_maturity(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    rows = _green_rows()
    run_id, event_id, gate, _verdict, reviewer, artifact_sha = rows["t19_decisions"][-1]
    rows["t19_decisions"][-1] = (run_id, event_id, gate, "REJECT", reviewer, artifact_sha)
    cluster_root, _rows, _connection = _prepare_inspect(monkeypatch, tmp_path, rows=rows)
    audit = inspect_prod_shadow_pg18(cluster_root, tmp_path / "storage")
    assert audit.t19_passed_run_id is None
    assert audit.t19_receipt_sha256 is None
    assert audit.t23_maturity == "BLOCKED_T19_PREREQUISITE"
    assert "T19_PROD_SHADOW_MANUAL_PASSED_MISSING" in audit.errors


def test_inspect_pg18_t19_missing_artifact_blocks_closure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    rows = _green_rows()
    rows["t19_artifacts"] = rows["t19_artifacts"][:-1]
    cluster_root, _rows, _connection = _prepare_inspect(monkeypatch, tmp_path, rows=rows)
    audit = inspect_prod_shadow_pg18(cluster_root, tmp_path / "storage")
    assert audit.t19_passed_run_id is None
    assert audit.t23_maturity == "BLOCKED_T19_PREREQUISITE"


def test_inspect_pg18_t23_without_schedule_reports_manual_ready(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    rows = _green_rows()
    rows["t23_schedules"] = [(0,)]
    cluster_root, _rows, _connection = _prepare_inspect(monkeypatch, tmp_path, rows=rows)
    audit = inspect_prod_shadow_pg18(cluster_root, tmp_path / "storage")
    assert audit.t23_maturity == "PROD_SHADOW_MANUAL_READY_FOR_T23"
    assert "T23_MATURITY_NOT_AUTOMATED:PROD_SHADOW_MANUAL_READY_FOR_T23" in audit.errors


def test_inspect_pg18_t23_without_successful_run_reports_manual_ready(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    rows = _green_rows()
    rows["t23_runs"] = [("PROD", "SHADOW", "SHADOW", False, False, True, "FAILED", False)]
    cluster_root, _rows, _connection = _prepare_inspect(monkeypatch, tmp_path, rows=rows)
    audit = inspect_prod_shadow_pg18(cluster_root, tmp_path / "storage")
    assert audit.t23_succeeded_runs == 0
    assert audit.t23_maturity == "PROD_SHADOW_MANUAL_READY_FOR_T23"


def test_inspect_pg18_t23_schema_probe_failure_is_reported(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    cluster_root, _rows, _connection = _prepare_inspect(
        monkeypatch,
        tmp_path,
        t23_overrides={
            "ready": False,
            "missing_triggers": ["trg_t23_shadow_runs_no_truncate"],
        },
    )
    audit = inspect_prod_shadow_pg18(cluster_root, tmp_path / "storage")
    assert "T23_SCHEMA_NOT_READY" in audit.errors
    assert any("trg_t23_shadow_runs_no_truncate" in error for error in audit.errors)


def test_inspect_pg18_t23_schema_probe_exception_is_graceful(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    cluster_root = tmp_path / "pg18-cluster"
    cluster_root.mkdir()
    (cluster_root / ".app-password").write_text("synthetic-test-only-password", encoding="utf-8")
    rows = _green_rows()
    connection = _FakeConnection(rows)
    monkeypatch.setattr(
        verifier_module,
        "prod_shadow_cluster_status",
        lambda _root: _green_status(cluster_root),
    )

    def fail_schema(_root: Path) -> dict[str, Any]:
        raise RuntimeError("schema probe failed")

    monkeypatch.setattr(verifier_module, "t23_cluster_schema_ready", fail_schema)

    def fake_connect(**kwargs: Any) -> _FakeConnection:
        del kwargs
        return connection

    monkeypatch.setattr(psycopg, "connect", fake_connect)
    audit = inspect_prod_shadow_pg18(cluster_root, tmp_path / "storage")
    assert "T23_SCHEMA_PROBE_ERROR:RuntimeError" in audit.errors
    assert audit.t19_passed_run_id == T19_RUN_ID


def test_inspect_pg18_database_connection_exception_is_graceful(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    cluster_root = tmp_path / "pg18-cluster"
    cluster_root.mkdir()
    (cluster_root / ".app-password").write_text("synthetic-test-only-password", encoding="utf-8")
    monkeypatch.setattr(
        verifier_module,
        "prod_shadow_cluster_status",
        lambda _root: _green_status(cluster_root),
    )
    monkeypatch.setattr(
        verifier_module,
        "t23_cluster_schema_ready",
        lambda _root: _green_t23_probe(),
    )

    def fail_connect(**kwargs: Any) -> None:
        del kwargs
        raise RuntimeError("database connection failed")

    monkeypatch.setattr(psycopg, "connect", fail_connect)
    audit = inspect_prod_shadow_pg18(cluster_root, tmp_path / "storage")
    assert audit.pg_running is True
    assert audit.triggers_ok is False
    assert audit.grants_append_only_ok is False
    assert "PG_DATABASE_QUERY_ERROR:RuntimeError" in audit.errors


def test_inspect_pg18_non_prod_environment_is_reported(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    cluster_root, _rows, _connection = _prepare_inspect(
        monkeypatch,
        tmp_path,
        status_overrides={
            "environment": "TEST",
            "database": "ai_investment_test",
            "app_user": "ts_test",
            "current_database": "ai_investment_test",
            "current_user": "ts_test",
        },
    )
    audit = inspect_prod_shadow_pg18(cluster_root, tmp_path / "storage")
    assert "PG_ENVIRONMENT_NOT_PROD" in audit.errors


def test_cli_skip_pg_probe_outputs_complete_matrix_and_exits_zero(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code, payload, _text = _invoke_cli(
        monkeypatch,
        capsys,
        ["system", "t24-v1-acceptance-check", "--skip-pg-probe"],
    )
    items = cast(list[dict[str, Any]], payload["items"])
    assert exit_code == 0
    assert len(items) == 9
    assert payload["technical_verdict"] == "INCOMPLETE"
    assert payload["signoff_status"] == "PENDING_USER_SIGNOFF"
    assert payload["passed_count"] == 8
    assert payload["not_run_count"] == 1
    assert items[-1]["item_id"] == "BYD_PROD_SHADOW_CLOSURE"
    assert items[-1]["status"] == "NOT_RUN"


def test_cli_skip_pg_probe_never_calls_live_pg_inspector(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail_inspect(_cluster_root: Path, _storage_root: Path) -> Pg18HardeningAudit:
        raise AssertionError("--skip-pg-probe must not call inspect_prod_shadow_pg18")

    monkeypatch.setattr(t24_acceptance_cli, "inspect_prod_shadow_pg18", fail_inspect)
    exit_code, payload, _text = _invoke_cli(
        monkeypatch,
        capsys,
        ["system", "t24-v1-acceptance-check", "--skip-pg-probe"],
    )
    assert exit_code == 0
    assert payload["technical_verdict"] == "INCOMPLETE"


def test_cli_json_is_reproducible_with_fixed_clock(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("SOURCE_DATE_EPOCH", str(int(NOW.timestamp())))
    monkeypatch.setattr(t24_acceptance_cli, "_current_git_head", lambda _repo: GIT_HEAD)
    first_code, _first_payload, first_text = _invoke_cli(
        monkeypatch,
        capsys,
        ["system", "t24-v1-acceptance-check", "--skip-pg-probe"],
    )
    second_code, _second_payload, second_text = _invoke_cli(
        monkeypatch,
        capsys,
        ["system", "t24-v1-acceptance-check", "--skip-pg-probe"],
    )
    assert first_code == 0
    assert second_code == 0
    assert first_text == second_text


def test_cli_live_green_audit_returns_zero_without_real_database(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        t24_acceptance_cli,
        "inspect_prod_shadow_pg18",
        lambda _cluster_root, _storage_root: _audit(),
    )
    cluster_root = tmp_path / "synthetic-pg-cluster"
    cluster_root.mkdir()
    exit_code, payload, _text = _invoke_cli(
        monkeypatch,
        capsys,
        [
            "system",
            "t24-v1-acceptance-check",
            "--pg-cluster-dir",
            str(cluster_root),
            "--storage-root",
            str(tmp_path / "synthetic-storage"),
        ],
    )
    assert exit_code == 0
    assert payload["technical_verdict"] == "TECHNICAL_MATRIX_PASSED"
    assert payload["signoff_status"] == "PENDING_USER_SIGNOFF"
    assert payload["passed_count"] == 9


def test_cli_live_failed_audit_returns_two(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    failed_audit = _audit(
        triggers_ok=False,
        triggers_count=11,
        errors=("PG_APPEND_ONLY_TRIGGERS_INVALID",),
    )
    monkeypatch.setattr(
        t24_acceptance_cli,
        "inspect_prod_shadow_pg18",
        lambda _cluster_root, _storage_root: failed_audit,
    )
    cluster_root = tmp_path / "synthetic-pg-cluster"
    cluster_root.mkdir()
    exit_code, payload, _text = _invoke_cli(
        monkeypatch,
        capsys,
        [
            "system",
            "t24-v1-acceptance-check",
            "--pg-cluster-dir",
            str(cluster_root),
        ],
    )
    assert exit_code == 2
    assert payload["technical_verdict"] == "FAILED"
    assert payload["signoff_status"] == "PENDING_USER_SIGNOFF"


def test_cli_requires_pg_cluster_dir_without_skip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "argv", ["system", "t24-v1-acceptance-check"])
    with pytest.raises(SystemExit) as exc_info:
        cli_module.main()
    assert exc_info.value.code == 2


def test_cli_rejects_signoff_override_option(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "system",
            "t24-v1-acceptance-check",
            "--skip-pg-probe",
            "--signoff-status",
            "SIGNED_OFF",
        ],
    )
    with pytest.raises(SystemExit) as exc_info:
        cli_module.main()
    assert exc_info.value.code == 2
