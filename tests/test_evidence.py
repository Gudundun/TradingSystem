"""T03 formal Workflow boundary against real PostgreSQL TEST; synthetic bytes only."""

import json
import os
import subprocess
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Engine, event, text

from tests.private_process import require_private_result
from trading_system.de.contracts import DEFINITION, OPERATION, Submission
from trading_system.de.infrastructure import EvidenceCapability, stage
from trading_system.platform.cas import IntegrityError, LocalCAS
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine, verify_database
from trading_system.platform.secrets import EnvironmentSecrets
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy, LeaseLost, WorkflowConflict
from trading_system.workflow.infrastructure import DEFINITION as TEST_DEFINITION
from trading_system.workflow.infrastructure import PostgresRuntime

NOW = datetime(2026, 10, 25, tzinfo=UTC)
POLICY = ExecutionPolicy(3, 600, 30, 1)
# Explicitly synthetic envelope, not a copy or representation of the business PDF.
PDF = b"%PDF-1.4\n% SYNTHETIC T03 fixture - no business facts\n%%EOF\n"


def manifest() -> dict[str, Any]:
    return {
        "contract_version": "t03.raw-intake@1",
        "instrument": "002594.SZ",
        "report": "2026Q1",
        "announcement": "2026-019",
        "fixture": True,
        "identity_attested_by": "synthetic-test-author",
        "sources": [
            {
                "source_id": "SZSE",
                "role": "PRIMARY",
                "url": "https://www.szse.cn/synthetic-t03.pdf",
            },
            {
                "source_id": "CNINFO",
                "role": "VERIFICATION",
                "url": "https://static.cninfo.com.cn/synthetic-t03.pdf",
            },
        ],
        "usage": {
            "basis_kind": "SYNTHETIC_FIXTURE",
            "actor": "test",
            "purpose": "synthetic engineering verification",
            "jurisdiction": "local test",
            "recipient": "LOCAL_ONLY",
            "retention": "retain test evidence",
            "deletion": "separate authorization",
            "reviewed_by": "synthetic-test-author",
            "reviewed_at": "2026-10-24T00:00:00Z",
            "allowed_uses": ["RECEIVE", "STORE", "METADATA", "LOCAL_DISPLAY"],
        },
    }


def files(tmp_path: Path, body: bytes = PDF) -> tuple[Path, Path, Path]:
    pdf, meta, usage = (tmp_path / x for x in ("synthetic.pdf", "submission.json", "usage.txt"))
    pdf.write_bytes(body)
    meta.write_text(json.dumps(manifest()), encoding="utf-8")
    usage.write_text(
        "SYNTHETIC test author permits the four local uses. No real source grant.", encoding="utf-8"
    )
    return pdf, meta, usage


@pytest.fixture
def engine() -> Iterator[Engine]:
    settings = load_settings()
    if settings.environment.value != "TEST" or not os.environ.get("TS_DB_PASSWORD"):
        pytest.fail(
            "Evidence integration requires explicit isolated TEST credentials", pytrace=False
        )
    engine = open_engine(settings, EnvironmentSecrets())
    with engine.connect() as c:
        verify_database(c, settings)
    yield engine
    engine.dispose()


@pytest.fixture
def capability(tmp_path: Path) -> EvidenceCapability:
    # Private per-test CAS avoids mutating any earlier test's retained objects.
    return EvidenceCapability(LocalCAS(tmp_path / "cas"), "TEST")


def store_for(engine: Engine, capability: EvidenceCapability) -> PostgresRuntime:
    return PostgresRuntime(
        engine,
        "TEST",
        definitions=frozenset({DEFINITION, TEST_DEFINITION}),
        capabilities={OPERATION: capability},
        fixed_test_time=True,
    )


def admit(store: PostgresRuntime, inputs: dict[str, Any], key: str | None = None) -> str:
    return store.admit_operation(key or str(uuid4()), DEFINITION, OPERATION, inputs, POLICY, NOW)


def count(engine: Engine, table: str, column: str, value: str) -> int:
    # All identifiers below are fixed test literals, never user input.
    with engine.connect() as c:
        return int(
            c.scalar(text(f"SELECT count(*) FROM {table} WHERE {column}=:id"), {"id": value}) or 0
        )


