"""Formal Main admission/publication against a private PG18 TEST cluster."""

import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Engine, event, text
from sqlalchemy.exc import DBAPIError

from tests.test_market_integration import migrate, private, provision, stop
from trading_system.governance.contracts import (
    DEFINITION,
    FAMILY,
    METHOD,
    OPERATION,
    ScopeParameters,
)
from trading_system.governance.evaluator import evaluate_scope
from trading_system.governance.infrastructure import GovernanceStore
from trading_system.platform.cas import LocalCAS
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine
from trading_system.platform.secrets import EnvironmentSecrets, SecretRedactor
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy, LeaseLost, WorkflowConflict
from trading_system.workflow.infrastructure import PostgresRuntime

pytestmark = pytest.mark.integration
NOW = datetime(2026, 10, 27, 12, tzinfo=UTC)
BUDGET = ExecutionPolicy(3, 600, 30, 0)
ACTOR = {"actor": "SYNTHETIC_TEST_OPERATOR", "reason": "SYNTHETIC_TEST_ONLY"}


def parameters(*, allow: bool = True) -> ScopeParameters:
    ref = {"object_id": "SYNTHETIC_TEST_INSTRUMENT", "version": "1"}
    return ScopeParameters.model_validate(
        {
            "provenance": "SYNTHETIC_TEST",
            "allowed": [ref] if allow else [],
            "denied": [] if allow else [ref],
            "unlisted_behavior": "INDETERMINATE",
        }
    )


def inputs(subject: str | None = "SYNTHETIC_TEST_INSTRUMENT") -> dict[str, Any]:
    return {
        "provenance": "SYNTHETIC_TEST",
        "subject_ref": None if subject is None else {"object_id": subject, "version": "1"},
        "as_of": NOW.isoformat(),
        "evaluation_type": "DECISION_PREFLIGHT",
    }


@pytest.fixture(scope="module")
def governance_env() -> Iterator[dict[str, str]]:
    root, binary, env = provision()
    try:
        migrate(env, "0006_model_gateway")
        seed = """from datetime import UTC,datetime
from threading import Event
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine
from trading_system.platform.secrets import EnvironmentSecrets
from trading_system.workflow.infrastructure import PostgresRuntime
from trading_system.workflow.contracts import ExecutionPolicy
from trading_system.workflow.application import Runtime
e=open_engine(load_settings(),EnvironmentSecrets())
s=PostgresRuntime(e,'TEST')
n=datetime.now(UTC)
r=s.admit('t07-preserve-t02',7,ExecutionPolicy(3,600,30,0),n)
for _ in range(2): Runtime(s).tick(r,n,Event())
assert s.status(r)['state']=='SUCCEEDED'
e.dispose()
"""
        private([sys.executable, "-c", seed], env)
        fingerprint = """import hashlib,json
from sqlalchemy import text
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine
from trading_system.platform.secrets import EnvironmentSecrets
e=open_engine(load_settings(),EnvironmentSecrets())
with e.connect() as c:
 tables=c.execute(text("SELECT table_schema,table_name FROM information_schema.tables "
 "WHERE table_schema IN ('workflow','de','platform','model') "
 "AND NOT (table_schema='platform' AND table_name IN "
 "('fill_deliveries','fill_delivery_acks')) "
 "AND NOT (table_schema='de' AND table_name IN "
 "('opening_observations','opening_outbox')) "
 "AND NOT (table_schema='workflow' AND table_name IN "
 "('reevaluation_inputs','reevaluations','reevaluation_outbox',"
 "'reevaluation_routes','monitoring_inputs','monitoring_requests',"
 "'monitoring_outbox','schedule_definitions','schedule_events')) ORDER BY 1,2")).all()
 print(c.execute(text("SELECT table_schema,table_name,column_name,data_type FROM "
 "information_schema.columns WHERE table_schema IN ('workflow','de','platform','model') "
 "AND NOT (table_schema='platform' AND table_name IN "
 "('fill_deliveries','fill_delivery_acks')) "
 "AND NOT (table_schema='de' AND table_name IN "
 "('opening_observations','opening_outbox')) "
 "AND NOT (table_schema='workflow' AND table_name IN "
 "('reevaluation_inputs','reevaluations','reevaluation_outbox',"
 "'reevaluation_routes','monitoring_inputs','monitoring_requests',"
 "'monitoring_outbox','schedule_definitions','schedule_events')) ORDER BY 1,2,3")).all())
 for s,t in tables:
  rows=c.execute(text('SELECT row_to_json(t)::text FROM '+s+'.'+t+' t')).scalars()
  print(s+'.'+t,hashlib.sha256(json.dumps(sorted(rows)).encode()).hexdigest())
e.dispose()
"""
        # T14 adds two D&E tables; T15 adds four exact Main tables. Compare every old
        # table/column/row unchanged; their presence is checked by the empty
        # migration test rather than mistaking an addition for data corruption.
        before = private([sys.executable, "-c", fingerprint], env)
        migrate(env)
        migrate(env)
        assert before == private([sys.executable, "-c", fingerprint], env)
        # A second empty cluster proves 0001 -> 0007, not just incremental upgrade.
        empty_root, empty_binary, empty_env = provision()
        try:
            migrate(empty_env)
            migrate(empty_env)
        finally:
            stop(empty_root, empty_binary, empty_env)
        yield env
    finally:
        stop(root, binary, env)


