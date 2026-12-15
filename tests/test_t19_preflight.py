"""Offline contract tests for the T19 Phase-1 read-only preflight."""

from __future__ import annotations

import hashlib
import inspect
import re
from datetime import UTC, datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import pytest
from reportlab.lib.pagesizes import A4  # type: ignore[import-untyped]
from reportlab.pdfbase import pdfmetrics  # type: ignore[import-untyped]
from reportlab.pdfbase.cidfonts import UnicodeCIDFont  # type: ignore[import-untyped]
from reportlab.pdfgen import canvas  # type: ignore[import-untyped]

from trading_system.de.market_feed_contracts import FeedQuoteSnapshot
from trading_system.t19_shadow import preflight
from trading_system.t19_shadow.preflight import (
    POSTGRES_T19_SCHEMA_DDL,
    PreflightCheckItem,
    T19ProdPreflightReport,
    T19StoreProtocol,
    run_t19_prod_preflight,
)
from trading_system.t19_shadow.store import T19ShadowStore

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXED_NOW = datetime(2026, 12, 14, 8, 0, tzinfo=UTC)
MODEL = "workbuddy/deepseek-v4.1-flash"
_FONT = "STSong-Light"
_EXPECTED_CHECK_IDS = (
    "SAFETY_MODE_LOCKED",
    "ALEMBIC_SINGLE_HEAD",
    "STORAGE_OUTSIDE_REPO",
    "DB_HOST_LOOPBACK",
    "MAGPIE_LOOPBACK_HEALTH",
    "MARKET_FEED_READINESS",
    "INPUT_PDF_VERIFIED",
    "PG18_DDL_CONTRACT",
)
_PROTOCOL_METHODS = (
    "create_run_with_gate1",
    "put_gate_artifact",
    "put_decision",
    "put_decision_and_artifact",
    "get_artifact_sha256",
    "get_run",
    "list_runs",
)
_SYNTHETIC_PDF_LINES = (
    "SYNTHETIC TEST DATA / NOT REAL BYD FINANCIAL DATA / FIXTURE ONLY",
    "证券代码：002594 证券简称：比亚迪 公告编号：2026-019",
    "2026年第一季度报告",
    "本报告未经审计",
    "本报告期 上年同期 本报告期比上年同期增减",
    "营业收入（元） 100.00 80.00 25.00%",
    "归属于上市公司股东的净利润（元） 10.00 8.00 25.00%",
    "归属于上市公司股东的扣除非经常性损益的净利润（元） 9.00 7.00 28.57%",
    "经营活动产生的现金流量净额（元） 20.00 15.00 33.33%",
    "本报告期末 上年度末 本报告期末比上年度末增减",
    "总资产（元） 1000.00 900.00 11.11%",
    "归属于上市公司股东的所有者权益（元） 500.00 450.00 11.11%",
)

pdfmetrics.registerFont(UnicodeCIDFont(_FONT))


def _fixed_clock() -> datetime:
    return FIXED_NOW


def _write_valid_pdf(path: Path) -> Path:
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4, invariant=1)
    pdf.setFont(_FONT, 10)
    cursor = A4[1] - 40
    for line in _SYNTHETIC_PDF_LINES:
        pdf.drawString(30, cursor, line)
        cursor -= 16
    pdf.save()
    path.write_bytes(buffer.getvalue())
    return path


def _snapshot() -> FeedQuoteSnapshot:
    observed = datetime(2026, 12, 14, 7, 0, tzinfo=UTC)
    return FeedQuoteSnapshot(
        symbol="002594.SZ",
        name="SYNTHETIC TEST QUOTE",
        last_price=Decimal("72.20"),
        quote_at=observed,
        fetched_at=observed,
        provider="tencent_quote",
        source_locator="test://t19-preflight/002594.SZ",
    )


def _ready_quote_probe(symbol: str) -> FeedQuoteSnapshot:
    assert symbol == "002594.SZ"
    return _snapshot()


def _ready_magpie_probe(
    _base_url: str, model: str, _timeout: float
) -> tuple[bool, tuple[str, ...], str | None]:
    return True, (model,), None


def _missing_model_probe(
    _base_url: str, _model: str, _timeout: float
) -> tuple[bool, tuple[str, ...], str | None]:
    return True, ("other/model",), None


