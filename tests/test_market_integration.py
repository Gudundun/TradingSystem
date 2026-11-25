"""Real isolated PostgreSQL 18 TEST, synthetic facts, formal T02 publication seam."""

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
from typing import Any, cast
from uuid import uuid4

import pytest
from sqlalchemy import Engine, event, text
from sqlalchemy.exc import DBAPIError

from tests.fixtures.t04.pdf_factory import make_pdf
from tests.private_process import require_private_result
from tests.test_evidence import manifest
from tests.test_market_reference import values
from trading_system.de.contracts import DEFINITION as RAW_DEF
from trading_system.de.contracts import OPERATION as RAW_OP
from trading_system.de.infrastructure import EvidenceCapability
from trading_system.de.infrastructure import stage as stage_raw
from trading_system.de.market.infrastructure import MarketCapability, digest, stage
from trading_system.de.market_adapter import SyntheticDailyMarketData
from trading_system.de.market_contracts import DEFINITION, OPERATION, MarketRecord, parse_command
from trading_system.de.verified.infrastructure import VerifiedCapability
from trading_system.de.verified_contracts import DEFINITION as FIN_DEF
from trading_system.de.verified_contracts import OPERATION as FIN_OP
from trading_system.platform.cas import IntegrityError, LocalCAS
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine
from trading_system.platform.health import check_health
from trading_system.platform.secrets import EnvironmentSecrets
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy, LeaseLost, WorkflowConflict
from trading_system.workflow.infrastructure import DEFINITION as TEST_DEF
from trading_system.workflow.infrastructure import PostgresRuntime

pytestmark = pytest.mark.integration
POLICY = ExecutionPolicy(3, 600, 30, 0)


def private(args: list[str], env: dict[str, str]) -> str:
    result = subprocess.run(args, env=env, capture_output=True, text=True, check=False)
    output = require_private_result(result)
    print(json.dumps({"command": args, "exit": result.returncode}))
    return output


def provision() -> tuple[Path, Path, dict[str, str]]:
    root = Path(os.environ.get("RUNNER_TEMP", str(Path.home() / ".local/share/tradingsystem-t05")))
    root = root / ("integration-" + str(uuid4()))
    root.mkdir(parents=True)
    default = (
        Path.home() / ".local/share/tradingsystem-t01/binaries/pgsql/bin"
        if os.name == "nt"
        else Path("/usr/lib/postgresql/18/bin")
    )
    bin_dir = Path(os.environ.get("TS_T05_PG_BIN", str(default)))
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    private(
        [
            sys.executable,
            "scripts/provision_postgres.py",
            "--bin-dir",
            str(bin_dir),
            "--root",
            str(root / "runtime"),
            "--port",
            str(port),
        ],
        dict(os.environ),
    )
    injected = dict(
        line.split("=", 1) for line in (root / "runtime/.test.env").read_text().splitlines()
    )
    return root, bin_dir, {**os.environ, **injected}


def stop(root: Path, bin_dir: Path, env: dict[str, str]) -> None:
    # Stop only this test-owned process; retain cluster, evidence and secrets outside Git.
    exe = "pg_ctl.exe" if os.name == "nt" else "pg_ctl"
    private(
        [str(bin_dir / exe), "-D", str(root / "runtime/cluster"), "-m", "fast", "-w", "stop"], env
    )


def migrate(env: dict[str, str], revision: str = "head") -> None:
    private([sys.executable, "-m", "alembic", "upgrade", revision], env)