@pytest.fixture
def setup(
    governance_env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Engine, GovernanceStore, PostgresRuntime]]:
    for key, value in governance_env.items():
        if key.startswith("TS_"):
            monkeypatch.setenv(key, value)
    engine = open_engine(load_settings(), EnvironmentSecrets())
    cap = GovernanceStore(
        engine,
        LocalCAS(load_settings().storage_path / "objects"),
        "TEST",
        {METHOD: evaluate_scope},
        SecretRedactor((EnvironmentSecrets().get("TS_DB_PASSWORD"),)),
    )
    # One fixed family in this private TEST cluster; unique immutable versions.
    store = PostgresRuntime(
        engine,
        "TEST",
        definitions=frozenset({DEFINITION}),
        capabilities={OPERATION: cap},
        fixed_test_time=True,
    )
    try:
        yield engine, cap, store
    finally:
        engine.dispose()


def generation(engine: Engine) -> int:
    with engine.connect() as c:
        value = c.scalar(
            text("SELECT generation FROM governance.heads WHERE family=:f"), {"f": FAMILY}
        )
        return int(value or 0)


def install(engine: Engine, cap: GovernanceStore, *, allow: bool = True) -> str:
    version = str(uuid4())
    cap.register(version, parameters(allow=allow), method=METHOD, **ACTOR)
    cap.approve_test(version, **ACTOR)
    cap.activate_test(version, expected_generation=generation(engine), **ACTOR)
    return version


def admit(
    cap: GovernanceStore,
    store: PostgresRuntime,
    value: dict[str, Any] | None = None,
    *,
    key: str | None = None,
) -> str:
    return store.admit_operation(
        key or str(uuid4()),
        DEFINITION,
        OPERATION,
        value if value is not None else inputs(),
        BUDGET,
        NOW,
        admission=cap,
    )


def frozen(engine: Engine, run: str) -> dict[str, Any]:
    with engine.connect() as c:
        return dict(
            c.execute(
                text("SELECT specification FROM workflow.runs WHERE id=:id"), {"id": run}
            ).scalar_one()["inputs"]
        )


def finish(cap: GovernanceStore, store: PostgresRuntime, run: str) -> tuple[str, str]:
    Runtime(store).tick(run, NOW, Event())
    status = store.status(run)
    assert status["state"] == "SUCCEEDED"
    result = str(status["requests"][0]["result_ref"])
    return result, cap.reevaluate(result).outcome