@pytest.mark.integration
def test_transaction_rollback_then_recovery(
    engine: Engine, capability: EvidenceCapability, tmp_path: Path
) -> None:
    inputs = stage(capability.cas, *files(tmp_path), "TEST")
    store = store_for(engine, capability)
    run = admit(store, inputs)
    claim = store.claim(run, NOW)
    assert claim is not None

    def fail_outbox(
        conn: Any, cursor: Any, statement: str, parameters: Any, context: Any, executemany: bool
    ) -> None:
        if "INSERT INTO de.outbox" in statement:
            raise RuntimeError("synthetic transaction interruption")

    before = count(engine, "de.evidence", "sha256", inputs["storage_key"].rsplit("/", 1)[-1])
    event.listen(engine, "before_cursor_execute", fail_outbox)
    try:
        with pytest.raises(RuntimeError, match="synthetic transaction"):
            store.publish(claim, NOW)
    finally:
        event.remove(engine, "before_cursor_execute", fail_outbox)
    assert count(engine, "de.results", "completion_id", claim.completion_id) == 0
    assert (
        count(engine, "de.evidence", "sha256", inputs["storage_key"].rsplit("/", 1)[-1]) == before
    )
    assert (
        count(engine, "de.raw_artifacts", "sha256", inputs["storage_key"].rsplit("/", 1)[-1])
        == before
    )
    assert count(engine, "de.lineage", "request_id", claim.request_id) == 0
    capability.cas.verify(inputs["storage_key"])
    store.recover(NOW + timedelta(seconds=31))
    Runtime(store).tick(run, NOW + timedelta(seconds=33), Event())
    assert store.status(run)["state"] == "SUCCEEDED"


@pytest.mark.integration
def test_cli_chain_and_exact_refs(engine: Engine, tmp_path: Path) -> None:
    pdf, meta, usage = files(tmp_path)
    command = [
        "uv",
        "run",
        "--locked",
        "system",
        "evidence-submit",
        "--pdf",
        str(pdf),
        "--manifest",
        str(meta),
        "--usage-basis",
        str(usage),
        "--key",
        str(uuid4()),
        "--max-attempts",
        "3",
        "--elapsed-seconds",
        "600",
        "--lease-seconds",
        "30",
        "--backoff-seconds",
        "1",
        "--limit",
        "1",
    ]
    response = subprocess.run(command, capture_output=True, text=True, check=False)
    require_private_result(response)
    result = json.loads(response.stdout)
    assert result["state"] == "SUCCEEDED"
    row = result["evidence"][0]
    assert row["version"] == "1" and row["owner"] == "de"
    assert row["metadata"]["published_at"] is None and row["available_at"] is None
    assert row["independent_evidence_count"] == 1
    assert {x["source_id"] for x in row["lineage"]} == {"SZSE", "CNINFO"}
    assert row["fixture"] and row["unit"] is None
    assert count(engine, "de.outbox", "id", row["publication_id"]) == 1
    again = subprocess.run(command, capture_output=True, text=True, check=False)
    require_private_result(again)
    assert json.loads(again.stdout)["run_id"] == result["run_id"]


@pytest.mark.integration
def test_duplicate_and_concurrent_mirrors_one_authority(
    engine: Engine, capability: EvidenceCapability, tmp_path: Path
) -> None:
    inputs = stage(capability.cas, *files(tmp_path), "TEST")
    store = store_for(engine, capability)
    key = str(uuid4())
    first = admit(store, inputs, key)
    assert admit(store, inputs, key) == first
    runs = [first, admit(store, inputs)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda run: Runtime(store).tick(run, NOW, Event()), runs))
    refs = [capability.inspect(engine, run)["evidence"][0]["ref"] for run in runs]
    assert refs[0] == refs[1]
    assert count(engine, "de.evidence", "id", refs[0]["object_id"]) == 1
    changed = {**inputs, "byte_length": 1}
    with pytest.raises(WorkflowConflict):
        admit(store, changed, key)


@pytest.mark.integration
@pytest.mark.parametrize("damage", ["missing", "corrupt", "usage_missing"])
def test_recovery_blocks_missing_or_damaged_inputs(
    engine: Engine, capability: EvidenceCapability, tmp_path: Path, damage: str
) -> None:
    inputs = stage(capability.cas, *files(tmp_path), "TEST")
    store = store_for(engine, capability)
    run = admit(store, inputs)
    claim = store.claim(run, NOW)
    assert claim is not None
    key = inputs["usage_basis_key"] if damage == "usage_missing" else inputs["storage_key"]
    path = capability.cas.root / key
    original = path.read_bytes()
    if damage == "corrupt":
        path.write_bytes(b"corrupt")
    else:
        path.unlink()
    assert run in store.recover(NOW + timedelta(seconds=31))
    assert store.status(run)["blocked_reason"] == "INPUT_INTEGRITY"
    assert store.claim(run, NOW + timedelta(seconds=31)) is None
    assert count(engine, "de.publications", "completion_id", claim.completion_id) == 0
    # Restore exact retained fixture bytes, then reconcile absence and retry the same Request.
    path.write_bytes(original)
    store.recover(NOW + timedelta(seconds=31))
    store.recover(NOW + timedelta(seconds=33))
    Runtime(store).tick(run, NOW + timedelta(seconds=33), Event())
    assert store.status(run)["state"] == "SUCCEEDED"
    assert store.status(run)["requests"][0]["attempts"] == 2
    with pytest.raises(LeaseLost):
        store.publish(claim, NOW + timedelta(seconds=33))