@pytest.fixture(scope="module")
def market_env() -> Iterator[dict[str, str]]:
    root, bin_dir, env = provision()
    try:
        migrate(env, "0004_verified_evidence")
        with pytest.MonkeyPatch.context() as patch:
            for key, value in env.items():
                if key.startswith("TS_"):
                    patch.setenv(key, value)
            settings = load_settings()
            engine = open_engine(settings, EnvironmentSecrets())
            cas = LocalCAS(settings.storage_path / "objects")
            raw = EvidenceCapability(cas, "TEST")
            fin = VerifiedCapability(cas, "TEST")
            store = PostgresRuntime(
                engine,
                "TEST",
                definitions=frozenset({TEST_DEF, RAW_DEF, FIN_DEF}),
                capabilities={RAW_OP: raw, FIN_OP: fin},
            )
            now = datetime.fromisoformat("2026-01-01T00:00:00+00:00")
            t02 = store.admit("t05-preserve-t02", 7, POLICY, now)
            for _ in range(2):
                Runtime(store).tick(t02, now, Event())
            pdf, meta, usage = root / "synthetic.pdf", root / "raw.json", root / "usage.txt"
            pdf.write_bytes(make_pdf(revenue="0", unaudited=False))
            meta.write_text(json.dumps(manifest()), encoding="utf-8")
            usage.write_text("SYNTHETIC TEST local receive/store/metadata/display permission")
            raw_run = store.admit_operation(
                "t05-preserve-t03",
                RAW_DEF,
                RAW_OP,
                stage_raw(cas, pdf, meta, usage, "TEST"),
                POLICY,
                now,
            )
            Runtime(store).tick(raw_run, now, Event())
            raw_ref = raw.inspect(engine, raw_run)["evidence"][0]["ref"]
            fin_run = store.admit_operation(
                "t05-preserve-t04",
                FIN_DEF,
                FIN_OP,
                {
                    "action": "extract",
                    "raw_ref": raw_ref,
                    "expected_candidate": None,
                    "verification_ttl_seconds": 600,
                    "usage": {
                        "basis_kind": "SYNTHETIC_FIXTURE",
                        "actor": "TEST:fixture",
                        "reviewed_at": now.isoformat(),
                        "purpose": "synthetic local parse",
                        "allowed_use": "LOCAL_PARSE",
                        "basis_key": cas.put_bytes(b"SYNTHETIC parse"),
                    },
                },
                POLICY,
                now,
            )
            Runtime(store).tick(fin_run, now, Event())
            before = (store.status(t02), raw.inspect(engine, raw_run), fin.inspect(engine, fin_run))
            assert before[0]["state"] == "SUCCEEDED"
            assert before[1]["evidence"] and before[2]["results"]
            migrate(env)
            migrate(env)
            assert before == (
                store.status(t02),
                raw.inspect(engine, raw_run),
                fin.inspect(engine, fin_run),
            )
            assert check_health(settings, EnvironmentSecrets())["ok"]
            print("0004 -> 0005 repeated migration preserves actual T02/T03/T04 identities/results")
            engine.dispose()
        yield env
    finally:
        stop(root, bin_dir, env)


