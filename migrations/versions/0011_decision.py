"""T10 Decision-owned TEST results and non-executable proposal/candidate."""

from alembic import op

revision = "0011_decision"
down_revision = "0010_valuation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE decision.snapshots (
        id text PRIMARY KEY, decision_id text NOT NULL UNIQUE,
        content_key text NOT NULL, content_hash text NOT NULL, created_at timestamptz NOT NULL
    );
    CREATE TABLE decision.results (
        id text PRIMARY KEY, snapshot_id text NOT NULL UNIQUE REFERENCES decision.snapshots(id),
        completion_id text NOT NULL UNIQUE, content jsonb NOT NULL,
        request_id text NOT NULL UNIQUE REFERENCES workflow.requests(id), run_id text NOT NULL,
        attempt_id text NOT NULL REFERENCES workflow.attempts(id), generated_at timestamptz NOT NULL
    );
    CREATE TABLE decision.proposals (
        id text PRIMARY KEY, decision_id text NOT NULL UNIQUE REFERENCES decision.results(id),
        content jsonb NOT NULL
    );
    CREATE TABLE decision.publications (
        id text PRIMARY KEY, completion_id text NOT NULL UNIQUE,
        decision_id text NOT NULL UNIQUE REFERENCES decision.results(id),
        attempt_id text NOT NULL REFERENCES workflow.attempts(id), published_at timestamptz NOT NULL
    );
    CREATE TABLE decision.outbox (
        id text PRIMARY KEY REFERENCES decision.publications(id),
        decision_id text NOT NULL REFERENCES decision.results(id)
    );
    CREATE FUNCTION decision.retain_t10_history() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN RAISE EXCEPTION 'T10 history is append only'; END; $$;
    """)
    for table in ("snapshots", "results", "proposals", "publications", "outbox"):
        op.execute(f"""CREATE TRIGGER retain_history BEFORE UPDATE OR DELETE ON decision.{table}
                       FOR EACH ROW EXECUTE FUNCTION decision.retain_t10_history()""")


def downgrade() -> None:
    raise RuntimeError("T10 history retained; explicit migration plan required")
