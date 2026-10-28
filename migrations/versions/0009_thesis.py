"""T09 actual TEST Thesis and valuation necessity records; no numeric methods."""

from alembic import op

revision = "0009_thesis"
down_revision = "0008_research"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE thesis.snapshots (
        id text PRIMARY KEY, thesis_id text NOT NULL UNIQUE,
        content_key text NOT NULL, content_hash text NOT NULL, created_at timestamptz NOT NULL
    );
    CREATE TABLE thesis.versions (
        id text PRIMARY KEY, snapshot_id text NOT NULL UNIQUE REFERENCES thesis.snapshots(id),
        completion_id text NOT NULL UNIQUE, content jsonb NOT NULL,
        request_id text NOT NULL UNIQUE REFERENCES workflow.requests(id), run_id text NOT NULL,
        attempt_id text NOT NULL REFERENCES workflow.attempts(id), generated_at timestamptz NOT NULL
    );
    CREATE TABLE thesis.requirements (
        id text PRIMARY KEY, thesis_id text NOT NULL UNIQUE REFERENCES thesis.versions(id),
        content jsonb NOT NULL
    );
    CREATE TABLE thesis.publications (
        id text PRIMARY KEY, completion_id text NOT NULL UNIQUE,
        thesis_id text NOT NULL UNIQUE REFERENCES thesis.versions(id),
        attempt_id text NOT NULL REFERENCES workflow.attempts(id), published_at timestamptz NOT NULL
    );
    CREATE TABLE thesis.outbox (
        id text PRIMARY KEY REFERENCES thesis.publications(id),
        thesis_id text NOT NULL REFERENCES thesis.versions(id)
    );
    CREATE FUNCTION thesis.retain_t09_history() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN RAISE EXCEPTION 'T09 history is append only'; END; $$;
    """)
    for table in ("snapshots", "versions", "requirements", "publications", "outbox"):
        op.execute(f"""CREATE TRIGGER retain_history BEFORE UPDATE OR DELETE ON thesis.{table}
                       FOR EACH ROW EXECUTE FUNCTION thesis.retain_t09_history()""")


def downgrade() -> None:
    raise RuntimeError("T09 history retained; explicit migration plan required")