def _timeout_probe(
    _base_url: str, _model: str, _timeout: float
) -> tuple[bool, tuple[str, ...], str | None]:
    return False, (), "TIMEOUT"


def _raising_timeout_probe(
    _base_url: str, _model: str, _timeout: float
) -> tuple[bool, tuple[str, ...], str | None]:
    raise TimeoutError("injected timeout")


def _failing_quote_probe(_symbol: str) -> FeedQuoteSnapshot:
    raise TimeoutError("injected quote timeout")


def _forbidden_magpie_probe(
    _base_url: str, _model: str, _timeout: float
) -> tuple[bool, tuple[str, ...], str | None]:
    raise AssertionError("Magpie probe must not be called")


def _forbidden_quote_probe(_symbol: str) -> FeedQuoteSnapshot:
    raise AssertionError("Quote probe must not be called")


def _offline_report(
    tmp_path: Path,
    *,
    pdf_path: Path | None = None,
    db_host: str = "127.0.0.1",
    db_port: int = 55432,
    storage_root: Path | None = None,
    base_url: str = "http://127.0.0.1:3425/v1",
    probe_live: bool = True,
    magpie_probe: preflight.MagpieProbe = _ready_magpie_probe,
    quote_probe: preflight.QuoteProbe | None = _ready_quote_probe,
) -> T19ProdPreflightReport:
    return run_t19_prod_preflight(
        repo_root=REPO_ROOT,
        storage_root=tmp_path / "storage" if storage_root is None else storage_root,
        db_host=db_host,
        db_port=db_port,
        base_url=base_url,
        model=MODEL,
        probe_live=probe_live,
        tdx_root=tmp_path,
        pdf_path=pdf_path,
        magpie_probe=magpie_probe,
        quote_probe=quote_probe,
        clock=_fixed_clock,
    )


def _check(report: T19ProdPreflightReport, check_id: str) -> PreflightCheckItem:
    matches = [item for item in report.checks if item.check_id == check_id]
    assert len(matches) == 1
    return matches[0]


def _requires_t19_protocol(store: T19StoreProtocol) -> None:
    del store


def _assert_store_satisfies_protocol_statically(store: T19ShadowStore) -> None:
    _requires_t19_protocol(store)


def test_offline_full_preflight_is_ready(tmp_path: Path) -> None:
    pdf = _write_valid_pdf(tmp_path / "synthetic_quarterly.pdf")
    report = _offline_report(tmp_path, pdf_path=pdf)

    assert report.schema_version == "t19.prod-preflight@1"
    assert report.checked_at == FIXED_NOW
    assert report.ready_for_phase2_pg18 is True
    assert tuple(item.check_id for item in report.checks) == _EXPECTED_CHECK_IDS
    assert report.pass_count == 8
    assert report.warn_count == 0
    assert report.fail_count == 0
    assert all(item.status == "PASS" for item in report.checks)
    assert all(
        item.required is (item.check_id != "MARKET_FEED_READINESS") for item in report.checks
    )

    pdf_check = _check(report, "INPUT_PDF_VERIFIED")
    assert pdf_check.evidence["validation"] == "PASS"
    assert pdf_check.evidence["announcement_no"] == "2026-019"
    assert pdf_check.evidence["report_period"] == "2026Q1"
    assert pdf_check.evidence["metric_count"] == 6
    assert pdf_check.evidence["pdf_sha256"] == hashlib.sha256(pdf.read_bytes()).hexdigest()

    ddl_check = _check(report, "PG18_DDL_CONTRACT")
    assert ddl_check.evidence["tables"] == [
        "t19_runs",
        "t19_gate_artifacts",
        "t19_gate_decisions",
    ]
    assert ddl_check.evidence["shadow_human_check"] is True
    assert ddl_check.evidence["unique_run_gate_count"] == 2
    assert ddl_check.evidence["append_only_trigger_tables"] == [
        "t19_runs",
        "t19_gate_artifacts",
        "t19_gate_decisions",
    ]


