"""Real PG18, formal Workflow boundary, purely local deterministic Fake."""

import io
import json
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from time import sleep
from typing import Any
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import Engine, event, text
from sqlalchemy.exc import DBAPIError

from tests.test_market_integration import migrate, private, provision, stop
from tests.test_model_contract import command
from trading_system.model.application import (
    CapabilityRoute,
    Command,
    ConfiguredModel,
    RoutingConfig,
)
from trading_system.model.contracts import DEFINITION, OPERATION, ProviderReply, ProviderRequest
from trading_system.model.fake import FakeProvider
from trading_system.model.infrastructure import GatewayCapability, stage
from trading_system.platform.cas import LocalCAS
from trading_system.platform.clock import FixedClock
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine
from trading_system.platform.observability import StructuredLogger
from trading_system.platform.secrets import EnvironmentSecrets, SecretRedactor
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy, LeaseLost, WorkflowConflict
from trading_system.workflow.infrastructure import PostgresRuntime

pytestmark = pytest.mark.integration
NOW = datetime(2026, 10, 27, 9, tzinfo=UTC)
POLICY = ExecutionPolicy(3, 600, 30, 0)


@pytest.fixture(scope="module")
def model_env() -> Iterator[dict[str, str]]:
    root, binary, env = provision()
    try:
        migrate(env, "0005_market_reference")
        # Seed actual T02 and T05 histories on 0005 using unchanged public test
        # harnesses, then compare every pre-existing row through 0006.
        seed = """from datetime import UTC, datetime
from threading import Event
from tests.test_market_integration import Harness, POLICY
from trading_system.de.market.infrastructure import MarketCapability
from trading_system.de.market_contracts import DEFINITION, OPERATION
from trading_system.platform.cas import LocalCAS
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine
from trading_system.platform.secrets import EnvironmentSecrets
from trading_system.workflow.infrastructure import PostgresRuntime
from trading_system.workflow.application import Runtime
s=load_settings()
e=open_engine(s,EnvironmentSecrets())
store=PostgresRuntime(e,'TEST')
now=datetime.now(UTC)
run=store.admit('t06-preserve-t02',7,POLICY,now)
for _ in range(2): Runtime(store).tick(run,now,Event())
assert store.status(run)['state']=='SUCCEEDED'
cap=MarketCapability(LocalCAS(s.storage_path/'objects'),'TEST')
store=PostgresRuntime(e,'TEST',definitions=frozenset({DEFINITION}),capabilities={OPERATION:cap})
h=Harness(e,cap,store)
h.run(h.chain())
e.dispose()
"""
        private([sys.executable, "-c", seed], env)
        # Preserve exact existing table/column identities across incremental upgrade.
        script = """import hashlib, json
from sqlalchemy import text
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine
from trading_system.platform.secrets import EnvironmentSecrets
e=open_engine(load_settings(),EnvironmentSecrets())
with e.connect() as c:
 print(c.execute(text(\"SELECT table_schema,table_name,column_name,data_type \"
 \"FROM information_schema.columns WHERE table_schema IN ('workflow','de','platform') \"
 \"AND NOT (table_schema='platform' AND table_name IN \"
 \"('fill_deliveries','fill_delivery_acks')) \"
 \"AND NOT (table_schema='de' AND table_name IN \"
 \"('opening_observations','opening_outbox')) \"
 \"AND NOT (table_schema='workflow' AND table_name IN \"
 \"('reevaluation_inputs','reevaluations','reevaluation_outbox',\"
 \"'reevaluation_routes','monitoring_inputs','monitoring_requests',\"
 \"'monitoring_outbox','schedule_definitions','schedule_events')) ORDER BY 1,2,3\")).all())
 tables=c.execute(text("SELECT table_schema,table_name FROM information_schema.tables "
 "WHERE table_schema IN ('workflow','de','platform') "
 "AND NOT (table_schema='platform' AND table_name IN "
 "('fill_deliveries','fill_delivery_acks')) "
 "AND NOT (table_schema='de' AND table_name IN "
 "('opening_observations','opening_outbox')) "
 "AND NOT (table_schema='workflow' AND table_name IN "
 "('reevaluation_inputs','reevaluations','reevaluation_outbox',"
 "'reevaluation_routes','monitoring_inputs','monitoring_requests',"
 "'monitoring_outbox','schedule_definitions','schedule_events')) ORDER BY 1,2")).all()
 for schema,table in tables:
  rows=c.execute(text('SELECT row_to_json(t)::text FROM '+schema+'.'+table+' t')).scalars()
  body=json.dumps(sorted(rows),separators=(',',':')).encode()
  print(schema+'.'+table,hashlib.sha256(body).hexdigest())
e.dispose()
"""
        # Preserve every old table/column/row; exclude only T14's two D&E and
        # T15's four Main additions, whose existence/count/history is tested separately.
        before = private([sys.executable, "-c", script], env)
        migrate(env)
        migrate(env)
        assert before == private([sys.executable, "-c", script], env)
        yield env
    finally:
        stop(root, binary, env)