def test_freeze_new_head_old_run_recovery_and_exact_reevaluation(
    setup: tuple[Engine, GovernanceStore, PostgresRuntime],
) -> None:
    engine, cap, store = setup
    old = install(engine, cap)
    key = str(uuid4())
    run = admit(cap, store, key=key)
    original = frozen(engine, run)
    install(engine, cap, allow=False)
    # A new composition root has no process-local memory of the admitted policy.
    cap = GovernanceStore(engine, cap.cas, "TEST", {METHOD: evaluate_scope}, cap.redactor)
    store = PostgresRuntime(
        engine,
        "TEST",
        definitions=frozenset({DEFINITION}),
        capabilities={OPERATION: cap},
        fixed_test_time=True,
    )
    assert admit(cap, store, key=key) == run
    assert frozen(engine, run) == original
    result, outcome = finish(cap, store, run)
    assert outcome == "PASS"
    new = admit(cap, store)
    assert frozen(engine, new)["policy_snapshot_ref"] != original["policy_snapshot_ref"]
    assert finish(cap, store, new)[1] == "FAIL"
    assert cap.reevaluate(result).outcome == "PASS"
    published = cap.result(result)
    assert published is not None and published.policy_version_ref.version == old
    assert published.policy_snapshot_ref.object_id == original["policy_snapshot_ref"]["object_id"]
    assert len(published.input_hash) == 64 and len(published.parameter_hash) == 64
    assert cap.result(str(uuid4())) is None
    # Restore is an explicit new head generation, never an overwrite of old snapshots.
    cap.activate_test(old, expected_generation=generation(engine), **ACTOR)
    restored_head = cap.head()
    assert restored_head is not None and restored_head.event_id is not None
    assert restored_head.policy_snapshot_ref is not None
    assert (
        restored_head.policy_snapshot_ref.object_id != original["policy_snapshot_ref"]["object_id"]
    )
    assert finish(cap, store, admit(cap, store))[1] == "PASS"
    assert cap.reevaluate(result).outcome == "PASS"


@pytest.mark.parametrize(
    ("subject", "expected"), [(None, "INDETERMINATE"), ("SYNTHETIC_TEST_UNKNOWN", "INDETERMINATE")]
)
def test_missing_and_unknown_are_not_allowed(
    setup: tuple[Engine, GovernanceStore, PostgresRuntime], subject: str | None, expected: str
) -> None:
    engine, cap, store = setup
    install(engine, cap)
    assert finish(cap, store, admit(cap, store, inputs(subject)))[1] == expected


def test_registration_lifecycle_conflicts_and_append_only(
    setup: tuple[Engine, GovernanceStore, PostgresRuntime],
) -> None:
    engine, cap, _ = setup
    version = str(uuid4())
    cap.register(version, parameters(), method=METHOD, **ACTOR)
    cap.register(version, parameters(), method=METHOD, **ACTOR)
    with pytest.raises(WorkflowConflict):
        cap.register(version, parameters(allow=False), method=METHOD, **ACTOR)
    with pytest.raises(ValueError):
        cap.activate_test(version, expected_generation=generation(engine), **ACTOR)
    cap.approve_test(version, **ACTOR)
    cap.activate_test(version, expected_generation=generation(engine), **ACTOR)
    for table in ("versions", "events", "snapshots", "contexts", "evaluations", "publications"):
        with pytest.raises(DBAPIError), engine.begin() as c:
            c.execute(text(f"DELETE FROM governance.{table}"))


def test_cas_concurrent_activation_has_one_winner(
    setup: tuple[Engine, GovernanceStore, PostgresRuntime],
) -> None:
    engine, cap, _ = setup
    install(engine, cap)
    versions = [str(uuid4()), str(uuid4())]
    for version in versions:
        cap.register(version, parameters(), method=METHOD, **ACTOR)
        cap.approve_test(version, **ACTOR)
    base = generation(engine)

    def activate(version: str) -> str:
        try:
            cap.activate_test(version, expected_generation=base, **ACTOR)
            return "WIN"
        except WorkflowConflict:
            return "CONFLICT"

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(activate, versions)) == ["CONFLICT", "WIN"]
    assert generation(engine) == base + 1