@pytest.mark.integration
def test_publication_lost_response_reconciles_without_new_attempt(
    engine: Engine, capability: EvidenceCapability, tmp_path: Path
) -> None:
    inputs = stage(capability.cas, *files(tmp_path), "TEST")
    store = store_for(engine, capability)
    run = admit(store, inputs)
    claim = store.claim(run, NOW)
    assert claim is not None
    result = store.publish(claim, NOW)
    store.recover(NOW + timedelta(seconds=31))
    assert store.status(run)["state"] == "SUCCEEDED"
    assert store.status(run)["requests"][0]["result_ref"] == result
    assert store.status(run)["requests"][0]["attempts"] == 1


@pytest.mark.integration
def test_conflicting_document_bytes_not_second_authority(
    engine: Engine, capability: EvidenceCapability, tmp_path: Path
) -> None:
    store = store_for(engine, capability)
    canonical = stage(capability.cas, *files(tmp_path), "TEST")
    Runtime(store).tick(admit(store, canonical), NOW, Event())
    changed = stage(
        capability.cas, *files(tmp_path, PDF.replace(b"no business", b"different")), "TEST"
    )
    run = admit(store, changed)
    claim = store.claim(run, NOW)
    assert claim is not None
    with pytest.raises(WorkflowConflict):
        store.publish(claim, NOW)
    assert count(engine, "de.results", "completion_id", claim.completion_id) == 0
    assert count(engine, "de.evidence", "sha256", changed["storage_key"].rsplit("/", 1)[-1]) == 0


@pytest.mark.parametrize(
    "bad", ["naive", "precision", "source", "permission", "fixture", "seconds"]
)
def test_intake_contract_rejects_unknown_semantics(bad: str) -> None:
    data = manifest()
    if bad == "naive":
        data["first_observed_at"] = "2026-10-01T00:00:00"
    elif bad == "precision":
        data["published_at"] = "2026-04-30"
    elif bad == "source":
        data["sources"][0]["url"] = "https://szse.cn.evil.example/x.pdf"
    elif bad == "permission":
        data["usage"]["allowed_uses"] = ["STORE"]
    elif bad == "seconds":
        data.update(published_at="2026-04-30T12:34Z", published_precision="SECOND")
    else:
        data["fixture"] = False
    with pytest.raises(ValueError):
        Submission.model_validate(data)


def test_missing_pdf_usage_and_prod_no_cas_write(tmp_path: Path) -> None:
    cas = LocalCAS(tmp_path / "cas")
    pdf, meta, usage = files(tmp_path)
    with pytest.raises(ValueError):
        stage(cas, pdf, meta, usage, "PROD")
    with pytest.raises(ValueError):
        stage(cas, pdf, meta, usage, "DEV")
    assert not cas.root.exists()
    pdf.write_bytes(b"not a PDF")
    with pytest.raises(IntegrityError):
        stage(cas, pdf, meta, usage, "TEST")
    pdf.write_bytes(PDF)
    usage.write_bytes(b"")
    with pytest.raises(ValueError):
        stage(cas, pdf, meta, usage, "TEST")
    assert not cas.root.exists()
    pdf.unlink()
    with pytest.raises(FileNotFoundError):
        stage(cas, pdf, meta, usage, "TEST")


def test_date_precision_preserved_and_exact_version() -> None:
    data = manifest()
    data.update(published_at="2026-04-30", published_precision="DATE")
    parsed = Submission.model_validate(data)
    assert parsed.published_at == "2026-04-30" and parsed.first_observed_at is None


@pytest.mark.integration
def test_capability_environment_and_definition_cannot_be_rebound(
    engine: Engine, capability: EvidenceCapability, tmp_path: Path
) -> None:
    wrong = EvidenceCapability(capability.cas, "DEV")
    with pytest.raises(ValueError, match="Capability environment"):
        PostgresRuntime(engine, "TEST", capabilities={OPERATION: wrong})
    store = store_for(engine, capability)
    inputs = stage(capability.cas, *files(tmp_path), "TEST")
    with pytest.raises(ValueError, match="Unregistered"):
        store.admit_operation(str(uuid4()), TEST_DEFINITION, OPERATION, inputs, POLICY, NOW)