@pytest.fixture
def setup(
    model_env: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[tuple[Engine, GatewayCapability, PostgresRuntime, io.StringIO]]:
    for key, value in model_env.items():
        if key.startswith("TS_"):
            monkeypatch.setenv(key, value)
    engine = open_engine(load_settings(), EnvironmentSecrets())
    stream = io.StringIO()
    clock = FixedClock(NOW)
    redactor = SecretRedactor((EnvironmentSecrets().get("TS_DB_PASSWORD"),))
    cap = GatewayCapability(
        engine,
        LocalCAS(tmp_path / "objects"),
        "TEST",
        clock,
        StructuredLogger(stream, clock, redactor),
        redactor,
    )
    store = PostgresRuntime(
        engine,
        "TEST",
        definitions=frozenset({DEFINITION}),
        fixed_test_time=True,
        capabilities={OPERATION: cap},
    )
    try:
        yield engine, cap, store, stream
    finally:
        engine.dispose()


def admit(
    cap: GatewayCapability,
    store: PostgresRuntime,
    cmd: Command | None = None,
    key: str | None = None,
) -> str:
    cmd = cmd or command(prompt_name=str(uuid4()))
    inputs = stage(cap.engine, cap.cas, cmd, "TEST", cap.redactor)
    return store.admit_operation(key or str(uuid4()), DEFINITION, OPERATION, inputs, POLICY, NOW)


def test_workflow_response_trace_and_immutable_history(setup: Any) -> None:
    engine, cap, store, stream = setup
    run = admit(cap, store)
    claim = Runtime(store).tick(run, NOW, Event())
    assert claim is not None
    assert store.status(run)["state"] == "SUCCEEDED"
    details = cap.inspect(run)["model_calls"]
    assert len(details) == 1
    row = details[0]
    assert row["model_run_id"] == claim.request_id
    assert row["workflow_attempt_id"] == claim.attempt_id
    assert row["telemetry"]["actual_model"] == "fake-text@1"
    usage = row["telemetry"]["usage"]
    assert usage["provenance"] == "DETERMINISTIC_FAKE"
    assert usage["cost_amount"] is None and usage["currency"] is None
    assert row["telemetry"]["latency_seconds"] >= 0
    response = cap.response(claim.request_id)
    assert response is not None and response.call_id == row["call_id"]
    other = admit(cap, store, command(prompt_name=str(uuid4()), input={"value": 6}))
    other_claim = Runtime(store).tick(other, NOW, Event())
    assert other_claim is not None
    other_response = cap.response(other_claim.request_id)
    assert other_response is not None and other_response.content != response.content
    logs = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert logs[0]["request_id"] == claim.request_id
    assert logs[0]["attempt_id"] == claim.attempt_id
    assert "Summarize" not in stream.getvalue() and '"value"' not in stream.getvalue()
    with engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT count(*) FROM model.outbox WHERE result_id=:id"),
                {"id": row["result_id"]},
            )
            == 1
        )
    for table in ("runs", "calls", "outcomes", "results", "publications", "outbox", "prompts"):
        with pytest.raises(DBAPIError), engine.begin() as c:
            c.execute(
                text(
                    f"UPDATE model.{table} SET "
                    + (
                        "version=version"
                        if table == "prompts"
                        else "call_id=call_id"
                        if table == "outcomes"
                        else "id=id"
                    )
                )
            )