def test_admission_races_activation_without_mixed_world(
    setup: tuple[Engine, GovernanceStore, PostgresRuntime],
) -> None:
    engine, cap, store = setup
    install(engine, cap)
    version = str(uuid4())
    cap.register(version, parameters(allow=False), method=METHOD, **ACTOR)
    cap.approve_test(version, **ACTOR)
    base = generation(engine)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(admit, cap, store)
        switch = pool.submit(cap.activate_test, version, expected_generation=base, **ACTOR)
        run, new_ref = first.result(), switch.result()
    world = frozen(engine, run)
    expected = "FAIL" if world["policy_snapshot_ref"] == new_ref else "PASS"
    assert world["head_generation"] == base + (expected == "FAIL")
    assert finish(cap, store, run)[1] == expected


def test_missing_handler_corrupt_hash_and_revocation_block(
    setup: tuple[Engine, GovernanceStore, PostgresRuntime],
) -> None:
    engine, cap, store = setup
    version = install(engine, cap)
    run = admit(cap, store)
    cap.evaluators.clear()
    assert run in store.recover(NOW)
    assert store.claim(run, NOW) is None
    cap.evaluators[METHOD] = evaluate_scope
    assert run not in store.recover(NOW)
    result, _ = finish(cap, store, run)
    cap.evaluators.clear()
    with pytest.raises(ValueError, match="evaluator"):
        cap.reevaluate(result)
    cap.evaluators[METHOD] = evaluate_scope
    pending = admit(cap, store)
    cap.revoke_test(version, expected_generation=generation(engine), **ACTOR)
    assert pending in store.recover(NOW)
    with pytest.raises(ValueError, match="active"):
        admit(cap, store)
    # Historical calculation remains historical, even if execution is now revoked.
    assert cap.reevaluate(result).outcome == "PASS"
    install(engine, cap)
    pending = admit(cap, store)
    key = frozen(engine, pending)["evaluation_context_ref"]["object_id"]
    with engine.connect() as c:
        storage_key = c.scalar(
            text("SELECT content_key FROM governance.contexts WHERE id=:id"), {"id": key}
        )
    path = cap.cas.root / str(storage_key)
    original = path.read_bytes()
    try:
        path.write_bytes(b"corrupt")
        assert pending in store.recover(NOW)
        assert store.claim(pending, NOW) is None
    finally:
        path.write_bytes(original)


def test_atomic_publication_lost_response_and_lease_fence(
    setup: tuple[Engine, GovernanceStore, PostgresRuntime],
) -> None:
    engine, cap, store = setup
    install(engine, cap)
    run = admit(cap, store)
    claim = store.claim(run, NOW)
    assert claim is not None

    def reject_outbox(
        conn: Any, cursor: Any, statement: str, params: Any, context: Any, many: bool
    ) -> None:
        if "INSERT INTO governance.outbox" in statement:
            raise ValueError("synthetic outbox failure")

    event.listen(engine, "before_cursor_execute", reject_outbox)
    try:
        with pytest.raises(ValueError, match="outbox"):
            store.publish(claim, NOW)
    finally:
        event.remove(engine, "before_cursor_execute", reject_outbox)
    with engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT count(*) FROM governance.evaluations WHERE request_id=:id"),
                {"id": claim.request_id},
            )
            == 0
        )
    result = store.publish(claim, NOW)
    assert store.publish(claim, NOW) == result
    # Response/complete lost: recovery reconciles canonical publication without re-evaluation.
    store.recover(NOW + timedelta(seconds=31))
    assert store.status(run)["state"] == "SUCCEEDED"
    assert cap.reevaluate(result).outcome == "PASS"
    with pytest.raises(LeaseLost):
        store.publish(claim, NOW + timedelta(seconds=31))


def test_admission_rollback_and_identity_conflict(
    setup: tuple[Engine, GovernanceStore, PostgresRuntime],
) -> None:
    engine, cap, store = setup
    install(engine, cap)
    key = str(uuid4())
    run = admit(cap, store, key=key)
    with pytest.raises(WorkflowConflict):
        admit(cap, store, inputs(None), key=key)
    assert frozen(engine, run)
    with engine.connect() as c:
        before = c.scalar(text("SELECT count(*) FROM governance.contexts"))

    def reject_run(
        conn: Any, cursor: Any, statement: str, params: Any, context: Any, many: bool
    ) -> None:
        if "INSERT INTO workflow.runs" in statement:
            raise ValueError("synthetic admission failure")

    event.listen(engine, "before_cursor_execute", reject_run)
    try:
        with pytest.raises(ValueError, match="admission"):
            admit(cap, store)
    finally:
        event.remove(engine, "before_cursor_execute", reject_run)
    with engine.connect() as c:
        assert c.scalar(text("SELECT count(*) FROM governance.contexts")) == before


