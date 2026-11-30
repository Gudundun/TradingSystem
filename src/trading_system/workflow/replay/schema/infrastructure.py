"""Replay database schema for an authorized TEST bootstrap or future migration.

The caller provisions a fresh ts_test_replay login without memberships, schema
creation or RLS bypass. Installation is explicit and has no runtime side effects.
"""

from sqlalchemy import Connection, text

_TABLES = {
    "runs": """definition = 'replay.monitoring@1'
        AND intake_key ~ '^replay:[0-9a-f]{64}$'""",
    "requests": """operation = 'replay.monitoring-calculate@1'
        AND EXISTS (SELECT 1 FROM workflow.runs r WHERE r.id=run_id
            AND r.definition='replay.monitoring@1')""",
    "attempts": """EXISTS (SELECT 1 FROM workflow.requests q WHERE q.id=request_id
        AND q.operation='replay.monitoring-calculate@1')""",
    "dependencies": """EXISTS (SELECT 1 FROM workflow.requests q WHERE q.id=request_id
        AND q.operation='replay.monitoring-calculate@1')
        AND EXISTS (SELECT 1 FROM workflow.requests q WHERE q.id=producer_id
        AND q.operation='replay.monitoring-calculate@1')""",
    "transitions": """EXISTS (SELECT 1 FROM workflow.runs r WHERE r.id=entity_id
        AND r.definition='replay.monitoring@1')
        OR EXISTS (SELECT 1 FROM workflow.requests q WHERE q.id=entity_id
        AND q.operation='replay.monitoring-calculate@1')
        OR EXISTS (SELECT 1 FROM workflow.attempts a JOIN workflow.requests q
        ON q.id=a.request_id WHERE a.id=entity_id
        AND q.operation='replay.monitoring-calculate@1')""",
}

REPLAY_SCHEMA = (
    "CREATE SCHEMA replay",
    "REVOKE ALL ON SCHEMA replay FROM PUBLIC",
    """CREATE TABLE replay.publications (
        completion_id text PRIMARY KEY REFERENCES workflow.requests(completion_id),
        run_id text NOT NULL UNIQUE REFERENCES workflow.runs(id),
        request_id text NOT NULL UNIQUE REFERENCES workflow.requests(id),
        attempt_id text NOT NULL UNIQUE REFERENCES workflow.attempts(id),
        content jsonb NOT NULL,
        content_hash text NOT NULL CHECK (content_hash ~ '^[0-9a-f]{64}$'),
        published_at timestamptz NOT NULL
    )""",
    "GRANT USAGE ON SCHEMA workflow,replay TO ts_test_replay",
    """GRANT SELECT,INSERT,UPDATE ON workflow.runs,workflow.requests,workflow.attempts
        TO ts_test_replay""",
    "GRANT SELECT,UPDATE ON workflow.dependencies TO ts_test_replay",
    "GRANT INSERT ON workflow.transitions TO ts_test_replay",
    "GRANT USAGE ON SEQUENCE workflow.transitions_sequence_seq TO ts_test_replay",
    "GRANT SELECT,INSERT ON replay.publications TO ts_test_replay",
    """ALTER TABLE workflow.runs ADD CONSTRAINT replay_intake_namespace CHECK (
        CASE WHEN definition = 'replay.monitoring@1'
            THEN intake_key ~ '^replay:[0-9a-f]{64}$'
            ELSE intake_key NOT LIKE 'replay:%'
        END
    )""",
    *(
        statement
        for table, predicate in _TABLES.items()
        for statement in (
            f"ALTER TABLE workflow.{table} ENABLE ROW LEVEL SECURITY",
            f"CREATE POLICY replay_non_writer_existing ON workflow.{table} TO PUBLIC "
            "USING (current_user <> 'ts_test_replay')",
            f"CREATE POLICY replay_writer_scope ON workflow.{table} TO ts_test_replay "
            f"USING ({predicate}) WITH CHECK ({predicate})",
        )
    ),
    "ALTER TABLE replay.publications ENABLE ROW LEVEL SECURITY",
    """CREATE POLICY replay_exact_publication ON replay.publications TO ts_test_replay
        USING (EXISTS (SELECT 1 FROM workflow.requests q JOIN workflow.attempts a
            ON a.request_id=q.id WHERE q.id=publications.request_id AND a.id=publications.attempt_id
            AND q.run_id=publications.run_id AND q.completion_id=publications.completion_id
            AND q.operation='replay.monitoring-calculate@1'))""",
)


def verify_replay_writer(c: Connection) -> None:
    driver = c.connection.driver_connection
    if driver is None or driver.autocommit is not False:
        raise ValueError("Replay writer requires a real transaction")
    # Reject mutable Authority grants before admitting any Replay work.
    if not c.scalar(
        text("""SELECT NOT (rolsuper OR rolcreaterole OR rolcreatedb
                                OR rolreplication OR rolbypassrls)
        AND NOT EXISTS (SELECT 1 FROM pg_auth_members m WHERE m.member=r.oid)
        AND NOT has_database_privilege(current_database(), 'CREATE')
        FROM pg_roles r WHERE r.rolname=current_user""")
    ):
        raise ValueError("Replay writer has an elevated database role")
    if not all(
        c.scalar(text("SELECT row_security_active(CAST(:table AS regclass))"), {"table": name})
        for name in [*(f"workflow.{name}" for name in _TABLES), "replay.publications"]
    ):
        raise ValueError("Replay writer requires effective row scopes")
    if c.scalar(
        text("""SELECT EXISTS (
        SELECT 1 FROM pg_class t JOIN pg_namespace n ON n.oid=t.relnamespace
        WHERE n.nspname NOT LIKE 'pg_%' AND n.nspname<>'information_schema'
        AND t.relkind IN ('r','p','v','f') AND (
            has_table_privilege(t.oid,'DELETE,TRUNCATE,TRIGGER')
            OR ((n.nspname,t.relname) IN (('workflow','transitions'),('replay','publications'))
                AND has_any_column_privilege(t.oid,'UPDATE'))
            OR ((n.nspname,t.relname) = ('workflow','dependencies')
                AND has_any_column_privilege(t.oid,'INSERT'))
            OR ((n.nspname,t.relname) NOT IN (
                ('workflow','runs'),('workflow','requests'),('workflow','attempts'),
                ('workflow','dependencies'),('workflow','transitions'),('replay','publications')
            ) AND has_any_column_privilege(t.oid,'INSERT,UPDATE'))
        )
    ) OR EXISTS (
        SELECT 1 FROM pg_namespace n
        WHERE n.nspname NOT LIKE 'pg_%' AND n.nspname<>'information_schema'
        AND has_schema_privilege(n.oid,'CREATE')
    ) OR EXISTS (
        SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE p.prosecdef AND n.nspname NOT LIKE 'pg_%'
        AND n.nspname<>'information_schema' AND has_function_privilege(p.oid,'EXECUTE')
    )""")
    ):
        raise ValueError("Replay writer must lack Authority write permissions")
