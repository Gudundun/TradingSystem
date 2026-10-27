"""T05 append-only market reference versions and exact snapshots."""

from alembic import op

revision = "0005_market_reference"
down_revision = "0004_verified_evidence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE de.market_versions (
        id text NOT NULL, version integer NOT NULL CHECK(version>0),
        kind text NOT NULL CHECK(kind IN ('INSTRUMENT','RULE','CALENDAR','DAILY_BAR')),
        owner text NOT NULL CHECK(owner='de'), contract_version text NOT NULL,
        record_key text NOT NULL, content jsonb NOT NULL,
        system_available_at timestamptz NOT NULL,
        request_id text NOT NULL REFERENCES workflow.requests(id),
        PRIMARY KEY(id,version), UNIQUE(id,record_key)
    );
    CREATE TABLE de.market_snapshots (
        id text PRIMARY KEY, version integer NOT NULL CHECK(version=1),
        owner text NOT NULL CHECK(owner='de'), contract_version text NOT NULL,
        content_hash text NOT NULL, content jsonb NOT NULL,
        created_at timestamptz NOT NULL,
        request_id text NOT NULL UNIQUE REFERENCES workflow.requests(id)
    );
    CREATE TABLE de.t05_results (
        id text PRIMARY KEY, completion_id text NOT NULL UNIQUE,
        content jsonb NOT NULL, created_at timestamptz NOT NULL
    );
    CREATE TABLE de.t05_publications (
        id text PRIMARY KEY, completion_id text NOT NULL UNIQUE,
        result_id text NOT NULL UNIQUE REFERENCES de.t05_results(id),
        attempt_id text NOT NULL REFERENCES workflow.attempts(id),
        published_at timestamptz NOT NULL
    );
    CREATE TABLE de.t05_outbox (
        id text PRIMARY KEY REFERENCES de.t05_publications(id),
        result_id text NOT NULL REFERENCES de.t05_results(id)
    );
    CREATE FUNCTION de.retain_t05_history() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN RAISE EXCEPTION 'T05 history is append only'; END; $$;
    """)
    for table in (
        "market_versions",
        "market_snapshots",
        "t05_results",
        "t05_publications",
        "t05_outbox",
    ):
        op.execute(f"""CREATE TRIGGER retain_history BEFORE UPDATE OR DELETE ON de.{table}
                       FOR EACH ROW EXECUTE FUNCTION de.retain_t05_history()""")


def downgrade() -> None:
    raise RuntimeError("T05 history retained; explicit migration plan required")