def test_environment_refuses_real_policy(
    setup: tuple[Engine, GovernanceStore, PostgresRuntime],
) -> None:
    engine, cap, _ = setup
    with pytest.raises(ValueError, match="TEST"):
        GovernanceStore(engine, cap.cas, "PROD", {METHOD: evaluate_scope}, SecretRedactor())
    with pytest.raises(ValueError):
        ScopeParameters.model_validate(
            {
                "provenance": "REAL",
                "allowed": [],
                "denied": [],
                "unlisted_behavior": "INDETERMINATE",
            }
        )


def test_owner_admission_is_mandatory_and_secrets_are_rejected(
    setup: tuple[Engine, GovernanceStore, PostgresRuntime],
) -> None:
    engine, cap, store = setup
    install(engine, cap)
    # Omitting the optional argument still invokes the registered Owner freeze.
    run = store.admit_operation(str(uuid4()), DEFINITION, OPERATION, inputs(), BUDGET, NOW)
    assert "policy_snapshot_ref" in frozen(engine, run)
    # Caller cannot feed a cached, already frozen world as a fresh business input.
    with pytest.raises(ValueError):
        store.admit_operation(str(uuid4()), DEFINITION, OPERATION, frozen(engine, run), BUDGET, NOW)
    secret = EnvironmentSecrets().get("TS_DB_PASSWORD").get_secret_value()
    with engine.connect() as c:
        before = c.scalar(text("SELECT count(*) FROM governance.contexts"))
    with pytest.raises(ValueError) as failure:
        admit(cap, store, inputs(secret))
    assert secret not in str(failure.value)
    with engine.connect() as c:
        assert c.scalar(text("SELECT count(*) FROM governance.contexts")) == before


def test_real_server_clock_post_publication_fence_rolls_back(
    setup: tuple[Engine, GovernanceStore, PostgresRuntime],
) -> None:
    engine, cap, _ = setup
    install(engine, cap)
    store = PostgresRuntime(
        engine, "TEST", definitions=frozenset({DEFINITION}), capabilities={OPERATION: cap}
    )
    now = datetime.now(UTC)
    run = store.admit_operation(
        str(uuid4()), DEFINITION, OPERATION, inputs(), ExecutionPolicy(3, 60, 0.15, 0), now
    )
    claim = store.claim(run, now)
    assert claim is not None

    def consume_lease(
        conn: Any, cursor: Any, statement: str, params: Any, context: Any, many: bool
    ) -> None:
        if "INSERT INTO governance.outbox" in statement:
            conn.exec_driver_sql("SELECT pg_sleep(0.2)")

    event.listen(engine, "before_cursor_execute", consume_lease)
    try:
        with pytest.raises(LeaseLost):
            store.publish(claim, now)
    finally:
        event.remove(engine, "before_cursor_execute", consume_lease)
    with engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT count(*) FROM governance.evaluations WHERE request_id=:id"),
                {"id": claim.request_id},
            )
            == 0
        )


@pytest.mark.parametrize("field", ["parameter_key", "content_key"])
def test_corrupt_policy_and_snapshot_bytes_block(
    setup: tuple[Engine, GovernanceStore, PostgresRuntime],
    field: str,
) -> None:
    engine, cap, store = setup
    version = install(engine, cap)
    run = admit(cap, store)
    with engine.connect() as c:
        if field == "parameter_key":
            key = c.scalar(
                text("SELECT parameter_key FROM governance.versions WHERE version=:v"),
                {"v": version},
            )
        else:
            key = c.scalar(
                text("SELECT content_key FROM governance.snapshots WHERE id=:id"),
                {"id": frozen(engine, run)["policy_snapshot_ref"]["object_id"]},
            )
    path = cap.cas.root / str(key)
    original = path.read_bytes()
    try:
        path.write_bytes(b"corrupt")
        assert run in store.recover(NOW)
        assert store.claim(run, NOW) is None
    finally:
        path.write_bytes(original)