def test_probe_live_false_skips_network_and_is_not_ready(tmp_path: Path) -> None:
    report = run_t19_prod_preflight(
        repo_root=REPO_ROOT,
        storage_root=tmp_path / "storage",
        probe_live=False,
        tdx_root=tmp_path,
        pdf_path=None,
        magpie_probe=_forbidden_magpie_probe,
        quote_probe=_forbidden_quote_probe,
        clock=_fixed_clock,
    )

    magpie_check = _check(report, "MAGPIE_LOOPBACK_HEALTH")
    market_check = _check(report, "MARKET_FEED_READINESS")
    pdf_check = _check(report, "INPUT_PDF_VERIFIED")
    assert magpie_check.status == "SKIP"
    assert magpie_check.required is True
    assert market_check.status == "SKIP"
    assert market_check.required is False
    assert pdf_check.status == "SKIP"
    assert pdf_check.required is False
    assert report.pass_count == 5
    assert report.fail_count == 0
    assert report.ready_for_phase2_pg18 is False


@pytest.mark.parametrize(
    ("db_host", "db_port"),
    [
        ("10.0.0.5", 55432),
        ("127.0.0.1", 70000),
    ],
)
def test_non_loopback_or_invalid_db_target_fails(
    tmp_path: Path, db_host: str, db_port: int
) -> None:
    pdf = _write_valid_pdf(tmp_path / "synthetic_quarterly.pdf")
    report = _offline_report(tmp_path, pdf_path=pdf, db_host=db_host, db_port=db_port)

    check = _check(report, "DB_HOST_LOOPBACK")
    assert check.status == "FAIL"
    assert check.required is True
    assert report.ready_for_phase2_pg18 is False


def test_storage_root_inside_repo_fails(tmp_path: Path) -> None:
    pdf = _write_valid_pdf(tmp_path / "synthetic_quarterly.pdf")
    inside_repo = REPO_ROOT / "t19-preflight-storage-must-not-exist"
    report = _offline_report(tmp_path, pdf_path=pdf, storage_root=inside_repo)

    check = _check(report, "STORAGE_OUTSIDE_REPO")
    assert check.status == "FAIL"
    assert check.required is True
    assert check.evidence["inside_repo"] is True
    assert report.ready_for_phase2_pg18 is False
    assert not inside_repo.exists()


@pytest.mark.parametrize("mode", ["missing", "corrupt"])
def test_missing_or_corrupt_pdf_fails(tmp_path: Path, mode: str) -> None:
    pdf = tmp_path / "input.pdf"
    if mode == "corrupt":
        pdf.write_bytes(b"not a valid pdf")
    report = _offline_report(tmp_path, pdf_path=pdf)

    check = _check(report, "INPUT_PDF_VERIFIED")
    assert check.status == "FAIL"
    assert check.required is True
    assert report.ready_for_phase2_pg18 is False


@pytest.mark.parametrize(
    ("probe", "expected_error"),
    [
        (_missing_model_probe, None),
        (_timeout_probe, "TIMEOUT"),
        (_raising_timeout_probe, "TIMEOUT"),
    ],
)
def test_magpie_missing_model_or_timeout_fails(
    tmp_path: Path,
    probe: preflight.MagpieProbe,
    expected_error: str | None,
) -> None:
    pdf = _write_valid_pdf(tmp_path / "synthetic_quarterly.pdf")
    report = _offline_report(tmp_path, pdf_path=pdf, magpie_probe=probe)

    check = _check(report, "MAGPIE_LOOPBACK_HEALTH")
    assert check.status == "FAIL"
    assert check.required is True
    assert report.ready_for_phase2_pg18 is False
    if expected_error is None:
        assert check.evidence["model_found"] is False
    else:
        assert check.evidence["error"] == expected_error


def test_probe_secrets_are_not_echoed(tmp_path: Path) -> None:
    secret = "sk-t19-test-secret-value"
    pdf = _write_valid_pdf(tmp_path / "synthetic_quarterly.pdf")

    def leaky_probe(
        _base_url: str, _model: str, _timeout: float
    ) -> tuple[bool, tuple[str, ...], str | None]:
        return False, (), secret

    report = _offline_report(tmp_path, pdf_path=pdf, magpie_probe=leaky_probe)
    assert _check(report, "MAGPIE_LOOPBACK_HEALTH").status == "FAIL"
    assert secret not in report.model_dump_json()

    credential_report = _offline_report(
        tmp_path,
        pdf_path=pdf,
        base_url=f"http://user:{secret}@127.0.0.1:3425/v1",
    )
    assert _check(credential_report, "MAGPIE_LOOPBACK_HEALTH").status == "FAIL"
    assert secret not in credential_report.model_dump_json()