@pytest.fixture
def h(market_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    for key, value in market_env.items():
        if key.startswith("TS_"):
            monkeypatch.setenv(key, value)
    settings = load_settings()
    engine = open_engine(settings, EnvironmentSecrets())
    cap = MarketCapability(LocalCAS(settings.storage_path / "objects"), "TEST")
    store = PostgresRuntime(
        engine, "TEST", definitions=frozenset({DEFINITION}), capabilities={OPERATION: cap}
    )
    yield Harness(engine, cap, store)
    engine.dispose()


class Harness:
    def __init__(self, engine: Engine, cap: MarketCapability, store: PostgresRuntime) -> None:
        self.engine, self.cap, self.store = engine, cap, store

    def now(self) -> datetime:
        with self.engine.connect() as c:
            return cast(datetime, c.scalar(text("SELECT clock_timestamp()")))

    def admit(self, cmd: dict[str, Any], policy: ExecutionPolicy = POLICY) -> str:
        return self.store.admit_operation(
            str(uuid4()),
            DEFINITION,
            OPERATION,
            parse_command(cmd).model_dump(mode="json"),
            policy,
            self.now(),
        )

    def run(self, cmd: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        run = self.admit(cmd)
        Runtime(self.store).tick(run, self.now(), Event())
        assert self.store.status(run)["state"] == "SUCCEEDED"
        return run, self.cap.inspect(self.engine, run)["results"][0]["content"]

    def record(self, kind: str, identity: str | None = None, **changes: Any) -> MarketRecord:
        key = self.cap.cas.put_bytes(b"SYNTHETIC source and permission/availability evidence")
        p = {
            "provider": "SYNTHETIC",
            "source_version": "fixture-v1",
            "source_locator": "SYNTHETIC:row:1",
            "raw_key": key,
            "published_at": "2024-01-06T15:00:00+08:00",
            "published_precision": "SECOND",
            "available_at": "2024-01-06T15:01:00+08:00",
            "availability_basis_key": key,
            "first_observed_at": "2024-01-06T15:02:00+08:00",
            "usage": {
                "basis_kind": "SYNTHETIC_FIXTURE",
                "actor": "TEST:fixture",
                "purpose": "SYNTHETIC engineering",
                "jurisdiction": "SYNTHETIC",
                "recipient": "LOCAL_ONLY",
                "retention": "retain test evidence",
                "deletion": "no cleanup authorized",
                "reviewed_by": "TEST:fixture",
                "reviewed_at": "2024-01-01T00:00:00+08:00",
                "allowed_uses": ["RECEIVE", "STORE", "METADATA", "LOCAL_DISPLAY"],
            },
            "processing_use": "LOCAL_MARKET_NORMALIZE",
            "usage_basis_key": key,
        }
        return MarketRecord.model_validate(
            {
                "contract_version": "de.market-record@1",
                "identity": identity or "SYNTHETIC:" + str(uuid4()),
                "fixture": True,
                "valid_from": "2024-01-01",
                "valid_to": None,
                "provenance": p,
                "data": values()[kind],
                **changes,
            }
        )

    def ingest(
        self, record: MarketRecord, previous: dict[str, str] | None = None
    ) -> dict[str, str]:
        _, result = self.run(
            {
                "action": "ingest",
                "record_key": stage(self.cap.cas, record),
                "expected_previous": previous,
            }
        )
        return cast(dict[str, str], result["member_ref"])

    def chain(self) -> dict[str, Any]:
        rule = self.ingest(self.record("RULE"))
        instrument = values()["INSTRUMENT"]
        instrument["rule_ref"] = rule
        refs = [
            self.ingest(self.record("INSTRUMENT", data=instrument)),
            rule,
            self.ingest(self.record("CALENDAR")),
        ]
        record = self.record("DAILY_BAR")
        bar = SyntheticDailyMarketData((record,)).daily("002594.SZ", record.data.trade_date)  # type: ignore[union-attr]
        refs.append(self.ingest(bar))
        now = self.now().isoformat()
        return {
            "action": "freeze",
            **dict(
                zip(("instrument_ref", "rule_ref", "calendar_ref", "bar_ref"), refs, strict=True)
            ),
            "trade_date": "2024-01-06",
            "requested_as_of": now,
            "cutoff_at": now,
            "pit_mode": "SYSTEM_AVAILABLE",
            "purpose": "TRADING_ACCOUNTING",
        }


def test_empty_migration_and_reentrant() -> None:
    root, bin_dir, env = provision()
    try:
        migrate(env)
        migrate(env)
        with pytest.MonkeyPatch.context() as patch:
            for key, value in env.items():
                if key.startswith("TS_"):
                    patch.setenv(key, value)
            settings = load_settings()
            assert check_health(settings, EnvironmentSecrets())["ok"]
            engine = open_engine(settings, EnvironmentSecrets())
            with engine.connect() as c:
                assert c.scalar(text("SELECT count(*) FROM de.market_versions")) == 0
                assert list(
                    c.scalars(
                        text(
                            "SELECT tablename FROM pg_tables WHERE "
                            "schemaname='de' AND tablename IN "
                            "('opening_observations','opening_outbox') "
                            "ORDER BY tablename"
                        )
                    )
                ) == ["opening_observations", "opening_outbox"]
                assert (
                    c.scalar(
                        text(
                            "SELECT count(*) FROM information_schema.tables WHERE "
                            "table_schema NOT IN ('public','pg_catalog','information_schema')"
                        )
                    )
                    == 119  # prior 114 plus five Learning authority tables.
                )
            engine.dispose()
    finally:
        stop(root, bin_dir, env)


def test_workflow_snapshot_exact_versions_and_append_revision(h: Harness) -> None:
    cmd = h.chain()
    run, result = h.run(cmd)
    saved = result["snapshot"]
    assert len(saved["members"]) == 4
    bar_ref = cmd["bar_ref"]
    with h.engine.connect() as c:
        original = c.scalar(
            text("SELECT content FROM de.market_versions WHERE id=:id"),
            {"id": bar_ref["object_id"]},
        )
    record = MarketRecord.model_validate(original)
    assert h.ingest(record) == bar_ref
    data = record.data.model_dump(mode="json")
    data["close"] = "12.005"
    provenance = record.provenance.model_dump(mode="json")
    provenance.update(
        {
            "source_version": "fixture-correction-v2",
            "available_at": "2024-01-08T15:01:00+08:00",
            "first_observed_at": "2024-01-08T15:02:00+08:00",
        }
    )
    revised = h.record("DAILY_BAR", identity=record.identity, data=data, provenance=provenance)
    new_ref = h.ingest(revised, bar_ref)
    assert new_ref["version"] == "2"
    assert h.cap.inspect(h.engine, run)["results"][0]["content"]["snapshot"] == saved
    _, new = h.run(
        {
            **cmd,
            "bar_ref": new_ref,
            "cutoff_at": h.now().isoformat(),
            "requested_as_of": h.now().isoformat(),
        }
    )
    assert new["snapshot"]["members"][3]["record"]["data"]["close"] == "12.005"
    # The correction cannot enter a cutoff which previously admitted v1.
    historical = {
        **cmd,
        "pit_mode": "MARKET_AVAILABLE",
        "bar_ref": new_ref,
        "cutoff_at": "2024-01-07T16:00:00+08:00",
    }
    rejected = h.admit(historical)
    assert rejected in h.store.recover(h.now())
    historical["bar_ref"] = bar_ref
    h.run(historical)
    # Exact re-freeze deduplicates immutable content, while each Workflow publishes its receipt.
    assert h.run(cmd)[1]["snapshot_ref"] == result["snapshot_ref"]
    run_bad = h.admit(
        {
            "action": "ingest",
            "record_key": stage(
                h.cap.cas,
                h.record("DAILY_BAR", identity=record.identity, data={**data, "close": "12.006"}),
            ),
            "expected_previous": bar_ref,
        }
    )
    claim = h.store.claim(run_bad, h.now())
    assert claim is not None
    with pytest.raises(WorkflowConflict):
        h.store.publish(claim, h.now())


@pytest.mark.parametrize("failure", ["unknown", "future", "cutoff", "rule", "kind", "validity"])
def test_pit_and_reference_rejection(h: Harness, failure: str) -> None:
    cmd = h.chain()
    if failure in {"unknown", "future", "validity"}:
        record = h.record("DAILY_BAR")
        data = record.model_dump(mode="json")
        if failure == "unknown":
            data["provenance"]["available_at"] = None
            data["provenance"]["availability_basis_key"] = None
        elif failure == "future":
            data["provenance"]["available_at"] = (h.now() + timedelta(days=1)).isoformat()
            data["provenance"]["first_observed_at"] = data["provenance"]["available_at"]
        else:
            data["valid_from"] = "2024-01-07"
        record = MarketRecord.model_validate(data)
        if failure == "future":
            with h.engine.connect() as c, pytest.raises(ValueError, match="Future"):
                h.cap.validate(
                    c,
                    {
                        "action": "ingest",
                        "record_key": stage(h.cap.cas, record),
                        "expected_previous": None,
                    },
                )
            return
        cmd["bar_ref"] = h.ingest(record)
        cmd["pit_mode"] = "MARKET_AVAILABLE"
    elif failure == "cutoff":
        cmd["cutoff_at"] = "2024-01-06T15:01:00+08:00"
    elif failure == "rule":
        cmd["rule_ref"] = h.ingest(h.record("RULE"))
    else:
        cmd["bar_ref"] = cmd["calendar_ref"]
    run = h.admit(cmd)
    blocked = h.store.recover(h.now())
    assert run in blocked
    assert h.cap.inspect(h.engine, run)["results"] == []


@pytest.mark.parametrize("status", ["SUSPENDED", "NO_DATA", "CLOSED"])
def test_session_and_quote_states_are_not_zero(h: Harness, status: str) -> None:
    cmd = h.chain()
    data = values()["DAILY_BAR"]
    data["status"] = "NO_DATA" if status == "CLOSED" else status
    data["status_reason"] = "SYNTHETIC suspension notice" if status == "SUSPENDED" else None
    for key in ("open", "high", "low", "close", "volume", "amount"):
        data[key] = None
    if status == "CLOSED":
        cmd["trade_date"] = data["trade_date"] = "2024-01-07"
        data["market_at"] = "2024-01-07T15:00:00+08:00"
    record = h.record("DAILY_BAR", data=data)
    if status == "CLOSED":
        p = record.provenance.model_dump(mode="json")
        p["available_at"] = p["first_observed_at"] = "2024-01-07T16:00:00+08:00"
        record = h.record("DAILY_BAR", data=data, provenance=p)
    cmd["bar_ref"] = h.ingest(record)
    cmd["cutoff_at"] = cmd["requested_as_of"] = h.now().isoformat()
    _, result = h.run(cmd)
    assert result["snapshot"]["members"][3]["record"]["data"]["close"] is None
    assert result["snapshot"]["session"]["status"] == ("CLOSED" if status == "CLOSED" else "OPEN")
    if status == "CLOSED":
        quoted = h.record(
            "DAILY_BAR",
            data={
                **values()["DAILY_BAR"],
                "trade_date": "2024-01-07",
                "market_at": "2024-01-07T15:00:00+08:00",
            },
            provenance=p,
        )
        cmd["bar_ref"] = h.ingest(quoted)
        run = h.admit(cmd)
        assert run in h.store.recover(h.now())


def test_adjusted_analysis_has_exact_origin_and_never_trading(h: Harness) -> None:
    cmd = h.chain()
    data = {
        **values()["DAILY_BAR"],
        "price_basis": "ADJUSTED_DERIVED",
        "derived_from": cmd["bar_ref"],
        "method_version": "SYNTHETIC-factor@1",
        "amount": None,
    }
    cmd["bar_ref"] = h.ingest(h.record("DAILY_BAR", data=data))
    run = h.admit(cmd)
    assert run in h.store.recover(h.now())
    cmd["purpose"] = "ANALYSIS"
    cmd["cutoff_at"] = cmd["requested_as_of"] = h.now().isoformat()
    _, result = h.run(cmd)
    assert (
        result["snapshot"]["members"][3]["record"]["data"]["derived_from"] == data["derived_from"]
    )


@pytest.mark.parametrize("field", ["raw_key", "usage_basis_key", "availability_basis_key"])
def test_source_use_or_bytes_disappearing_blocks_recovery(h: Harness, field: str) -> None:
    cmd = h.chain()
    record = h.record("DAILY_BAR")
    p = record.provenance.model_dump(mode="json")
    key = h.cap.cas.put_bytes(("SYNTHETIC unique basis " + str(uuid4())).encode())
    p[field] = key
    record = h.record("DAILY_BAR", provenance=p)
    cmd["bar_ref"] = h.ingest(record)
    cmd["cutoff_at"] = cmd["requested_as_of"] = h.now().isoformat()
    run = h.admit(cmd)
    # Deliberately corrupt only this test's unique CAS object; preserve failure evidence.
    (h.cap.cas.root / key).write_bytes(b"SYNTHETIC integrity fault")
    assert run in h.store.recover(h.now())
    assert h.cap.inspect(h.engine, run)["results"] == []
    with h.engine.connect() as c, pytest.raises(IntegrityError):
        h.cap.validate(c, cmd)


@pytest.mark.parametrize("action", ["ingest", "freeze"])
def test_atomic_failure_and_response_loss_recovery(h: Harness, action: str) -> None:
    cmd = (
        h.chain()
        if action == "freeze"
        else {
            "action": "ingest",
            "expected_previous": None,
            "record_key": stage(h.cap.cas, h.record("RULE")),
        }
    )
    run = h.admit(cmd)
    claim = h.store.claim(run, h.now())
    assert claim is not None

    def fail(conn: Any, cursor: Any, statement: str, params: Any, context: Any, many: bool) -> None:
        if "INSERT INTO de.t05_outbox" in statement:
            raise RuntimeError("SYNTHETIC transaction fault")

    event.listen(h.engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RuntimeError):
            h.store.publish(claim, h.now())
    finally:
        event.remove(h.engine, "before_cursor_execute", fail)
    with h.engine.connect() as c:
        assert h.cap.publication(c, claim.completion_id) is None
        for table in ("market_versions", "market_snapshots"):
            assert (
                c.scalar(
                    text(f"SELECT count(*) FROM de.{table} WHERE request_id=:q"),
                    {"q": claim.request_id},
                )
                == 0
            )
    result = h.store.publish(claim, h.now())
    # Simulated response loss: no complete call. Durable publication recovery must reconcile it.
    h.store.recover(h.now())
    assert h.store.status(run)["state"] == "SUCCEEDED"
    assert h.cap.inspect(h.engine, run)["results"][0]["result_id"] == result
    with pytest.raises(LeaseLost):
        h.store.publish(claim, h.now())


@pytest.mark.parametrize(
    "lock_point,expire", [("outbox", False), ("identity", False), ("outbox", True)]
)
def test_real_lock_wait_system_time_and_lease(h: Harness, lock_point: str, expire: bool) -> None:
    # All other members must predate the waiting cutoff; only the target bar may fail it.
    snap = h.chain()
    record = h.record("DAILY_BAR")
    cmd = {"action": "ingest", "record_key": stage(h.cap.cas, record), "expected_previous": None}
    run = h.admit(cmd, ExecutionPolicy(3, 600, 1 if expire else 30, 0))
    claim = h.store.claim(run, h.now())
    assert claim is not None
    reached = Event()

    def observe(
        conn: Any, cursor: Any, statement: str, params: Any, context: Any, many: bool
    ) -> None:
        if (lock_point == "outbox" and "LOCK TABLE" in statement) or (
            lock_point == "identity" and "pg_advisory_xact_lock" in statement
        ):
            reached.set()

    with h.engine.connect() as holder:
        transaction = holder.begin()
        if lock_point == "outbox":
            holder.execute(text("LOCK TABLE de.t05_outbox IN ACCESS EXCLUSIVE MODE"))
        else:
            holder.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:id,0))"),
                {"id": record.identity},
            )
        event.listen(h.engine, "before_cursor_execute", observe)
        pool = ThreadPoolExecutor(max_workers=1)
        future = pool.submit(h.store.publish, claim, h.now())
        try:
            assert reached.wait(timeout=3)
            waiting_cutoff = holder.scalar(text("SELECT clock_timestamp()"))
            if expire:
                holder.execute(
                    text("""SELECT pg_sleep(GREATEST(extract(epoch FROM
                    (CAST(:until AS timestamptz)-clock_timestamp())),0)+0.05)"""),
                    {"until": claim.lease_until},
                )
            else:
                holder.execute(text("SELECT pg_sleep(0.05)"))
            released_at = holder.scalar(text("SELECT clock_timestamp()"))
        finally:
            transaction.commit()
            event.remove(h.engine, "before_cursor_execute", observe)
        try:
            if expire:
                with pytest.raises(LeaseLost):
                    future.result(timeout=5)
            else:
                future.result(timeout=5)
        finally:
            pool.shutdown(wait=True)
    with h.engine.connect() as c:
        row = (
            c.execute(
                text("SELECT * FROM de.market_versions WHERE id=:id"), {"id": record.identity}
            )
            .mappings()
            .one_or_none()
        )
        if expire:
            assert row is None and h.cap.publication(c, claim.completion_id) is None
        else:
            assert row is not None and row["system_available_at"] >= released_at > waiting_cutoff
    print(
        json.dumps(
            {
                "case": lock_point,
                "expired": expire,
                "cutoff": str(waiting_cutoff),
                "released_at": str(released_at),
                "lease_until": str(claim.lease_until),
                "system_available_at": str(row["system_available_at"]) if row else None,
            }
        )
    )
    if not expire:
        # An input saved only after this held lock must fail a waiting-time cutoff.
        snap["bar_ref"] = {"object_id": record.identity, "version": "1"}
        snap["cutoff_at"] = snap["requested_as_of"] = waiting_cutoff.isoformat()
        blocked = h.admit(snap)
        assert blocked in h.store.recover(h.now())
        snap["cutoff_at"] = snap["requested_as_of"] = h.now().isoformat()
        _, result = h.run(snap)
        assert result["snapshot"]["input"]["bar_ref"]["object_id"] == record.identity