@pytest.mark.parametrize("first", ["ADMISSION", "ACTIVATION"])
def test_head_lock_serializes_both_admission_orders(
    setup: tuple[Engine, GovernanceStore, PostgresRuntime],
    first: str,
) -> None:
    engine, cap, store = setup
    install(engine, cap)
    version = str(uuid4())
    cap.register(version, parameters(allow=False), method=METHOD, **ACTOR)
    cap.approve_test(version, **ACTOR)
    base = generation(engine)
    held, release, contender = Event(), Event(), Event()

    def pause_after_lock(
        conn: Any, cursor: Any, statement: str, params: Any, context: Any, many: bool
    ) -> None:
        if "SELECT * FROM governance.heads" in statement and not held.is_set():
            held.set()
            assert release.wait(10), "TEST lock release timed out"

    def waiting(
        conn: Any, cursor: Any, statement: str, params: Any, context: Any, many: bool
    ) -> None:
        if "SELECT * FROM governance.heads" in statement and held.is_set():
            contender.set()

    event.listen(engine, "after_cursor_execute", pause_after_lock)
    event.listen(engine, "before_cursor_execute", waiting)
    try:
        with ThreadPoolExecutor(2) as pool:
            if first == "ADMISSION":
                admission = pool.submit(admit, cap, store)
                assert held.wait(10)
                activation = pool.submit(
                    cap.activate_test, version, expected_generation=base, **ACTOR
                )
            else:
                activation = pool.submit(
                    cap.activate_test, version, expected_generation=base, **ACTOR
                )
                assert held.wait(10)
                admission = pool.submit(admit, cap, store)
            try:
                assert contender.wait(10), "TEST contender did not reach the head lock"
            finally:
                release.set()
            run, new_ref = admission.result(), activation.result()
    finally:
        release.set()
        event.remove(engine, "after_cursor_execute", pause_after_lock)
        event.remove(engine, "before_cursor_execute", waiting)
    world = frozen(engine, run)
    assert (world["policy_snapshot_ref"] == new_ref) == (first == "ACTIVATION")
    assert finish(cap, store, run)[1] == ("FAIL" if first == "ACTIVATION" else "PASS")


def test_activation_audit_and_head_are_atomic(
    setup: tuple[Engine, GovernanceStore, PostgresRuntime],
) -> None:
    engine, cap, store = setup
    install(engine, cap)
    version = str(uuid4())
    cap.register(version, parameters(allow=False), method=METHOD, **ACTOR)
    cap.approve_test(version, **ACTOR)
    base = generation(engine)
    with engine.connect() as c:
        before = c.scalar(text("SELECT count(*) FROM governance.events"))

    def reject_snapshot(
        conn: Any, cursor: Any, statement: str, params: Any, context: Any, many: bool
    ) -> None:
        if "INSERT INTO governance.snapshots" in statement:
            raise ValueError("synthetic activation failure")

    event.listen(engine, "before_cursor_execute", reject_snapshot)
    try:
        with pytest.raises(ValueError, match="activation"):
            cap.activate_test(version, expected_generation=base, **ACTOR)
    finally:
        event.remove(engine, "before_cursor_execute", reject_snapshot)
    assert generation(engine) == base
    with engine.connect() as c:
        assert c.scalar(text("SELECT count(*) FROM governance.events")) == before
    assert finish(cap, store, admit(cap, store))[1] == "PASS"


def test_t02_admission_and_recovery_regression(governance_env: dict[str, str]) -> None:
    # This ticket changes Main admission locking; verify the existing public
    # runtime behaviors in the same private, migrated TEST database.
    output = private(
        [sys.executable, "-m", "pytest", "tests/test_workflow.py", "-q"], governance_env
    )
    assert "21 passed" in output
