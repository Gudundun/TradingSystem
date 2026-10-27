"""T04 formal boundary on a dedicated synthetic PostgreSQL cluster.

T03 intentionally admits only one version of the first document. A separate
cluster prevents T04's real text-PDF from conflicting with T03 envelope fixtures.
No existing DB/history is cleared to make tests pass.
"""

import json
import os
import socket
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Engine, event, text
from sqlalchemy.exc import DBAPIError

from tests.fixtures.t04.pdf_factory import make_pdf
from tests.private_process import require_private_result
from tests.test_evidence import manifest
from trading_system.de.verified.infrastructure import VerifiedCapability
from trading_system.de.verified_contracts import DEFINITION, OPERATION, ExactRef, parse_command
from trading_system.platform.cas import IntegrityError, LocalCAS
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine
from trading_system.platform.secrets import EnvironmentSecrets
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy, WorkflowConflict
from trading_system.workflow.infrastructure import PostgresRuntime

POLICY = ExecutionPolicy(3, 600, 30, 0)


def private_run(args: list[str], env: dict[str, str]) -> str:
    result = subprocess.run(args, env=env, capture_output=True, text=True, check=False)
    require_private_result(result)
    # Synthetic-only command receipts; never print the injected environment or secrets.
    receipt: dict[str, Any] = {"command": args, "exit": result.returncode}
    if "system" in args:
        first = json.loads(result.stdout.splitlines()[0])
        receipt["run_id"] = first["run_id"]
        receipt["state"] = first["state"]
        receipt["results"] = [
            {
                "result_id": row["result_id"],
                "publication_id": row["publication_id"],
                **{
                    key: row["content"][key]
                    for key in (
                        "candidate_id",
                        "candidate_hash",
                        "validation",
                        "verification_id",
                        "decision",
                        "structured_ref",
                        "context_ref",
                    )
                    if key in row["content"]
                },
            }
            for row in first.get("results", [])
            if "content" in row
        ]
    print(json.dumps(receipt))
    return result.stdout.splitlines()[0] if result.stdout.strip() else ""


@pytest.fixture(scope="module")
def t04_env() -> Iterator[dict[str, str]]:
    # Keep runtime/history outside pytest's rotating temporary directory.
    root = Path(
        os.environ.get("RUNNER_TEMP", str(Path.home() / ".local/share/tradingsystem-t04"))
    ) / ("integration-" + str(uuid4()))
    root.mkdir(parents=True)
    runtime = root / "runtime"
    default_bin = (
        Path.home() / ".local/share/tradingsystem-t01/binaries/pgsql/bin"
        if os.name == "nt"
        else Path("/usr/lib/postgresql/18/bin")
    )
    bin_dir = Path(os.environ.get("TS_T04_PG_BIN", str(default_bin)))
    with socket.socket() as port_probe:
        port_probe.bind(("127.0.0.1", 0))
        port = port_probe.getsockname()[1]
    private_run(
        [
            sys.executable,
            "scripts/provision_postgres.py",
            "--bin-dir",
            str(bin_dir),
            "--root",
            str(runtime),
            "--port",
            str(port),
        ],
        dict(os.environ),
    )
    injected = dict(line.split("=", 1) for line in (runtime / ".test.env").read_text().splitlines())
    env = {**os.environ, **injected}
    private_run([sys.executable, "-m", "alembic", "upgrade", "0003_evidence"], env)
    # Preserve actual previous-revision T02 and T03 publications across migration.
    budget = [
        "--max-attempts",
        "3",
        "--elapsed-seconds",
        "600",
        "--lease-seconds",
        "30",
        "--backoff-seconds",
        "0",
        "--limit",
        "3",
    ]
    t02 = json.loads(
        private_run(
            [
                "uv",
                "run",
                "--locked",
                "system",
                "workflow-test",
                "--key",
                "t04-migration-t02",
                "--value",
                "7",
                *budget,
            ],
            env,
        )
    )
    pdf, meta, usage = root / "synthetic.pdf", root / "raw.json", root / "usage.txt"
    pdf.write_bytes(make_pdf(revenue="0", unaudited=False))
    meta.write_text(json.dumps(manifest()), encoding="utf-8")
    usage.write_text("SYNTHETIC TEST: explicit local receive/store/metadata/display permission")
    raw = json.loads(
        private_run(
            [
                "uv",
                "run",
                "--locked",
                "system",
                "evidence-submit",
                "--key",
                "t04-raw",
                "--pdf",
                str(pdf),
                "--manifest",
                str(meta),
                "--usage-basis",
                str(usage),
                *budget,
            ],
            env,
        )
    )
    for _ in range(2):
        private_run([sys.executable, "-m", "alembic", "upgrade", "head"], env)
    after = json.loads(
        private_run(
            ["uv", "run", "--locked", "system", "evidence-status", "--run-id", raw["run_id"]], env
        )
    )
    assert raw == after
    old = json.loads(
        private_run(
            ["uv", "run", "--locked", "system", "workflow-status", "--run-id", t02["run_id"]], env
        )
    )
    assert old == t02
    try:
        yield env
    finally:
        # Stop only this fixture's own process; retain all database/history files.
        executable = "pg_ctl.exe" if os.name == "nt" else "pg_ctl"
        private_run(
            [str(bin_dir / executable), "-D", str(runtime / "cluster"), "-m", "fast", "-w", "stop"],
            env,
        )


