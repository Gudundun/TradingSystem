"""Main consumes stale facts, retaining causal routes and old Action invalidation."""

from alembic import op

revision = "0019_reevaluation"
down_revision = "0018_target_opening_fill"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE workflow.reevaluation_inputs (
      id text PRIMARY KEY, execution_id text NOT NULL UNIQUE REFERENCES execution.fill_results(id),
      content jsonb NOT NULL, content_hash text NOT NULL
    );
    CREATE TABLE workflow.reevaluations (
      id text PRIMARY KEY REFERENCES workflow.reevaluation_inputs(id),
      content jsonb NOT NULL, completion_id text NOT NULL UNIQUE,
      request_id text NOT NULL UNIQUE REFERENCES workflow.requests(id),
      run_id text NOT NULL REFERENCES workflow.runs(id),
      attempt_id text NOT NULL REFERENCES workflow.attempts(id), published_at timestamptz NOT NULL
    );
    CREATE TABLE workflow.reevaluation_outbox (
      id text PRIMARY KEY,
      reevaluation_id text NOT NULL UNIQUE REFERENCES workflow.reevaluations(id)
    );
    CREATE TABLE workflow.reevaluation_routes (
      reevaluation_id text NOT NULL REFERENCES workflow.reevaluations(id),
      stage text NOT NULL CHECK (stage IN ('DECISION','PCR')),
      intake_key text NOT NULL UNIQUE, content jsonb NOT NULL, content_hash text NOT NULL,
      created_at timestamptz NOT NULL, PRIMARY KEY (reevaluation_id,stage)
    );
    """)
    for schema, table in (
        ("workflow", "reevaluation_inputs"),
        ("workflow", "reevaluations"),
        ("workflow", "reevaluation_outbox"),
        ("workflow", "reevaluation_routes"),
    ):
        op.execute(f"""CREATE TRIGGER retain_history BEFORE UPDATE OR DELETE ON {schema}.{table}
        FOR EACH ROW EXECUTE FUNCTION approval.retain_history()""")


def downgrade() -> None:
    raise RuntimeError("Reevaluation history retained; explicit migration plan required")
