"""PostgreSQL 18 append-only T23 schema provisioning and application storage."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from types import TracebackType
from typing import Any, cast

import psycopg
from psycopg import sql
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import URL

from trading_system.model.openai_adapter import LOOPBACK_HOSTS
from trading_system.platform.config import Settings
from trading_system.platform.database import verify_database_identity
from trading_system.t19_shadow.pg_store import (
    _read_cluster_meta,
    _read_secret_file,
    _validate_cluster_root,
    open_pg_store_from_cluster,
)
from trading_system.t23_shadow_scheduler.contracts import (
    T19PrerequisiteProof,
    T23ScheduleSpec,
    T23ShadowRunRecord,
    T23StateEvent,
)
from trading_system.t23_shadow_scheduler.store import (
    _latest_schedules,
    _T19PrerequisiteSource,
    canonical_json,
    find_prerequisite_in_t19_source,
)

T23_TABLES = ("t23_schedules", "t23_schedule_state_events", "t23_shadow_runs")
_EXPECTED_TRIGGERS: set[tuple[str, str, int]] = {
    ("t23_schedules", "trg_t23_schedules_no_mutation", 27),
    ("t23_schedules", "trg_t23_schedules_no_truncate", 34),
    (
        "t23_schedule_state_events",
        "trg_t23_schedule_state_events_no_mutation",
        27,
    ),
    (
        "t23_schedule_state_events",
        "trg_t23_schedule_state_events_no_truncate",
        34,
    ),
    ("t23_shadow_runs", "trg_t23_shadow_runs_no_mutation", 27),
    ("t23_shadow_runs", "trg_t23_shadow_runs_no_truncate", 34),
}

POSTGRES_T23_SCHEMA_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS public.t23_schedules (
        schedule_id TEXT NOT NULL,
        version INTEGER NOT NULL CHECK (version > 0),
        created_at TIMESTAMPTZ NOT NULL,
        environment TEXT NOT NULL CHECK (environment IN ('PROD', 'TEST')),
        portfolio_mode TEXT NOT NULL,
        execution_mode TEXT NOT NULL,
        broker_connected BOOLEAN NOT NULL,
        auto_order_execution BOOLEAN NOT NULL,
        human_approval_required_for_action BOOLEAN NOT NULL,
        payload_json TEXT NOT NULL,
        PRIMARY KEY (schedule_id, version),
        CONSTRAINT t23_schedules_shadow_only CHECK (
            portfolio_mode = 'SHADOW' AND execution_mode = 'SHADOW'
        ),
        CONSTRAINT t23_schedules_no_broker CHECK (
            broker_connected = FALSE
            AND auto_order_execution = FALSE
            AND human_approval_required_for_action = TRUE
        )
    )
    """.strip(),
    """
    CREATE TABLE IF NOT EXISTS public.t23_schedule_state_events (
        event_id TEXT PRIMARY KEY,
        event_seq BIGINT GENERATED ALWAYS AS IDENTITY NOT NULL,
        schedule_id TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('ACTIVE', 'PAUSED')),
        operator TEXT NOT NULL,
        reason TEXT NOT NULL,
        recorded_at TIMESTAMPTZ NOT NULL,
        payload_json TEXT NOT NULL
    )
    """.strip(),
    """
    CREATE TABLE IF NOT EXISTS public.t23_shadow_runs (
        run_id TEXT PRIMARY KEY,
        run_seq BIGINT GENERATED ALWAYS AS IDENTITY NOT NULL,
        schedule_id TEXT NOT NULL,
        logical_date DATE NOT NULL,
        timing TEXT NOT NULL,
        trigger_source TEXT NOT NULL,
        started_at TIMESTAMPTZ NOT NULL,
        finished_at TIMESTAMPTZ NOT NULL,
        environment TEXT NOT NULL CHECK (environment IN ('PROD', 'TEST')),
        portfolio_mode TEXT NOT NULL,
        execution_mode TEXT NOT NULL,
        broker_connected BOOLEAN NOT NULL,
        auto_order_execution BOOLEAN NOT NULL,
        human_approval_required_for_action BOOLEAN NOT NULL,
        calendar_status TEXT NOT NULL CHECK (
            calendar_status IN ('OPEN', 'CLOSED', 'UNKNOWN')
        ),
        outcome TEXT NOT NULL CHECK (
            outcome IN ('SUCCEEDED', 'SKIPPED', 'DEGRADED', 'FAILED')
        ),
        dry_run BOOLEAN NOT NULL CHECK (dry_run = FALSE),
        receipt_sha256 TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        CONSTRAINT t23_shadow_runs_shadow_only CHECK (
            portfolio_mode = 'SHADOW' AND execution_mode = 'SHADOW'
        ),
        CONSTRAINT t23_shadow_runs_no_broker CHECK (
            broker_connected = FALSE
            AND auto_order_execution = FALSE
            AND human_approval_required_for_action = TRUE
        )
    )
    """.strip(),
    """
    CREATE OR REPLACE FUNCTION public.t23_reject_mutation()
    RETURNS trigger
    LANGUAGE plpgsql
    AS $t23$
    BEGIN
        RAISE EXCEPTION '% is append-only', TG_TABLE_NAME
            USING ERRCODE = '23514';
    END;
    $t23$
    """.strip(),
    """
    DROP TRIGGER IF EXISTS trg_t23_schedules_no_mutation ON public.t23_schedules;
    CREATE TRIGGER trg_t23_schedules_no_mutation
    BEFORE UPDATE OR DELETE ON public.t23_schedules
    FOR EACH ROW EXECUTE FUNCTION public.t23_reject_mutation();
    DROP TRIGGER IF EXISTS trg_t23_schedules_no_truncate ON public.t23_schedules;
    CREATE TRIGGER trg_t23_schedules_no_truncate
    BEFORE TRUNCATE ON public.t23_schedules
    FOR EACH STATEMENT EXECUTE FUNCTION public.t23_reject_mutation();
    """.strip(),
    """
    DROP TRIGGER IF EXISTS trg_t23_schedule_state_events_no_mutation
        ON public.t23_schedule_state_events;
    CREATE TRIGGER trg_t23_schedule_state_events_no_mutation
    BEFORE UPDATE OR DELETE ON public.t23_schedule_state_events
    FOR EACH ROW EXECUTE FUNCTION public.t23_reject_mutation();
    DROP TRIGGER IF EXISTS trg_t23_schedule_state_events_no_truncate
        ON public.t23_schedule_state_events;
    CREATE TRIGGER trg_t23_schedule_state_events_no_truncate
    BEFORE TRUNCATE ON public.t23_schedule_state_events
    FOR EACH STATEMENT EXECUTE FUNCTION public.t23_reject_mutation();
    """.strip(),
    """
    DROP TRIGGER IF EXISTS trg_t23_shadow_runs_no_mutation ON public.t23_shadow_runs;
    CREATE TRIGGER trg_t23_shadow_runs_no_mutation
    BEFORE UPDATE OR DELETE ON public.t23_shadow_runs
    FOR EACH ROW EXECUTE FUNCTION public.t23_reject_mutation();
    DROP TRIGGER IF EXISTS trg_t23_shadow_runs_no_truncate ON public.t23_shadow_runs;
    CREATE TRIGGER trg_t23_shadow_runs_no_truncate
    BEFORE TRUNCATE ON public.t23_shadow_runs
    FOR EACH STATEMENT EXECUTE FUNCTION public.t23_reject_mutation();
    """.strip(),
)


