"""T22 candidate only: Learning authority; parent is 0023, not unaccepted T20.

The coordinator must linearize this candidate with adjacent migrations before
integration. This checkout has one head; it does not define deployment order.
"""

from alembic import op

revision = "0024_t22_learning_candidate"
down_revision = "0023_fill_delivery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE learning.inputs (
        id text PRIMARY KEY, kind text NOT NULL CHECK(kind IN ('DECLARE','REVIEW','PROPOSE')),
        business_key text NOT NULL UNIQUE, command jsonb NOT NULL,
        content_key text NOT NULL, content_hash text NOT NULL,
        frozen_at timestamptz NOT NULL
    );
    CREATE TABLE learning.results (
        id text PRIMARY KEY REFERENCES learning.inputs(id),
        content jsonb NOT NULL, content_hash text NOT NULL,
        request_id text NOT NULL REFERENCES workflow.requests(id),
        attempt_id text NOT NULL REFERENCES workflow.attempts(id),
        run_id text NOT NULL REFERENCES workflow.runs(id),
        generated_at timestamptz NOT NULL
    );
    CREATE TABLE learning.publications (
        id text PRIMARY KEY, completion_id text NOT NULL UNIQUE,
        result_id text NOT NULL UNIQUE REFERENCES learning.results(id),
        request_id text NOT NULL UNIQUE REFERENCES workflow.requests(id),
        attempt_id text NOT NULL REFERENCES workflow.attempts(id),
        published_at timestamptz NOT NULL
    );
    CREATE TABLE learning.outbox (
        id text PRIMARY KEY REFERENCES learning.publications(id),
        result_id text NOT NULL UNIQUE REFERENCES learning.results(id)
    );
    CREATE TABLE learning.horizons (
        horizon_id text NOT NULL, version integer NOT NULL CHECK(version>0),
        declaration_id text NOT NULL UNIQUE REFERENCES learning.results(id),
        horizon_key text NOT NULL UNIQUE,
        PRIMARY KEY (horizon_id,version)
    );
    CREATE FUNCTION learning.retain_history() RETURNS trigger
    LANGUAGE plpgsql AS $$ BEGIN
        RAISE EXCEPTION 'Learning history is immutable';
    END $$;
    """)
    for table in ("inputs", "results", "publications", "outbox", "horizons"):
        op.execute(f"""CREATE TRIGGER retain_history BEFORE UPDATE OR DELETE ON learning.{table}
            FOR EACH ROW EXECUTE FUNCTION learning.retain_history()""")


def downgrade() -> None:
    raise RuntimeError("Learning authority retained; explicit migration plan required")