def test_optional_market_feed_warning_does_not_block_readiness(tmp_path: Path) -> None:
    pdf = _write_valid_pdf(tmp_path / "synthetic_quarterly.pdf")
    report = _offline_report(tmp_path, pdf_path=pdf, quote_probe=_failing_quote_probe)

    check = _check(report, "MARKET_FEED_READINESS")
    assert check.status == "WARN"
    assert check.required is False
    assert report.warn_count == 1
    assert report.fail_count == 0
    assert report.ready_for_phase2_pg18 is True


def test_store_protocol_matches_shadow_store_and_ddl_contract() -> None:
    assert issubclass(T19ShadowStore, T19StoreProtocol)
    for method_name in _PROTOCOL_METHODS:
        assert inspect.signature(getattr(T19StoreProtocol, method_name)) == inspect.signature(
            getattr(T19ShadowStore, method_name)
        )

    sql = "\n".join(POSTGRES_T19_SCHEMA_DDL)
    normalized = " ".join(sql.split())
    for table in ("t19_runs", "t19_gate_artifacts", "t19_gate_decisions"):
        assert f"CREATE TABLE IF NOT EXISTS {table}" in normalized
        assert f"BEFORE UPDATE OR DELETE ON {table}" in normalized
    assert (
        re.search(
            r"CHECK \(\s*portfolio_mode = 'SHADOW' AND execution_mode = 'SHADOW' "
            r"AND approval_path = 'HUMAN'\s*\)",
            normalized,
        )
        is not None
    )
    assert normalized.count("UNIQUE (run_id, gate)") == 2
    assert "CREATE OR REPLACE FUNCTION t19_reject_mutation() RETURNS trigger" in normalized
    assert normalized.count("EXECUTE FUNCTION t19_reject_mutation()") == 3


def test_real_repo_alembic_head_is_0026_scheduler(tmp_path: Path) -> None:
    report = run_t19_prod_preflight(
        repo_root=REPO_ROOT,
        storage_root=tmp_path / "storage",
        probe_live=False,
        tdx_root=tmp_path,
        clock=_fixed_clock,
    )

    check = _check(report, "ALEMBIC_SINGLE_HEAD")
    assert check.status == "PASS"
    assert check.evidence["head"] == "0026_scheduler"
    assert check.evidence["heads"] == ["0026_scheduler"]
    assert check.evidence["branch_points"] == []
    assert check.evidence["missing_parents"] == []


def test_alembic_multiple_heads_fail(tmp_path: Path) -> None:
    versions = tmp_path / "repo" / "migrations" / "versions"
    versions.mkdir(parents=True)
    (versions / "0001_base.py").write_text(
        'revision = "0001_base"\ndown_revision = None\n', encoding="utf-8"
    )
    (versions / "0026_scheduler.py").write_text(
        'revision = "0026_scheduler"\ndown_revision = "0001_base"\n',
        encoding="utf-8",
    )
    (versions / "0027_extra.py").write_text(
        'revision = "0027_extra"\ndown_revision = "0001_base"\n',
        encoding="utf-8",
    )

    report = run_t19_prod_preflight(
        repo_root=tmp_path / "repo",
        storage_root=tmp_path / "storage",
        probe_live=False,
        tdx_root=tmp_path,
        clock=_fixed_clock,
    )

    check = _check(report, "ALEMBIC_SINGLE_HEAD")
    assert check.status == "FAIL"
    assert check.required is True
    assert check.evidence["heads"] == ["0026_scheduler", "0027_extra"]
    assert report.ready_for_phase2_pg18 is False


def test_incomplete_ddl_contract_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        preflight,
        "POSTGRES_T19_SCHEMA_DDL",
        ("CREATE TABLE t19_runs (run_id TEXT PRIMARY KEY)",),
    )
    pdf = _write_valid_pdf(tmp_path / "synthetic_quarterly.pdf")
    report = _offline_report(tmp_path, pdf_path=pdf)

    check = _check(report, "PG18_DDL_CONTRACT")
    assert check.status == "FAIL"
    assert check.required is True
    assert report.ready_for_phase2_pg18 is False