def provision_t23_tables(cluster_root: Path) -> dict[str, Any]:
    """Idempotently install T23 tables without changing T19 tables or Alembic."""

    root = _validate_cluster_root(cluster_root)
    meta = _read_cluster_meta(root)
    admin_password = _read_secret_file(root / ".admin-password")
    app_user = str(meta["app_user"])
    try:
        with psycopg.connect(
            host=str(meta["host"]),
            port=int(meta["port"]),
            user="postgres",
            password=admin_password,
            dbname=str(meta["database"]),
            connect_timeout=10,
            options="-c timezone=UTC -c search_path=public",
        ) as connection:
            for statement in POSTGRES_T23_SCHEMA_DDL:
                connection.execute(statement)
            for table in T23_TABLES:
                connection.execute(
                    sql.SQL("ALTER TABLE public.{} OWNER TO postgres").format(sql.Identifier(table))
                )
                connection.execute(
                    sql.SQL("REVOKE ALL ON TABLE public.{} FROM PUBLIC, {}").format(
                        sql.Identifier(table),
                        sql.Identifier(app_user),
                    )
                )
                connection.execute(
                    sql.SQL("GRANT SELECT, INSERT ON TABLE public.{} TO {}").format(
                        sql.Identifier(table),
                        sql.Identifier(app_user),
                    )
                )
                connection.execute(
                    sql.SQL(
                        "REVOKE UPDATE, DELETE, TRUNCATE ON TABLE public.{} FROM PUBLIC, {}"
                    ).format(
                        sql.Identifier(table),
                        sql.Identifier(app_user),
                    )
                )
            connection.execute("ALTER FUNCTION public.t23_reject_mutation() OWNER TO postgres")
            connection.execute(
                sql.SQL("REVOKE CREATE ON SCHEMA public FROM {}").format(sql.Identifier(app_user))
            )
            connection.execute(
                sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(app_user))
            )
    except Exception as exc:
        raise RuntimeError(
            f"PostgreSQL T23 schema provisioning failed: {type(exc).__name__}"
        ) from None
    return {
        "ok": True,
        "cluster_root": str(root),
        "database": str(meta["database"]),
        "app_user": app_user,
        "t23_tables": list(T23_TABLES),
        "alembic_modified": False,
        "provisioned_at": datetime.now(UTC).isoformat(),
    }