def test_duplicate_and_prompt_conflict_and_snapshot_secret(setup: Any) -> None:
    engine, cap, store, _ = setup
    cmd = command(prompt_name=str(uuid4()))
    key = str(uuid4())
    run = admit(cap, store, cmd, key)
    assert admit(cap, store, cmd, key) == run
    with pytest.raises(WorkflowConflict):
        admit(cap, store, cmd.model_copy(update={"input": {"changed": True}}), key)
    with pytest.raises(WorkflowConflict):
        admit(cap, store, cmd.model_copy(update={"template": "Different ${input}"}))
    for member in ({"api_key": "hidden"}, {"secret": "hidden"}, {"text": "secret-sentinel"}):
        with pytest.raises(ValueError):
            stage(
                engine,
                cap.cas,
                command(input=member),
                "TEST",
                SecretRedactor((SecretStr("secret-sentinel"),)),
            )
    with pytest.raises(ValueError):
        stage(engine, cap.cas, cmd, "PROD", cap.redactor)
    with pytest.raises(ValueError):
        GatewayCapability(engine, cap.cas, "DEV", cap.clock, cap.logger, cap.redactor)


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("error", "PROVIDER_ERROR"),
        ("timeout", "PROVIDER_TIMEOUT"),
        ("malformed", "MALFORMED_RESPONSE"),
        ("identity_mismatch", "IDENTITY_MISMATCH"),
        ("missing_identity", "MISSING_ACTUAL_IDENTITY"),
        ("truncated", "CONTEXT_TRUNCATED"),
        ("missing_usage", None),
    ],
)
def test_failures_and_missing_metadata(setup: Any, mode: str, expected: str | None) -> None:
    engine, cap, store, _ = setup
    run = admit(cap, store, command(prompt_name=str(uuid4()), mode=mode))
    claim = store.claim(run, NOW)
    assert claim is not None
    if expected:
        with pytest.raises(ValueError):
            store.publish(claim, NOW)
        assert not store.status(run)["requests"][0]["result_ref"]
        store.fail(claim, NOW)
    else:
        store.publish(claim, NOW)
        store.complete(claim, NOW)
    rows = cap.inspect(run)["model_calls"]
    assert rows[-1]["telemetry"]["failure"] == expected
    assert rows[-1]["telemetry"]["usage"]["cost_amount"] is None
    if mode == "missing_identity":
        assert rows[-1]["telemetry"]["actual_model"] is None
    if mode == "missing_usage":
        assert rows[-1]["telemetry"]["usage"]["input_tokens"] is None
    if mode in {"error", "timeout"}:
        assert len(rows) == 2  # Provider retry under one Workflow Attempt.
        store.recover(NOW)
        next_claim = store.claim(run, NOW)
        assert next_claim is not None and next_claim.attempt_id != claim.attempt_id
        assert next_claim.request_id == claim.request_id
        with pytest.raises(ValueError):
            store.publish(next_claim, NOW)
        all_rows = cap.inspect(run)["model_calls"]
        assert len(all_rows) == 4 and len({r["call_id"] for r in all_rows}) == 4
        store.fail(next_claim, NOW)


def test_publication_rollback_and_lost_response_reconcile(setup: Any) -> None:
    engine, cap, store, _ = setup
    run = admit(cap, store)
    claim = store.claim(run, NOW)
    assert claim is not None

    def crash(
        c: Any, cursor: Any, statement: str, parameters: Any, context: Any, executemany: bool
    ) -> None:
        if "INSERT INTO model.outbox" in statement:
            raise RuntimeError("injected publication rollback")

    event.listen(engine, "before_cursor_execute", crash)
    try:
        with pytest.raises(RuntimeError):
            store.publish(claim, NOW)
    finally:
        event.remove(engine, "before_cursor_execute", crash)
    assert len(cap.inspect(run)["model_calls"]) == 1
    assert cap.inspect(run)["model_calls"][0]["result_id"] is None
    store.recover(NOW + timedelta(seconds=31))
    store.recover(NOW + timedelta(seconds=31))
    next_claim = store.claim(run, NOW + timedelta(seconds=31))
    assert next_claim is not None
    with pytest.raises(LeaseLost):
        store.publish(claim, NOW + timedelta(seconds=31))
    result = store.publish(next_claim, NOW + timedelta(seconds=31))
    # Deliberately lose response before complete. Recovery finds the publication.
    store.recover(NOW + timedelta(seconds=32))
    assert store.status(run)["state"] == "SUCCEEDED"
    assert len(cap.inspect(run)["model_calls"]) == 1
    assert cap.inspect(run)["model_calls"][0]["result_id"] == result