@pytest.mark.integration
def test_evidence_cli_refuses_unrelated_workflow(engine: Engine) -> None:
    store = PostgresRuntime(engine, "TEST", fixed_test_time=True)
    run = store.admit(str(uuid4()), 7, POLICY, NOW)
    response = subprocess.run(
        ["uv", "run", "--locked", "system", "evidence-status", "--run-id", run],
        capture_output=True,
        text=True,
        check=False,
    )
    require_private_result(response, expected=1)
    assert json.loads(response.stdout)["failure_category"] == "ValueError"


@pytest.mark.parametrize(
    ("raw", "precision", "zone_known"),
    [
        ("2026-04-30 18:30", "MINUTE", False),
        ("2026-04-30T18:30+08:00", "MINUTE", True),
        ("2026-04-30 18:30:12", "SECOND", False),
        ("2026-04-30T18:30:12Z", "SECOND", True),
    ],
)
def test_publication_time_preserves_source_precision_and_unknown_zone(
    tmp_path: Path, raw: str, precision: str, zone_known: bool
) -> None:
    pdf, meta, usage = files(tmp_path)
    data = manifest()
    data.update(
        published_at=raw, published_precision=precision, published_timezone_known=zone_known
    )
    meta.write_text(json.dumps(data), encoding="utf-8")
    inputs = stage(LocalCAS(tmp_path / "cas"), pdf, meta, usage, "TEST")
    restored = Submission.model_validate(inputs["submission"])
    assert restored.published_at == raw
    assert restored.published_precision == precision
    assert restored.published_timezone_known is zone_known
    assert restored.first_observed_at is None and restored.cutoff is None
    data["published_timezone_known"] = not zone_known
    with pytest.raises(ValueError, match="timezone"):
        Submission.model_validate(data)


@pytest.mark.integration
@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_run_integrity_uses_exact_submission_and_authority_origin(
    engine: Engine, capability: EvidenceCapability, tmp_path: Path, damage: str
) -> None:
    pdf, meta, usage = files(tmp_path)
    # Keep the already-published Authority's original U0 available in this private CAS.
    stage(capability.cas, pdf, meta, usage, "TEST")
    store = store_for(engine, capability)
    usage.write_bytes(b"SYNTHETIC independent submission usage A")
    a = stage(capability.cas, pdf, meta, usage, "TEST")
    run_a = admit(store, a)
    Runtime(store).tick(run_a, NOW, Event())
    before_a = capability.inspect(engine, run_a)
    usage.write_bytes(b"SYNTHETIC independent submission usage B")
    b = stage(capability.cas, pdf, meta, usage, "TEST")
    run_b = admit(store, b)
    Runtime(store).tick(run_b, NOW, Event())
    after_a = capability.inspect(engine, run_a)
    assert before_a == after_a
    row_a = after_a["evidence"][0]
    row_b = capability.inspect(engine, run_b)["evidence"][0]
    assert row_a["ref"] == row_b["ref"]
    assert all(x["run_id"] == run_a for x in row_a["lineage"])
    assert all(x["run_id"] == run_b for x in row_b["lineage"])
    path_b = capability.cas.root / b["usage_basis_key"]
    if damage == "missing":
        path_b.unlink()
    else:
        path_b.write_bytes(b"corrupted")
    assert capability.inspect(engine, run_a) == before_a
    with pytest.raises((OSError, IntegrityError)):
        capability.inspect(engine, run_b)
    # A's own basis still gates A; restore it precisely afterwards.
    path_a = capability.cas.root / a["usage_basis_key"]
    original_a = path_a.read_bytes()
    path_a.write_bytes(b"corrupted")
    with pytest.raises(IntegrityError):
        capability.inspect(engine, run_a)
    path_a.write_bytes(original_a)
    # The first Authority's immutable dependency remains mandatory for every receipt.
    run_c = admit(store, a)
    origin_key = row_a["authority_lineage"][0]["usage_basis_key"]
    (capability.cas.root / origin_key).write_bytes(b"corrupted origin")
    with pytest.raises(IntegrityError):
        capability.inspect(engine, run_a)
    assert run_c in store.recover(NOW)
    assert store.status(run_c)["blocked_reason"] == "INPUT_INTEGRITY"
    assert store.claim(run_c, NOW) is None