def test_history_cannot_be_updated_or_deleted(h: Harness) -> None:
    cmd = h.chain()
    h.run(cmd)
    with h.engine.begin() as c:
        row = c.execute(text("SELECT content,content_hash FROM de.market_snapshots LIMIT 1")).one()
        assert digest(row[0]) == row[1]
    for table in ("market_versions", "market_snapshots"):
        with pytest.raises(DBAPIError), h.engine.begin() as c:
            c.execute(text(f"DELETE FROM de.{table}"))


def test_s01_rows_map_to_formal_workflow_without_promoting_fixture_contract(h: Harness) -> None:
    directory = Path(__file__).parent / "fixtures/t05_market_reference"
    fixture = json.loads((directory / "daily_market_data.json").read_bytes())
    calendar = json.loads((directory / "calendar.json").read_bytes())
    rule_ref = h.ingest(
        h.record("RULE")
    )  # Explicit local fictional rule, not S01 null placeholders.
    instrument = {**values()["INSTRUMENT"], "rule_ref": rule_ref}
    inst_ref = h.ingest(h.record("INSTRUMENT", data=instrument))
    cal = {
        **values()["CALENDAR"],
        "start": calendar["sessions"][0]["date"],
        "end": calendar["sessions"][-1]["date"],
        "sessions": [
            {"day": row["date"], "status": "OPEN" if row["is_open"] else "CLOSED"}
            for row in calendar["sessions"]
        ],
    }
    cal_ref = h.ingest(h.record("CALENDAR", data=cal))
    for row in fixture["observations"]:
        status = {"OBSERVED": "TRADED", "MISSING_QUOTE": "NO_DATA", "SUSPENDED": "SUSPENDED"}
        data = {
            **values()["DAILY_BAR"],
            "symbol": row["instrument_id"],
            "trade_date": row["market_date"],
            "status": status[row["status"]],
            "status_reason": row.get("suspension_reason"),
            "market_at": row["published_at"]
            if row["status"] == "SUSPENDED"
            else row["market_date"] + "T15:00:00+08:00",
            **{key: row[key] for key in ("open", "high", "low", "close", "volume")},
            "amount": row["turnover"],
        }
        p = h.record("DAILY_BAR").provenance.model_dump(mode="json")
        p.update(
            {
                "raw_key": h.cap.cas.put_bytes(json.dumps(row).encode()),
                "source_locator": "SYNTHETIC:S01:" + row["case_id"],
                "source_version": "S01@4e377ab",
                "available_at": row["available_at"],
                "published_at": row["published_at"],
                "first_observed_at": row["system_seen_at"],
                "published_precision": "SECOND" if row["published_at"] else "UNKNOWN",
                "availability_basis_key": p["availability_basis_key"]
                if row["available_at"]
                else None,
            }
        )
        record = h.record("DAILY_BAR", data=data, provenance=p)
        ref = h.ingest(record)
        cmd = {
            "action": "freeze",
            "instrument_ref": inst_ref,
            "rule_ref": rule_ref,
            "calendar_ref": cal_ref,
            "bar_ref": ref,
            "trade_date": row["market_date"],
            "cutoff_at": fixture["as_of_probe"]["as_of"],
            "requested_as_of": h.now().isoformat(),
            "pit_mode": "MARKET_AVAILABLE",
            "purpose": "TRADING_ACCOUNTING",
        }
        if row["available_at"] is None or row["available_at"] > cmd["cutoff_at"]:
            run = h.admit(cmd)
            assert run in h.store.recover(h.now())
        else:
            _, result = h.run(cmd)
            saved = result["snapshot"]["members"][3]["record"]["data"]
            assert saved["close"] == row["close"] and saved["amount"] == row["turnover"]
    print("S01 six cases mapped: 3 published / 3 PIT-blocked; null amount preserved")