def test_interrupted_fake_and_unknown_adapter_block(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, cap, store, _ = setup
    run = admit(cap, store)
    claim = store.claim(run, NOW)
    assert claim is not None
    original = FakeProvider.generate

    def crash(self: FakeProvider, request: ProviderRequest) -> ProviderReply:
        raise SystemExit("simulated worker death")

    monkeypatch.setattr(FakeProvider, "generate", crash)
    with pytest.raises(SystemExit):
        store.publish(claim, NOW)
    assert cap.inspect(run)["model_calls"][0]["telemetry"] is None
    monkeypatch.setattr(FakeProvider, "generate", original)
    store.recover(NOW + timedelta(seconds=31))
    store.recover(NOW + timedelta(seconds=31))
    next_claim = store.claim(run, NOW + timedelta(seconds=31))
    assert next_claim is not None
    store.publish(next_claim, NOW + timedelta(seconds=31))
    store.complete(next_claim, NOW + timedelta(seconds=31))
    rows = cap.inspect(run)["model_calls"]
    assert len(rows) == 2 and rows[0]["call_id"] != rows[1]["call_id"]
    assert rows[0]["telemetry"]["failure"] == "INTERRUPTED_LOCAL_FAKE"
    assert rows[0]["telemetry"]["usage"]["input_tokens"] is None
    assert rows[0]["telemetry"]["latency_seconds"] is None
    blocked = admit(cap, store)
    monkeypatch.setattr(cap, "provider", object())
    assert blocked in store.recover(NOW)
    assert store.claim(blocked, NOW) is None


def test_cli_frozen_input_and_private_output(model_env: dict[str, str], tmp_path: Path) -> None:
    path = tmp_path / "command.json"
    path.write_text(command(prompt_name=str(uuid4())).model_dump_json(), encoding="utf-8")
    args = [
        sys.executable,
        "-c",
        "from trading_system.cli import main; raise SystemExit(main())",
        "model-submit",
        "--command-file",
        str(path),
        "--key",
        str(uuid4()),
        "--max-attempts",
        "3",
        "--elapsed-seconds",
        "60",
        "--lease-seconds",
        "20",
        "--backoff-seconds",
        "0",
        "--limit",
        "1",
    ]
    output = private(args, model_env)
    assert '"SUCCEEDED"' in output and '"call_id"' in output
    assert '"Summarize' not in output and '"response"' not in output
    assert model_env["TS_DB_PASSWORD"] not in output
    path.write_text('{"bad":"private-sentinel"}', encoding="utf-8")
    result = subprocess.run(args, env=model_env, capture_output=True, text=True, check=False)
    assert result.returncode == 1
    assert "private-sentinel" not in result.stdout + result.stderr
    assert "Traceback" not in result.stdout + result.stderr


def test_exception_journal_never_stores_exception_body(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, cap, store, stream = setup
    run = admit(cap, store)
    claim = store.claim(run, NOW)
    assert claim is not None

    def explode(self: FakeProvider, request: ProviderRequest) -> ProviderReply:
        raise RuntimeError("secret-exception-sentinel " + request.input_json)

    monkeypatch.setattr(FakeProvider, "generate", explode)
    with pytest.raises(ValueError):
        store.publish(claim, NOW)
    row = cap.inspect(run)["model_calls"][0]
    assert row["telemetry"]["failure"] == "PROVIDER_EXCEPTION"
    assert row["telemetry"]["actual_model"] is None
    assert row["telemetry"]["usage"]["input_tokens"] is None
    with engine.connect() as c:
        bodies = str(c.execute(text("SELECT content FROM model.outcomes")).all())
    assert "secret-exception-sentinel" not in bodies + stream.getvalue()
    assert cap.response(claim.request_id) is None


def test_real_lease_expiry_preserves_call_but_fences_publication(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, cap, _, _ = setup
    store = PostgresRuntime(
        engine, "TEST", definitions=frozenset({DEFINITION}), capabilities={OPERATION: cap}
    )
    inputs = stage(engine, cap.cas, command(prompt_name=str(uuid4())), "TEST", cap.redactor)
    run = store.admit_operation(
        str(uuid4()), DEFINITION, OPERATION, inputs, ExecutionPolicy(3, 60, 0.3, 0), NOW
    )
    claim = store.claim(run, NOW)
    assert claim is not None
    original = FakeProvider.generate

    def slow(self: FakeProvider, request: ProviderRequest) -> ProviderReply:
        sleep(0.4)  # Real local execution exceeds the server-time lease.
        return original(self, request)

    monkeypatch.setattr(FakeProvider, "generate", slow)
    with pytest.raises(LeaseLost):
        store.publish(claim, NOW)
    rows = cap.inspect(run)["model_calls"]
    assert len(rows) == 1 and rows[0]["result_id"] is None
    assert rows[0]["telemetry"]["latency_seconds"] >= 0.4
    monkeypatch.setattr(FakeProvider, "generate", original)
    store.recover(NOW)
    store.recover(NOW)
    next_claim = store.claim(run, NOW)
    assert next_claim is not None
    store.publish(next_claim, NOW)
    store.complete(next_claim, NOW)
    assert store.status(run)["state"] == "SUCCEEDED"
    assert len(cap.inspect(run)["model_calls"]) == 1  # Reuses recorded response.


def test_snapshot_corruption_and_missing_prompt_block_before_call(setup: Any) -> None:
    engine, cap, store, _ = setup
    run = admit(cap, store)
    with engine.connect() as c:
        inputs = c.scalar(
            text("SELECT specification->'inputs' FROM workflow.runs WHERE id=:id"), {"id": run}
        )
    cap.cas._path(inputs["snapshot_ref"]).write_bytes(b"corrupt")
    assert run in store.recover(NOW)
    assert store.claim(run, NOW) is None
    assert cap.inspect(run)["model_calls"] == []
    # A valid CAS object alone cannot substitute for a registered exact prompt.
    cmd = command(prompt_name=str(uuid4()))
    from trading_system.model.application import canonical, digest, snapshot

    encoded = canonical(snapshot(cmd))
    unstaged = {
        "snapshot_ref": cap.cas.put_bytes(encoded),
        "snapshot_hash": digest(encoded),
        "environment": "TEST",
    }
    missing = store.admit_operation(str(uuid4()), DEFINITION, OPERATION, unstaged, POLICY, NOW)
    assert missing in store.recover(NOW)
    assert store.claim(missing, NOW) is None


def test_routing_admission_and_frozen_config_recovery(setup: Any) -> None:
    engine, cap, store, _ = setup
    routing = RoutingConfig(
        version="t06-test-routing@2",
        capabilities=(CapabilityRoute(capability="summarize", alias="alternate"),),
        models=(ConfiguredModel(alias="alternate"), ConfiguredModel(alias="local-ci")),
    )
    # Invalid labels and existing-but-wrong pair never reach CAS/Prompt/Workflow/call.
    with engine.connect() as c:
        before = c.scalar(text("SELECT count(*) FROM model.calls"))
    for cmd, config in (
        (command(capability="unconfigured-capability"), routing),
        (command(alias="missing-alias"), routing),
        (command(), routing),
        (command().model_copy(update={"provider": "conflicting-target"}), routing),
    ):
        with pytest.raises(ValueError):
            stage(engine, cap.cas, cmd, "TEST", cap.redactor, routing=config)
    assert not cap.cas.root.exists()
    with engine.connect() as c:
        assert c.scalar(text("SELECT count(*) FROM model.calls")) == before
    cmd = command(prompt_name=str(uuid4()), alias="alternate")
    inputs = stage(engine, cap.cas, cmd, "TEST", cap.redactor, routing=routing)
    run = store.admit_operation(str(uuid4()), DEFINITION, OPERATION, inputs, POLICY, NOW)
    claim = store.claim(run, NOW)
    assert claim is not None
    # New capability instance uses today's default config for new admission, but
    # recovery must continue the alternate alias frozen in this old request.
    recovered = GatewayCapability(engine, cap.cas, "TEST", cap.clock, cap.logger, cap.redactor)
    resumed = PostgresRuntime(
        engine,
        "TEST",
        definitions=frozenset({DEFINITION}),
        fixed_test_time=True,
        capabilities={OPERATION: recovered},
    )
    resumed.recover(NOW + timedelta(seconds=31))
    resumed.recover(NOW + timedelta(seconds=31))
    new_claim = resumed.claim(run, NOW + timedelta(seconds=31))
    assert new_claim is not None
    resumed.publish(new_claim, NOW + timedelta(seconds=31))
    resumed.complete(new_claim, NOW + timedelta(seconds=31))
    row = recovered.inspect(run)["model_calls"][0]
    assert row["context"]["alias"] == "alternate"
    assert row["context"]["routing_version"] == "t06-test-routing@2"
    assert row["telemetry"]["actual_provider"] == "deterministic-local-fake"
    assert resumed.status(run)["state"] == "SUCCEEDED"
    # Repointing snapshot members cannot silently change the admitted resolution.
    from trading_system.model.application import canonical, digest

    frozen = json.loads(cap.cas.read(inputs["snapshot_ref"]))
    frozen["resolved_route"]["alias"] = "local-ci"
    encoded = canonical(frozen)
    tampered = {
        "environment": "TEST",
        "snapshot_ref": cap.cas.put_bytes(encoded),
        "snapshot_hash": digest(encoded),
    }
    blocked = resumed.admit_operation(str(uuid4()), DEFINITION, OPERATION, tampered, POLICY, NOW)
    assert blocked in resumed.recover(NOW)
    assert resumed.claim(blocked, NOW) is None