def t23_cluster_schema_ready(cluster_root: Path) -> dict[str, Any]:
    """Read-only catalog check for T23 tables, triggers, and app-role privileges."""

    root = _validate_cluster_root(cluster_root)
    meta = _read_cluster_meta(root)
    result: dict[str, Any] = {
        "ready": False,
        "cluster_root": str(root),
        "database": str(meta["database"]),
        "app_user": str(meta["app_user"]),
        "t23_tables": [],
        "missing_tables": list(T23_TABLES),
        "missing_triggers": [],
        "privilege_errors": [],
    }
    app_password = _read_secret_file(root / ".app-password")
    try:
        with psycopg.connect(
            host=str(meta["host"]),
            port=int(meta["port"]),
            user=str(meta["app_user"]),
            password=app_password,
            dbname=str(meta["database"]),
            connect_timeout=10,
            options="-c default_transaction_read_only=on -c timezone=UTC",
        ) as connection:
            table_rows = connection.execute(
                """
                SELECT c.relname
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relname = ANY(%s)
                  AND c.relkind IN ('r', 'p')
                ORDER BY c.relname
                """,
                (list(T23_TABLES),),
            ).fetchall()
            actual_tables = [str(row[0]) for row in table_rows]
            missing_tables = sorted(set(T23_TABLES) - set(actual_tables))

            trigger_rows = connection.execute(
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
                """,
                (list(T23_TABLES),),
            ).fetchall()
            actual_triggers = {
                (str(row[0]), str(row[1])): (
                    int(row[2]),
                    str(row[3]),
                    str(row[4]),
                    str(row[5]),
                )
                for row in trigger_rows
            }
            missing_triggers: list[str] = []
            expected_names: set[str] = set()
            for table, name, trigger_type in sorted(_EXPECTED_TRIGGERS):
                expected_names.add(name)
                actual = actual_triggers.get((table, name))
                if (
                    actual is None
                    or actual[0] != trigger_type
                    or actual[1] != "O"
                    or actual[2:] != ("public", "t23_reject_mutation")
                ):
                    missing_triggers.append(name)

            privilege_errors: list[str] = []
            for table in T23_TABLES:
                row = connection.execute(
                    """
                    SELECT
                        has_table_privilege(current_user, c.oid, 'SELECT'),
                        has_table_privilege(current_user, c.oid, 'INSERT'),
                        has_table_privilege(current_user, c.oid, 'UPDATE'),
                        has_table_privilege(current_user, c.oid, 'DELETE'),
                        has_table_privilege(current_user, c.oid, 'TRUNCATE')
                    FROM pg_class c
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'public' AND c.relname = %s
                    """,
                    (table,),
                ).fetchone()
                if row is None:
                    continue
                select_ok, insert_ok, update_ok, delete_ok, truncate_ok = (
                    bool(value) for value in row
                )
                if not select_ok or not insert_ok or update_ok or delete_ok or truncate_ok:
                    privilege_errors.append(table)
    except Exception as exc:
        result["error"] = type(exc).__name__
        return result

    ready = (
        not missing_tables
        and not missing_triggers
        and not privilege_errors
        and not set(actual_triggers) - {(table, name) for table, name, _kind in _EXPECTED_TRIGGERS}
    )
    result.update(
        {
            "ready": ready,
            "t23_tables": actual_tables,
            "missing_tables": missing_tables,
            "missing_triggers": missing_triggers,
            "privilege_errors": privilege_errors,
            "expected_triggers": [
                {"table": table, "name": name, "type": kind}
                for table, name, kind in sorted(_EXPECTED_TRIGGERS)
            ],
        }
    )
    return result


def _verify_t23_catalog(connection: Any) -> None:
    for table in T23_TABLES:
        row = connection.execute(
            text(
                """
                SELECT c.relname
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relname = :table
                  AND c.relkind IN ('r', 'p')
                """
            ),
            {"table": table},
        ).first()
        if row is None:
            raise RuntimeError(f"T23 table is not provisioned: {table}")
        privilege = connection.execute(
            text(
                """
                SELECT
                    has_table_privilege(current_user, c.oid, 'SELECT'),
                    has_table_privilege(current_user, c.oid, 'INSERT'),
                    has_table_privilege(current_user, c.oid, 'UPDATE'),
                    has_table_privilege(current_user, c.oid, 'DELETE'),
                    has_table_privilege(current_user, c.oid, 'TRUNCATE')
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relname = :table
                """
            ),
            {"table": table},
        ).first()
        if privilege is None:
            raise RuntimeError("T23 table privilege verification failed")
        select_ok, insert_ok, update_ok, delete_ok, truncate_ok = (
            bool(value) for value in privilege
        )
        if not select_ok or not insert_ok or update_ok or delete_ok or truncate_ok:
            raise RuntimeError("T23 table privilege verification failed")

    for table, name, trigger_type in sorted(_EXPECTED_TRIGGERS):
        row = connection.execute(
            text(
                """
                SELECT t.tgtype, t.tgenabled, fn.nspname, p.proname
                FROM pg_trigger t
                JOIN pg_class c ON c.oid = t.tgrelid
                JOIN pg_namespace cn ON cn.oid = c.relnamespace
                JOIN pg_proc p ON p.oid = t.tgfoid
                JOIN pg_namespace fn ON fn.oid = p.pronamespace
                WHERE NOT t.tgisinternal
                  AND cn.nspname = 'public'
                  AND c.relname = :table
                  AND t.tgname = :trigger
                """
            ),
            {"table": table, "trigger": name},
        ).first()
        if (
            row is None
            or int(row[0]) != trigger_type
            or str(row[1]) != "O"
            or str(row[2]) != "public"
            or str(row[3]) != "t23_reject_mutation"
        ):
            raise RuntimeError("T23 append-only trigger verification failed")


class PostgresT23ScheduleStore:
    """Append-only PostgreSQL 18 persistence for T23 schedules and shadow runs."""

    def __init__(
        self,
        settings: Settings,
        t19_store: _T19PrerequisiteSource,
        *,
        password: SecretStr | None = None,
        password_file: Path | None = None,
        owns_t19_store: bool = False,
    ) -> None:
        if settings.db_host not in LOOPBACK_HOSTS:
            raise ValueError("PostgreSQL T23 store requires a loopback host")
        if password is not None and not isinstance(password, SecretStr):
            raise TypeError("PostgreSQL T23 store password must be a SecretStr")
        if password is not None and password_file is not None:
            raise ValueError("Provide either password or password_file, not both")
        if password is None and password_file is None:
            raise ValueError("PostgreSQL T23 store requires password or password_file")
        secret_value = (
            _read_secret_file(password_file)
            if password_file is not None
            else cast(SecretStr, password).get_secret_value()
        )
        self.settings = settings
        self._t19_store = t19_store
        self._owns_t19_store = owns_t19_store
        url = URL.create(
            "postgresql+psycopg",
            username=settings.db_user,
            password=secret_value,
            host=settings.db_host,
            port=settings.db_port,
            database=settings.database,
        )
        del secret_value
        engine = create_engine(
            url,
            hide_parameters=True,
            connect_args={"connect_timeout": 5, "options": "-c timezone=UTC"},
        )
        try:
            with engine.connect() as connection:
                verify_database_identity(connection, settings)
                _verify_t23_catalog(connection)
        except Exception:
            engine.dispose()
            raise
        self._engine: Engine = engine

    def __repr__(self) -> str:
        return (
            "PostgresT23ScheduleStore("
            f"host={self.settings.db_host!r}, port={self.settings.db_port!r}, "
            f"database={self.settings.database!r}, user={self.settings.db_user!r}, "
            f"environment={self.settings.environment.value!r})"
        )

    def __enter__(self) -> PostgresT23ScheduleStore:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._engine.dispose()
        if self._owns_t19_store:
            close_t19 = getattr(self._t19_store, "close", None)
            if callable(close_t19):
                close_t19()

    def create_schedule(self, spec: T23ScheduleSpec) -> None:
        encoded = canonical_json(spec.model_dump(mode="json"))
        with self._engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO public.t23_schedules (
                        schedule_id, version, created_at, environment,
                        portfolio_mode, execution_mode, broker_connected,
                        auto_order_execution, human_approval_required_for_action,
                        payload_json
                    ) VALUES (
                        :schedule_id, :version, :created_at, :environment,
                        :portfolio_mode, :execution_mode, :broker_connected,
                        :auto_order_execution, :human_approval_required_for_action,
                        :payload_json
                    )
                    """
                ),
                {
                    "schedule_id": spec.schedule_id,
                    "version": spec.version,
                    "created_at": spec.created_at,
                    "environment": spec.mode.environment,
                    "portfolio_mode": spec.mode.portfolio_mode,
                    "execution_mode": spec.mode.execution_mode,
                    "broker_connected": spec.mode.broker_connected,
                    "auto_order_execution": spec.mode.auto_order_execution,
                    "human_approval_required_for_action": (
                        spec.mode.human_approval_required_for_action
                    ),
                    "payload_json": encoded,
                },
            )

    def get_schedule(self, schedule_id: str) -> T23ScheduleSpec | None:
        with self._engine.connect() as connection:
            row = connection.execute(
                text(
                    """
                    SELECT payload_json
                    FROM public.t23_schedules
                    WHERE schedule_id = :schedule_id
                    ORDER BY version DESC
                    LIMIT 1
                    """
                ),
                {"schedule_id": schedule_id},
            ).first()
        return T23ScheduleSpec.model_validate_json(str(row[0])) if row is not None else None

    def list_schedules(self) -> list[T23ScheduleSpec]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                text(
                    """
                    SELECT payload_json
                    FROM public.t23_schedules
                    ORDER BY schedule_id, version DESC
                    """
                )
            ).fetchall()
        return _latest_schedules([T23ScheduleSpec.model_validate_json(str(row[0])) for row in rows])

    def get_latest_schedule(self) -> T23ScheduleSpec | None:
        schedules = self.list_schedules()
        return schedules[0] if schedules else None

    def append_state_event(self, event: T23StateEvent) -> None:
        encoded = canonical_json(event.model_dump(mode="json"))
        with self._engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO public.t23_schedule_state_events (
                        event_id, schedule_id, state, operator, reason,
                        recorded_at, payload_json
                    ) VALUES (
                        :event_id, :schedule_id, :state, :operator, :reason,
                        :recorded_at, :payload_json
                    )
                    """
                ),
                {
                    "event_id": event.event_id,
                    "schedule_id": event.schedule_id,
                    "state": event.state,
                    "operator": event.operator,
                    "reason": event.reason,
                    "recorded_at": event.recorded_at,
                    "payload_json": encoded,
                },
            )

    def list_state_events(self, schedule_id: str) -> list[T23StateEvent]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                text(
                    """
                    SELECT payload_json
                    FROM public.t23_schedule_state_events
                    WHERE schedule_id = :schedule_id
                    ORDER BY recorded_at ASC, event_seq ASC
                    """
                ),
                {"schedule_id": schedule_id},
            ).fetchall()
        return [T23StateEvent.model_validate_json(str(row[0])) for row in rows]

    def append_run(self, record: T23ShadowRunRecord) -> None:
        if record.dry_run:
            raise ValueError("T23 dry-run records must never be persisted")
        encoded = canonical_json(record.model_dump(mode="json"))
        with self._engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO public.t23_shadow_runs (
                        run_id, schedule_id, logical_date, timing, trigger_source,
                        started_at, finished_at, environment, portfolio_mode,
                        execution_mode, broker_connected, auto_order_execution,
                        human_approval_required_for_action, calendar_status,
                        outcome, dry_run, receipt_sha256, payload_json
                    ) VALUES (
                        :run_id, :schedule_id, :logical_date, :timing, :trigger_source,
                        :started_at, :finished_at, :environment, :portfolio_mode,
                        :execution_mode, :broker_connected, :auto_order_execution,
                        :human_approval_required_for_action, :calendar_status,
                        :outcome, :dry_run, :receipt_sha256, :payload_json
                    )
                    """
                ),
                {
                    "run_id": record.run_id,
                    "schedule_id": record.schedule_id,
                    "logical_date": record.logical_date,
                    "timing": record.timing,
                    "trigger_source": record.trigger_source,
                    "started_at": record.started_at,
                    "finished_at": record.finished_at,
                    "environment": record.mode.environment,
                    "portfolio_mode": record.mode.portfolio_mode,
                    "execution_mode": record.mode.execution_mode,
                    "broker_connected": record.mode.broker_connected,
                    "auto_order_execution": record.mode.auto_order_execution,
                    "human_approval_required_for_action": (
                        record.mode.human_approval_required_for_action
                    ),
                    "calendar_status": record.calendar_status,
                    "outcome": record.outcome,
                    "dry_run": record.dry_run,
                    "receipt_sha256": record.receipt_sha256,
                    "payload_json": encoded,
                },
            )

    def list_runs(
        self,
        schedule_id: str | None = None,
        *,
        limit: int | None = None,
    ) -> list[T23ShadowRunRecord]:
        if limit is not None and limit < 0:
            raise ValueError("T23 run limit must be non-negative")
        filter_sql = "WHERE schedule_id = :schedule_id " if schedule_id is not None else ""
        limit_sql = "LIMIT :limit" if limit is not None else ""
        statement = text(
            "SELECT payload_json FROM public.t23_shadow_runs "
            + filter_sql
            + "ORDER BY started_at DESC, run_seq DESC "
            + limit_sql
        )
        params: dict[str, Any] = {}
        if schedule_id is not None:
            params["schedule_id"] = schedule_id
        if limit is not None:
            params["limit"] = limit
        with self._engine.connect() as connection:
            rows = connection.execute(statement, params).fetchall()
        return [T23ShadowRunRecord.model_validate_json(str(row[0])) for row in rows]

    def settled_dates(self, schedule_id: str) -> set[date]:
        return {
            record.logical_date
            for record in self.list_runs(schedule_id)
            if not record.dry_run and record.outcome in {"SUCCEEDED", "DEGRADED"}
        }

    def find_t19_prerequisite(
        self,
        *,
        run_id: str | None = None,
        receipt_sha256: str | None = None,
    ) -> T19PrerequisiteProof | None:
        return find_prerequisite_in_t19_source(
            self._t19_store,
            run_id=run_id,
            receipt_sha256=receipt_sha256,
        )


def open_t23_pg_store_from_cluster(
    cluster_root: Path,
    storage_root: Path,
) -> PostgresT23ScheduleStore:
    """Open an app-role T23 store only after PostgreSQL identity and schema verification."""

    root = _validate_cluster_root(cluster_root)
    t19_store = open_pg_store_from_cluster(root, storage_root)
    try:
        return PostgresT23ScheduleStore(
            t19_store.settings,
            t19_store,
            password_file=root / ".app-password",
            owns_t19_store=True,
        )
    except Exception:
        t19_store.close()
        raise