def test_market_cli_round_trip_and_private_bad_input(h: Harness, tmp_path: Path) -> None:
    cmd = h.chain()
    path = tmp_path / "command.json"
    path.write_text(json.dumps(cmd), encoding="utf-8")
    args = [sys.executable, "-m", "trading_system.cli"]
    # The packaged console entry, same as operator usage.
    args = ["uv", "run", "--locked", "system"]
    output = private(
        [
            *args,
            "market-submit",
            "--command-file",
            str(path),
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
            "3",
        ],
        dict(os.environ),
    )
    receipt = json.loads(output.splitlines()[0])
    assert receipt["state"] == "SUCCEEDED"
    status = json.loads(
        private(
            [*args, "market-status", "--run-id", receipt["run_id"]], dict(os.environ)
        ).splitlines()[0]
    )
    assert status == receipt
    print(
        json.dumps(
            {
                "run_id": receipt["run_id"],
                "snapshot_ref": receipt["results"][0]["content"]["snapshot_ref"],
            }
        )
    )
    sentinel = "SYNTHETIC_PRIVATE_SENTINEL_DO_NOT_LOG"
    path.write_text(json.dumps({"action": sentinel}), encoding="utf-8")
    result = subprocess.run(
        [
            *args,
            "market-submit",
            "--command-file",
            str(path),
            "--key",
            "bad",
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
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1 and sentinel not in result.stdout + result.stderr
    assert "ValidationError" in result.stdout


def test_revision_unknown_cannot_reset_known_availability_floor(h: Harness) -> None:
    cmd = h.chain()
    record = h.record("DAILY_BAR")
    data = record.model_dump(mode="json")
    data["provenance"].update(
        {
            "available_at": "2024-01-08T15:00:00+08:00",
            "first_observed_at": "2024-01-08T16:00:00+08:00",
        }
    )
    v1 = h.ingest(MarketRecord.model_validate(data))
    cmd["bar_ref"] = v1
    cmd["cutoff_at"] = cmd["requested_as_of"] = h.now().isoformat()
    run1, snapshot1 = h.run(cmd)
    data["data"]["close"] = "12.005"
    data["provenance"].update(
        {
            "source_version": "correction-v2",
            "available_at": None,
            "availability_basis_key": None,
            "first_observed_at": "2024-01-09T16:00:00+08:00",
        }
    )
    v2 = h.ingest(MarketRecord.model_validate(data), v1)
    cmd["bar_ref"] = v2
    cmd["pit_mode"] = "MARKET_AVAILABLE"
    unknown_run = h.admit(cmd)
    assert unknown_run in h.store.recover(h.now())
    data["data"]["close"] = "12.006"
    data["provenance"].update(
        {
            "source_version": "correction-v3",
            "available_at": "2024-01-07T15:00:00+08:00",
            "availability_basis_key": record.provenance.availability_basis_key,
            "first_observed_at": "2024-01-10T16:00:00+08:00",
        }
    )
    rejected_run = h.admit(
        {
            "action": "ingest",
            "expected_previous": v2,
            "record_key": stage(h.cap.cas, MarketRecord.model_validate(data)),
        }
    )
    claim = h.store.claim(rejected_run, h.now())
    assert claim is not None
    with pytest.raises(WorkflowConflict, match="Correction"):
        h.store.publish(claim, h.now())
    assert h.cap.inspect(h.engine, run1)["results"][0]["content"] == snapshot1
    with h.engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT count(*) FROM de.market_versions WHERE id=:id"),
                {"id": record.identity},
            )
            == 2
        )
    print("F1 known->unknown->earlier-known rejected; original Ref/Snapshot retained")


