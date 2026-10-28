"""T09 adopted synthetic valuation execution, Result then separate Branch publication."""

from alembic import op

revision = "0010_valuation"
down_revision = "0009_thesis"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE thesis.valuation_inputs (
        id text PRIMARY KEY, phase text NOT NULL CHECK (phase IN ('EXECUTE','FINALIZE')),
        content_key text NOT NULL, content_hash text NOT NULL, created_at timestamptz NOT NULL
    );
    CREATE TABLE thesis.valuation_executions (
        id text PRIMARY KEY, snapshot_id text NOT NULL UNIQUE
            REFERENCES thesis.valuation_inputs(id),
        content jsonb NOT NULL, completion_id text NOT NULL UNIQUE,
        request_id text NOT NULL UNIQUE REFERENCES workflow.requests(id), run_id text NOT NULL,
        attempt_id text NOT NULL REFERENCES workflow.attempts(id), generated_at timestamptz NOT NULL
    );
    CREATE TABLE thesis.valuation_results (
        id text PRIMARY KEY, execution_id text NOT NULL UNIQUE
            REFERENCES thesis.valuation_executions(id),
        content jsonb NOT NULL, generated_at timestamptz NOT NULL
    );
    CREATE TABLE thesis.valuation_assertions (
        id text PRIMARY KEY, content jsonb NOT NULL
    );
    CREATE TABLE thesis.valuation_branches (
        id text PRIMARY KEY, execution_id text NOT NULL UNIQUE
            REFERENCES thesis.valuation_executions(id),
        result_id text UNIQUE REFERENCES thesis.valuation_results(id),
        outcome text NOT NULL CHECK(outcome IN ('FORMED','BUSINESS_NOT_ESTIMABLE')),
        content jsonb NOT NULL, generated_at timestamptz NOT NULL,
        CHECK ((outcome='FORMED' AND result_id IS NOT NULL)
            OR (outcome='BUSINESS_NOT_ESTIMABLE' AND result_id IS NULL))
    );
    CREATE TABLE thesis.valuation_publications (
        id text PRIMARY KEY, completion_id text NOT NULL UNIQUE,
        snapshot_id text NOT NULL UNIQUE REFERENCES thesis.valuation_inputs(id),
        execution_id text NOT NULL REFERENCES thesis.valuation_executions(id),
        branch_id text UNIQUE REFERENCES thesis.valuation_branches(id),
        attempt_id text NOT NULL REFERENCES workflow.attempts(id), published_at timestamptz NOT NULL
    );
    CREATE TABLE thesis.valuation_outbox (
        id text PRIMARY KEY REFERENCES thesis.valuation_publications(id),
        execution_id text NOT NULL REFERENCES thesis.valuation_executions(id),
        branch_id text REFERENCES thesis.valuation_branches(id)
    );
    """)
    for table in (
        "valuation_inputs",
        "valuation_executions",
        "valuation_results",
        "valuation_assertions",
        "valuation_branches",
        "valuation_publications",
        "valuation_outbox",
    ):
        op.execute(f"""CREATE TRIGGER retain_history BEFORE UPDATE OR DELETE ON thesis.{table}
                       FOR EACH ROW EXECUTE FUNCTION thesis.retain_t09_history()""")


def downgrade() -> None:
    raise RuntimeError("T09 valuation history retained; explicit migration plan required")