@pytest.fixture
def harness(t04_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    for key, value in t04_env.items():
        if key.startswith("TS_"):
            monkeypatch.setenv(key, value)
    settings = load_settings()
    engine = open_engine(settings, EnvironmentSecrets())
    cap = VerifiedCapability(LocalCAS(settings.storage_path / "objects"), "TEST")
    store = PostgresRuntime(
        engine, "TEST", definitions=frozenset({DEFINITION}), capabilities={OPERATION: cap}
    )
    yield Harness(engine, cap, store)
    engine.dispose()


class Harness:
    def __init__(self, engine: Engine, cap: VerifiedCapability, store: PostgresRuntime) -> None:
        self.engine, self.cap, self.store = engine, cap, store

    def now(self) -> datetime:
        with self.engine.connect() as c:
            return c.scalar(text("SELECT clock_timestamp()"))  # type: ignore[no-any-return]

    def run(self, command: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        run = self.store.admit_operation(
            str(uuid4()),
            DEFINITION,
            OPERATION,
            parse_command(command).model_dump(mode="json"),
            POLICY,
            self.now(),
        )
        Runtime(self.store).tick(run, self.now(), Event())
        assert self.store.status(run)["state"] == "SUCCEEDED"
        return run, self.cap.inspect(self.engine, run)["results"][0]["content"]

    def extraction(self, **changes: Any) -> dict[str, Any]:
        with self.engine.connect() as c:
            raw = c.scalar(text("SELECT id FROM de.evidence"))
            current = c.scalar(
                text("SELECT id FROM de.extraction_candidates ORDER BY version DESC LIMIT 1")
            )
        command = {
            "action": "extract",
            "raw_ref": {"object_id": raw, "version": "1"},
            "expected_candidate": current,
            "verification_ttl_seconds": 600,
            "usage": {
                "basis_kind": "SYNTHETIC_FIXTURE",
                "actor": "TEST:fixture-author",
                "reviewed_at": self.now().isoformat(),
                "purpose": "synthetic local parsing",
                "allowed_use": "LOCAL_PARSE",
                "basis_key": self.cap.cas.put_bytes(b"SYNTHETIC TEST local parse permission"),
            },
        }
        return {**command, **changes}

    def verification(self, candidate: dict[str, Any], **changes: Any) -> dict[str, Any]:
        with self.engine.connect() as c:
            row = (
                c.execute(
                    text(
                        "SELECT id,max(version) AS version FROM de.structured_evidence GROUP BY id"
                    )
                )
                .mappings()
                .one_or_none()
            )
        return {
            "action": "verify",
            "candidate_id": candidate["candidate_id"],
            "candidate_hash": candidate["candidate_hash"],
            "actor": "TEST:simulated-human",
            "actor_kind": "SYNTHETIC_TEST",
            "decision": "APPROVE",
            "reason": "synthetic test action",
            "decided_at": self.now().isoformat(),
            "market_available_at": None,
            "availability_basis_key": None,
            "expected_evidence": {"object_id": row["id"], "version": str(row["version"])}
            if row
            else None,
            **changes,
        }

    def freeze(self, ref: dict[str, Any], **changes: Any) -> dict[str, Any]:
        boundary = self.now().isoformat()
        return {
            "action": "freeze",
            "request_ref": {"object_id": "TEST:research-request", "version": "1"},
            "trace_id": str(uuid4()),
            "members": [ref],
            "requested_as_of": boundary,
            "cutoff_at": boundary,
            "pit_mode": "SYSTEM_AVAILABLE",
            "parent_context_ref": None,
            **changes,
        }

    def rejected(self, command: dict[str, Any]) -> None:
        run = self.store.admit_operation(
            str(uuid4()),
            DEFINITION,
            OPERATION,
            parse_command(command).model_dump(mode="json"),
            POLICY,
            self.now(),
        )
        try:
            Runtime(self.store).tick(run, self.now(), Event())
        except ValueError:
            pass
        else:
            assert self.store.status(run)["blocked_reason"] == "INPUT_INTEGRITY"
        assert self.cap.inspect(self.engine, run)["results"] == []


@pytest.mark.integration
def test_cli_pdf_to_verified_context_and_idempotency(harness: Harness, tmp_path: Path) -> None:
    h = harness

    def cli(command: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        file = tmp_path / "command.json"
        basis_args: list[str] = []
        if command["action"] == "extract":
            permission = tmp_path / "parse-permission.txt"
            permission.write_text("SYNTHETIC TEST CLI local parse permission")
            command["usage"].pop("basis_key")
            basis_args = ["--usage-basis", str(permission)]
        file.write_text(json.dumps(command), encoding="utf-8")
        args = [
            "uv",
            "run",
            "--locked",
            "system",
            "financial-submit",
            "--command-file",
            str(file),
            "--key",
            str(uuid4()),
            "--max-attempts",
            "3",
            "--elapsed-seconds",
            "600",
            "--lease-seconds",
            "30",
            "--backoff-seconds",
            "0",
            "--limit",
            "1",
            *basis_args,
        ]
        output = json.loads(private_run(args, dict(os.environ)))
        assert json.loads(private_run(args, dict(os.environ))) == output
        assert output["state"] == "SUCCEEDED"
        return output["run_id"], output["results"][0]["content"]

    _, candidate = cli(h.extraction())
    fields = candidate["content"]["extraction"]["fields"]
    assert fields["revenue"]["cells"][0]["value"] == "0"
    assert fields["unaudited"]["value"] is False
    assert {s["source_id"] for s in candidate["content"]["sources"]} == {"SZSE", "CNINFO"}
    _, verified = cli(h.verification(candidate))
    command = h.freeze(verified["structured_ref"])
    command["requested_as_of"] = command["cutoff_at"]
    run, frozen = cli(command)
    context = frozen["context"]
    assert context["members"][0]["ref"] == verified["structured_ref"]
    assert context["members"][0]["content"]["facts"] == candidate["content"]
    assert context["real_strict_pit"] == "UNKNOWN"
    with h.engine.connect() as c:
        assert c.scalar(text("SELECT count(*) FROM de.t04_outbox")) == 3
    assert h.cap.inspect(h.engine, run)["results"][0]["content"] == frozen


@pytest.mark.integration
@pytest.mark.parametrize("change", ["hash", "future", "superseded", "actor", "base", "failed"])
def test_invalid_verification_never_promotes(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    h = harness
    if change == "failed":
        from trading_system.de.extraction import extract_pdf as original
        from trading_system.de.verified import infrastructure

        def failure(content: bytes) -> dict[str, Any]:
            result = original(content)
            result["validation"], result["errors"] = (
                "FAIL",
                ["SYNTHETIC_INJECTED_VALIDATION_FAILURE"],
            )
            return result

        monkeypatch.setattr(infrastructure, "extract_pdf", failure)
    _, candidate = h.run(h.extraction())
    command = h.verification(candidate)
    if change == "hash":
        command["candidate_hash"] = "0" * 64
    if change == "future":
        command["decided_at"] = (h.now() + timedelta(days=1)).isoformat()
    if change == "actor":
        command["actor_kind"] = "HUMAN"
    if change == "base":
        command["expected_evidence"] = {"object_id": "wrong", "version": "1"}
    if change == "superseded":
        h.run(h.extraction())
    run = h.store.admit_operation(str(uuid4()), DEFINITION, OPERATION, command, POLICY, h.now())
    claim = h.store.claim(run, h.now())
    assert claim is not None
    with h.engine.connect() as c:
        before = c.scalar(text("SELECT count(*) FROM de.structured_evidence"))
    with pytest.raises(ValueError):
        h.store.publish(claim, h.now())
    with h.engine.connect() as c:
        assert c.scalar(text("SELECT count(*) FROM de.structured_evidence")) == before
        assert (
            c.scalar(
                text("SELECT count(*) FROM de.human_verifications WHERE candidate_id=:id"),
                {"id": candidate["candidate_id"]},
            )
            == 0
        )


@pytest.mark.integration
def test_rejection_correction_history_and_frozen_exact_version(harness: Harness) -> None:
    h = harness
    _, candidate = h.run(h.extraction())
    _, rejected = h.run(
        h.verification(candidate, decision="REJECT", reason="TEST:reject for review")
    )
    assert rejected["structured_ref"] is None
    with pytest.raises(WorkflowConflict):
        h.run(h.verification(candidate))
    _, first = h.run(h.extraction())
    _, approval = h.run(h.verification(first))
    command = h.freeze(approval["structured_ref"])
    command["requested_as_of"] = command["cutoff_at"]
    freeze_run, old = h.run(command)
    _, replacement = h.run(h.extraction())
    _, corrected = h.run(h.verification(replacement))
    assert (
        int(corrected["structured_ref"]["version"])
        == int(approval["structured_ref"]["version"]) + 1
    )
    assert h.cap.inspect(h.engine, freeze_run)["results"][0]["content"] == old
    with h.engine.connect() as c:
        with pytest.raises(DBAPIError):
            c.execute(
                text("UPDATE de.structured_evidence SET owner='de' WHERE id=:id"),
                {"id": corrected["structured_ref"]["object_id"]},
            )


@pytest.mark.integration
def test_context_unknown_future_and_unverified_members_rejected(harness: Harness) -> None:
    h = harness
    _, candidate = h.run(h.extraction())
    h.rejected(h.freeze({"object_id": candidate["candidate_id"], "version": "1"}))
    _, verified = h.run(h.verification(candidate))
    for mode, cutoff in [
        ("MARKET_AVAILABLE", h.now()),
        ("SYSTEM_AVAILABLE", h.now() - timedelta(days=1)),
    ]:
        command = h.freeze(verified["structured_ref"], pit_mode=mode, cutoff_at=cutoff.isoformat())
        command["requested_as_of"] = h.now().isoformat()
        h.rejected(command)
    h.rejected(h.freeze({"object_id": verified["structured_ref"]["object_id"], "version": "999"}))


@pytest.mark.integration
def test_atomic_rollback_lost_response_and_cas_recovery(harness: Harness) -> None:
    h = harness
    command = h.extraction()
    run = h.store.admit_operation(str(uuid4()), DEFINITION, OPERATION, command, POLICY, h.now())
    claim = h.store.claim(run, h.now())
    assert claim is not None

    def fail(
        conn: Any, cursor: Any, statement: str, parameters: Any, context: Any, many: bool
    ) -> None:
        if "INSERT INTO de.t04_outbox" in statement:
            raise RuntimeError("TEST:transaction interruption")

    event.listen(h.engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RuntimeError):
            h.store.publish(claim, h.now())
    finally:
        event.remove(h.engine, "before_cursor_execute", fail)
    with h.engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT count(*) FROM de.extraction_candidates WHERE request_id=:id"),
                {"id": claim.request_id},
            )
            == 0
        )
        assert h.cap.publication(c, claim.completion_id) is None
    result = h.store.publish(claim, h.now())
    # Publication is durable, complete response was lost: recover original identity.
    h.store.recover(h.now())
    assert h.store.status(run)["state"] == "SUCCEEDED"
    assert h.cap.inspect(h.engine, run)["results"][0]["result_id"] == result
    with h.engine.connect() as c:
        key = c.scalar(text("SELECT storage_key FROM de.raw_artifacts"))
    path = h.cap.cas.root / str(key)
    original = path.read_bytes()
    path.write_bytes(b"TEST:CORRUPTED")
    try:
        with pytest.raises(IntegrityError):
            h.cap.inspect(h.engine, run)
    finally:
        path.write_bytes(original)
    assert h.cap.inspect(h.engine, run)["results"][0]["result_id"] == result


def test_exact_contract_rejects_latest_unknown_time_and_duplicate_member() -> None:
    with pytest.raises(ValueError):
        ExactRef(object_id="x", version="latest")
    with pytest.raises(ValueError):
        parse_command({"action": "extract"})
    base: dict[str, Any] = {
        "action": "freeze",
        "request_ref": {"object_id": "TEST:request", "version": "1"},
        "trace_id": "TEST:trace",
        "members": [{"object_id": "TEST:evidence", "version": "1"}],
        "requested_as_of": "2026-10-26T00:00:00Z",
        "cutoff_at": "2026-10-26T00:00:00Z",
        "pit_mode": "SYSTEM_AVAILABLE",
        "parent_context_ref": None,
    }
    invalids: list[dict[str, Any]] = [
        {"members": base["members"] * 2},
        {"cutoff_at": None},
        {"cutoff_at": "2026-10-26T00:00:00"},
        {"members": []},
    ]
    for changes in invalids:
        with pytest.raises(ValueError):
            parse_command({**base, **changes})


def test_reversed_period_header_is_not_relabelled() -> None:
    from trading_system.de.extraction import extract_pdf

    result = extract_pdf(make_pdf(header="上年同期 本报告期 同比"))
    assert result["validation"] == "FAIL" and "PERIOD_HEADER" in result["errors"]


@pytest.mark.integration
def test_parse_usage_and_raw_integrity_block_and_restore(harness: Harness) -> None:
    h = harness
    command = h.extraction()
    run = h.store.admit_operation(str(uuid4()), DEFINITION, OPERATION, command, POLICY, h.now())
    with h.engine.connect() as c:
        raw_key = str(c.scalar(text("SELECT storage_key FROM de.raw_artifacts")))
    path = h.cap.cas.root / raw_key
    original = path.read_bytes()
    path.write_bytes(b"TEST:replaced original")
    try:
        Runtime(h.store).tick(run, h.now(), Event())
        assert h.store.status(run)["blocked_reason"] == "INPUT_INTEGRITY"
        assert h.cap.inspect(h.engine, run)["results"] == []
    finally:
        path.write_bytes(original)
    Runtime(h.store).tick(run, h.now(), Event())
    assert h.store.status(run)["state"] == "SUCCEEDED"
    bad = h.extraction()
    bad["usage"]["basis_kind"] = "REVIEWED_SOURCE_USAGE"
    h.rejected(bad)
    bad = h.extraction()
    bad["usage"]["basis_key"] = "sha256/00/" + "0" * 64
    h.rejected(bad)
    stale = h.extraction(expected_candidate="TEST:wrong-base")
    h.rejected(stale)


@pytest.mark.integration
def test_market_context_evidence_backfill_and_parent_lineage(harness: Harness) -> None:
    h = harness
    _, candidate = h.run(h.extraction())
    market = h.now() - timedelta(days=1)
    _, verified = h.run(
        h.verification(
            candidate,
            market_available_at=market.isoformat(),
            availability_basis_key=h.cap.cas.put_bytes(
                b"SYNTHETIC TEST market availability evidence"
            ),
        )
    )
    ref = verified["structured_ref"]
    h.rejected(
        h.freeze(
            ref, pit_mode="MARKET_AVAILABLE", cutoff_at=(market - timedelta(seconds=1)).isoformat()
        )
    )
    _, frozen = h.run(h.freeze(ref, pit_mode="MARKET_AVAILABLE", cutoff_at=market.isoformat()))
    assert frozen["context"]["members"][0]["backfilled"] is True
    assert frozen["context"]["real_strict_pit"] == "UNKNOWN"
    _, child = h.run(h.freeze(ref, parent_context_ref=frozen["context_ref"]))
    assert child["context"]["parent_context_ref"] == frozen["context_ref"]
    h.rejected(
        h.freeze(
            ref,
            parent_context_ref=frozen["context_ref"],
            request_ref={"object_id": "TEST:other-request", "version": "1"},
        )
    )
    _, next_candidate = h.run(h.extraction())
    h.rejected(
        h.verification(
            next_candidate,
            market_available_at=(h.now() + timedelta(days=1)).isoformat(),
            availability_basis_key=h.cap.cas.put_bytes(b"SYNTHETIC TEST incorrect future time"),
        )
    )


@pytest.mark.integration
@pytest.mark.parametrize("action", ["verify", "freeze"])
def test_verification_and_context_outbox_failure_is_atomic(harness: Harness, action: str) -> None:
    h = harness
    _, candidate = h.run(h.extraction())
    command = h.verification(candidate)
    table = "de.human_verifications"
    if action == "freeze":
        _, approval = h.run(command)
        command, table = h.freeze(approval["structured_ref"]), "de.research_contexts"
    with h.engine.connect() as c:
        before = c.scalar(text(f"SELECT count(*) FROM {table}"))
        structured_before = c.scalar(text("SELECT count(*) FROM de.structured_evidence"))
    run = h.store.admit_operation(str(uuid4()), DEFINITION, OPERATION, command, POLICY, h.now())
    claim = h.store.claim(run, h.now())
    assert claim is not None

    def fail(conn: Any, cursor: Any, statement: str, params: Any, context: Any, many: bool) -> None:
        if "INSERT INTO de.t04_outbox" in statement:
            raise RuntimeError("TEST:outbox rollback")

    event.listen(h.engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RuntimeError):
            h.store.publish(claim, h.now())
    finally:
        event.remove(h.engine, "before_cursor_execute", fail)
    with h.engine.connect() as c:
        assert c.scalar(text(f"SELECT count(*) FROM {table}")) == before
        assert c.scalar(text("SELECT count(*) FROM de.structured_evidence")) == structured_before
        assert h.cap.publication(c, claim.completion_id) is None
    result = h.store.publish(claim, h.now())
    h.store.recover(h.now())
    assert h.store.status(run)["state"] == "SUCCEEDED"
    assert h.cap.inspect(h.engine, run)["results"][0]["result_id"] == result


@pytest.mark.integration
@pytest.mark.parametrize("lock_point", ["raw", "outbox"])
def test_lock_wait_crossing_candidate_expiry_cannot_publish(
    harness: Harness, lock_point: str
) -> None:
    h = harness
    _, candidate = h.run(h.extraction(verification_ttl_seconds=5))
    command = h.verification(candidate)
    run = h.store.admit_operation(str(uuid4()), DEFINITION, OPERATION, command, POLICY, h.now())
    claim = h.store.claim(run, h.now())
    assert claim is not None
    started = Event()

    def observe(
        conn: Any, cursor: Any, statement: str, params: Any, context: Any, many: bool
    ) -> None:
        target = "pg_advisory_xact_lock" if lock_point == "raw" else "INSERT INTO de.t04_outbox"
        if target in statement or (
            lock_point == "outbox" and "LOCK TABLE" in statement and "de.t04_outbox" in statement
        ):
            started.set()

    with h.engine.connect() as holder:
        with holder.begin():
            raw_id = candidate["content"]["raw_ref"]["object_id"]
            before = holder.scalar(text("SELECT count(*) FROM de.structured_evidence"))
            if lock_point == "raw":
                holder.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended(:id,0))"), {"id": raw_id}
                )
            else:
                holder.execute(text("LOCK TABLE de.t04_outbox IN ACCESS EXCLUSIVE MODE"))
            event.listen(h.engine, "before_cursor_execute", observe)
            pool = ThreadPoolExecutor(max_workers=1)
            future = pool.submit(h.store.publish, claim, h.now())
            try:
                assert started.wait(timeout=3), "publisher did not reach held lock"
                expires = datetime.fromisoformat(candidate["expires_at"])
                assert h.now() < expires < claim.lease_until
                # Real server time crosses TTL while this transaction retains the
                # lock. This is a bounded concurrency test, not delegate polling.
                holder.execute(
                    text("""SELECT pg_sleep(GREATEST(
                    extract(epoch FROM (CAST(:expires AS timestamptz)
                                       -clock_timestamp())),0)+0.05)"""),
                    {"expires": expires},
                )
                released_at = holder.scalar(text("SELECT clock_timestamp()"))
                assert expires <= released_at < claim.lease_until
            finally:
                holder.commit()
                event.remove(h.engine, "before_cursor_execute", observe)
        try:
            with pytest.raises(ValueError, match="expired"):
                future.result(timeout=5)
        finally:
            pool.shutdown(wait=True)
    with h.engine.connect() as c:
        assert c.scalar(text("SELECT count(*) FROM de.structured_evidence")) == before
        assert (
            c.scalar(
                text("SELECT count(*) FROM de.human_verifications WHERE candidate_id=:id"),
                {"id": candidate["candidate_id"]},
            )
            == 0
        )
        assert h.cap.publication(c, claim.completion_id) is None
        assert (
            c.scalar(
                text("SELECT count(*) FROM de.t04_results WHERE completion_id=:id"),
                {"id": claim.completion_id},
            )
            == 0
        )
    print(
        json.dumps(
            {
                "case": lock_point,
                "candidate_expires_at": str(expires),
                "lock_released_at": str(released_at),
                "lease_until": str(claim.lease_until),
                "rejected_without_publication": True,
            }
        )
    )