def test_date_future_with_unknown_availability_rejected(h: Harness) -> None:
    record = h.record("RULE")
    data = record.model_dump(mode="json")
    data["provenance"].update(
        {
            "published_precision": "DATE",
            "published_at": "2099-01-01",
            "available_at": None,
            "availability_basis_key": None,
        }
    )
    data["provenance"].update(
        {
            "published_date_timezone": "Asia/Shanghai",
            "published_date_timezone_basis_key": h.cap.cas.put_bytes(
                b"SYNTHETIC source DATE labels use Asia/Shanghai"
            ),
        }
    )
    run = h.admit(
        {
            "action": "ingest",
            "expected_previous": None,
            "record_key": stage(h.cap.cas, MarketRecord.model_validate(data)),
        }
    )
    assert run in h.store.recover(h.now())
    assert h.cap.inspect(h.engine, run)["results"] == []


def test_date_timezone_equivalent_availability_has_same_result(h: Harness) -> None:
    cmd = h.chain()
    for available in ("2024-01-06T00:01:00+08:00", "2024-01-05T16:01:00Z"):
        record = h.record("RULE")
        data = record.model_dump(mode="json")
        data["provenance"].update(
            {"published_precision": "DATE", "published_at": "2024-01-06", "available_at": available}
        )
        data["provenance"].update(
            {
                "published_date_timezone": "Asia/Shanghai",
                "published_date_timezone_basis_key": h.cap.cas.put_bytes(
                    b"SYNTHETIC source DATE labels use Asia/Shanghai"
                ),
            }
        )
        # Date labels in this test are explicitly SYNTHETIC Asia/Shanghai labels.
        rule_ref = h.ingest(MarketRecord.model_validate(data))
        instrument = {**values()["INSTRUMENT"], "rule_ref": rule_ref}
        cmd["rule_ref"] = rule_ref
        cmd["instrument_ref"] = h.ingest(h.record("INSTRUMENT", data=instrument))
        cmd["cutoff_at"] = cmd["requested_as_of"] = h.now().isoformat()
        _, result = h.run(cmd)
        assert (
            result["snapshot"]["members"][1]["record"]["provenance"]["published_at"] == "2024-01-06"
        )


