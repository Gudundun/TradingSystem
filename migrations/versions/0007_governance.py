"""T07 append-only synthetic policy authority and explicit head projection."""

from alembic import op

revision = "0007_governance"
down_revision = "0006_model_gateway"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE governance.families (
        id text PRIMARY KEY CHECK(id='InvestmentScopePolicy'),
        provenance text NOT NULL CHECK(provenance='SYNTHETIC_TEST')
    );
    CREATE TABLE governance.versions (
        family text NOT NULL REFERENCES governance.families(id), version text NOT NULL,
        method text NOT NULL, parameter_key text NOT NULL, parameter_hash text NOT NULL,
        created_at timestamptz NOT NULL, PRIMARY KEY(family,version)
    );
    CREATE TABLE governance.events (
        sequence bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        id text NOT NULL UNIQUE, family text NOT NULL, version text NOT NULL,
        state text NOT NULL CHECK(state IN ('DRAFT','APPROVED','ACTIVE','SUPERSEDED','REVOKED')),
        action text NOT NULL, actor text NOT NULL, reason text NOT NULL,
        recorded_at timestamptz NOT NULL,
        FOREIGN KEY(family,version) REFERENCES governance.versions(family,version)
    );
    CREATE TABLE governance.snapshots (
        id text PRIMARY KEY, version text NOT NULL CHECK(version='1'),
        family text NOT NULL, policy_version text NOT NULL,
        content_key text NOT NULL, content_hash text NOT NULL,
        event_id text NOT NULL UNIQUE REFERENCES governance.events(id),
        FOREIGN KEY(family,policy_version) REFERENCES governance.versions(family,version)
    );
    CREATE TABLE governance.heads (
        family text PRIMARY KEY REFERENCES governance.families(id),
        generation bigint NOT NULL CHECK(generation>=0),
        snapshot_id text REFERENCES governance.snapshots(id),
        event_id text REFERENCES governance.events(id)
    );
    CREATE TABLE governance.contexts (
        id text PRIMARY KEY, version text NOT NULL CHECK(version='1'),
        content_key text NOT NULL, content_hash text NOT NULL,
        created_at timestamptz NOT NULL
    );
    CREATE TABLE governance.evaluations (
        id text PRIMARY KEY, completion_id text NOT NULL UNIQUE,
        snapshot_id text NOT NULL REFERENCES governance.snapshots(id),
        context_id text NOT NULL REFERENCES governance.contexts(id),
        method text NOT NULL, decision jsonb NOT NULL,
        request_id text NOT NULL UNIQUE REFERENCES workflow.requests(id),
        run_id text NOT NULL, attempt_id text NOT NULL REFERENCES workflow.attempts(id),
        evaluated_at timestamptz NOT NULL
    );
    CREATE TABLE governance.publications (
        id text PRIMARY KEY, completion_id text NOT NULL UNIQUE,
        evaluation_id text NOT NULL UNIQUE REFERENCES governance.evaluations(id),
        attempt_id text NOT NULL REFERENCES workflow.attempts(id),
        published_at timestamptz NOT NULL
    );
    CREATE TABLE governance.outbox (
        id text PRIMARY KEY REFERENCES governance.publications(id),
        evaluation_id text NOT NULL REFERENCES governance.evaluations(id)
    );
    CREATE FUNCTION governance.retain_t07_history() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN RAISE EXCEPTION 'T07 history is append only'; END; $$;
    """)
    for table in (
        "families",
        "versions",
        "events",
        "snapshots",
        "contexts",
        "evaluations",
        "publications",
        "outbox",
    ):
        op.execute(f"""CREATE TRIGGER retain_history BEFORE UPDATE OR DELETE ON governance.{table}
                       FOR EACH ROW EXECUTE FUNCTION governance.retain_t07_history()""")


def downgrade() -> None:
    raise RuntimeError("T07 history retained; explicit migration plan required")