@pytest.mark.integration
@pytest.mark.parametrize("lock_point", ["raw", "outbox"])
def test_successful_lock_wait_records_post_lock_system_time(
    harness: Harness, lock_point: str
) -> None:
    h = harness
    _, candidate = h.run(h.extraction())
    command = h.verification(candidate)
    run = h.store.admit_operation(str(uuid4()), DEFINITION, OPERATION, command, POLICY, h.now())
    claim = h.store.claim(run, h.now())
    assert claim is not None
    started = Event()

    def observe(
        conn: Any, cursor: Any, statement: str, params: Any, context: Any, many: bool
    ) -> None:
        target = "pg_advisory_xact_lock" if lock_point == "raw" else "INSERT INTO de.t04_outbox"
        if target in statement or (
            lock_point == "outbox" and "LOCK TABLE" in statement and "de.t04_outbox" in statement
        ):
            started.set()

    with h.engine.connect() as holder:
        transaction = holder.begin()
        if lock_point == "raw":
            holder.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:id,0))"),
                {"id": candidate["content"]["raw_ref"]["object_id"]},
            )
        else:
            holder.execute(text("LOCK TABLE de.t04_outbox IN ACCESS EXCLUSIVE MODE"))
        event.listen(h.engine, "before_cursor_execute", observe)
        pool = ThreadPoolExecutor(max_workers=1)
        future = pool.submit(h.store.publish, claim, h.now())
        try:
            assert started.wait(timeout=3)
            waiting_cutoff = holder.scalar(text("SELECT clock_timestamp()"))
            holder.execute(text("SELECT pg_sleep(0.1)"))
            released_at = holder.scalar(text("SELECT clock_timestamp()"))
            assert released_at < datetime.fromisoformat(candidate["expires_at"])
            assert released_at < claim.lease_until
        finally:
            transaction.commit()
            event.remove(h.engine, "before_cursor_execute", observe)
        try:
            result = future.result(timeout=5)
        finally:
            pool.shutdown(wait=True)
    h.store.recover(h.now())
    published = h.cap.inspect(h.engine, run)["results"][0]
    assert published["result_id"] == result
    with h.engine.connect() as c:
        row = (
            c.execute(
                text("SELECT * FROM de.structured_evidence WHERE candidate_id=:id"),
                {"id": candidate["candidate_id"]},
            )
            .mappings()
            .one()
        )
        saved_time = row["system_available_at"]
        saved_json_time = datetime.fromisoformat(row["content"]["time"]["system_available_at"])
    print(
        json.dumps(
            {
                "case": lock_point,
                "waiting_cutoff": str(waiting_cutoff),
                "released_at": str(released_at),
                "saved_system_available_at": str(saved_time),
                "lease_until": str(claim.lease_until),
            }
        )
    )
    h.rejected(
        h.freeze(
            published["content"]["structured_ref"],
            cutoff_at=waiting_cutoff.isoformat(),
            requested_as_of=waiting_cutoff.isoformat(),
        )
    )
    assert row["created_at"] == saved_time >= released_at
    assert saved_json_time >= released_at