def test_unknown_revision_cannot_be_promoted_by_provenance_only(h: Harness) -> None:
    record = h.record("DAILY_BAR")
    data = record.model_dump(mode="json")
    data["provenance"].update({"available_at": None, "availability_basis_key": None})
    previous = h.ingest(MarketRecord.model_validate(data))
    data["provenance"].update(
        {
            "source_version": "SYNTHETIC-new-proof-only",
            "available_at": "2024-01-07T15:00:00+08:00",
            "availability_basis_key": record.provenance.availability_basis_key,
            "first_observed_at": "2024-01-08T16:00:00+08:00",
        }
    )
    run = h.admit(
        {
            "action": "ingest",
            "expected_previous": previous,
            "record_key": stage(h.cap.cas, MarketRecord.model_validate(data)),
        }
    )
    claim = h.store.claim(run, h.now())
    assert claim is not None
    with pytest.raises(WorkflowConflict, match="Availability-only"):
        h.store.publish(claim, h.now())


def test_date_unknown_timezone_blocks_qualification(h: Harness) -> None:
    data = h.record("RULE").model_dump(mode="json")
    data["provenance"].update({"published_precision": "DATE", "published_at": "2024-01-06"})
    run = h.admit(
        {
            "action": "ingest",
            "expected_previous": None,
            "record_key": stage(h.cap.cas, MarketRecord.model_validate(data)),
        }
    )
    assert run in h.store.recover(h.now())


def test_additive_date_fields_preserve_original_cas_payload(h: Harness) -> None:
    cmd = h.chain()
    original = h.record("DAILY_BAR").model_dump(mode="json")
    # A pre-F2 record omits the new optional fields; retain and verify those actual bytes.
    original["provenance"].pop("published_date_timezone")
    original["provenance"].pop("published_date_timezone_basis_key")
    key = h.cap.cas.put_bytes(json.dumps(original).encode())
    _, result = h.run({"action": "ingest", "record_key": key, "expected_previous": None})
    cmd["bar_ref"] = result["member_ref"]
    cmd["cutoff_at"] = cmd["requested_as_of"] = h.now().isoformat()
    _, snapshot = h.run(cmd)
    assert snapshot["snapshot"]["members"][3]["record"] == original
