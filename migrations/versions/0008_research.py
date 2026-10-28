"""T08 append-only Research input and Assessment authority."""

from alembic import op

revision = "0008_research"
down_revision = "0007_governance"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE research.snapshots (
        id text PRIMARY KEY,
        model_request_id text NOT NULL UNIQUE REFERENCES model.runs(id),
        content_key text NOT NULL, content_hash text NOT NULL, created_at timestamptz NOT NULL
    );
    CREATE TABLE research.assessments (
        id text PRIMARY KEY, snapshot_id text NOT NULL UNIQUE REFERENCES research.snapshots(id),
        completion_id text NOT NULL UNIQUE, content jsonb NOT NULL,
        request_id text NOT NULL UNIQUE REFERENCES workflow.requests(id), run_id text NOT NULL,
        attempt_id text NOT NULL REFERENCES workflow.attempts(id), generated_at timestamptz NOT NULL
    );
    CREATE TABLE research.publications (
        id text PRIMARY KEY, completion_id text NOT NULL UNIQUE,
        assessment_id text NOT NULL UNIQUE REFERENCES research.assessments(id),
        attempt_id text NOT NULL REFERENCES workflow.attempts(id), published_at timestamptz NOT NULL
    );
    CREATE TABLE research.outbox (
        id text PRIMARY KEY REFERENCES research.publications(id),
        assessment_id text NOT NULL REFERENCES research.assessments(id)
    );
    CREATE FUNCTION research.retain_t08_history() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN RAISE EXCEPTION 'T08 history is append only'; END; $$;
    """)
    for table in ("snapshots", "assessments", "publications", "outbox"):
        op.execute(f"""CREATE TRIGGER retain_history BEFORE UPDATE OR DELETE ON research.{table}
                       FOR EACH ROW EXECUTE FUNCTION research.retain_t08_history()""")


def downgrade() -> None:
    raise RuntimeError("T08 history retained; explicit migration plan required")
