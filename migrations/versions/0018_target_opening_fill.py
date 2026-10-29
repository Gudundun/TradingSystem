"""Independent opening evidence and atomic execution Fill/consumption facts."""

from alembic import op

revision = "0018_target_opening_fill"
down_revision = "0017_execution_rejection"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE de.opening_observations (
      id text PRIMARY KEY, record_key text NOT NULL, content_hash text NOT NULL,
      event_identity text NOT NULL UNIQUE,
      completion_id text NOT NULL UNIQUE,
      request_id text NOT NULL UNIQUE REFERENCES workflow.requests(id),
      run_id text NOT NULL REFERENCES workflow.runs(id),
      attempt_id text NOT NULL REFERENCES workflow.attempts(id), recorded_at timestamptz NOT NULL
    );
    CREATE TABLE de.opening_outbox (
      id text PRIMARY KEY,
      observation_id text NOT NULL UNIQUE REFERENCES de.opening_observations(id)
    );
    CREATE TABLE execution.fill_inputs (
      id text PRIMARY KEY, content jsonb NOT NULL, content_hash text NOT NULL
    );
    CREATE TABLE execution.fill_results (
      id text PRIMARY KEY REFERENCES execution.fill_inputs(id), content jsonb NOT NULL,
      completion_id text NOT NULL UNIQUE,
      request_id text NOT NULL UNIQUE REFERENCES workflow.requests(id),
      run_id text NOT NULL REFERENCES workflow.runs(id),
      attempt_id text NOT NULL REFERENCES workflow.attempts(id), published_at timestamptz NOT NULL
    );
    CREATE TABLE execution.fills (
      id text PRIMARY KEY REFERENCES execution.fill_results(id),
      authorization_id text NOT NULL UNIQUE REFERENCES approval.envelopes(id),
      action_identity text NOT NULL UNIQUE, content jsonb NOT NULL
    );
    CREATE TABLE execution.fill_outbox (
      id text PRIMARY KEY, result_id text NOT NULL UNIQUE REFERENCES execution.fill_results(id)
    );
    """)
    for schema, table in (
        ("de", "opening_observations"),
        ("de", "opening_outbox"),
        ("execution", "fill_inputs"),
        ("execution", "fill_results"),
        ("execution", "fills"),
        ("execution", "fill_outbox"),
    ):
        op.execute(f"""CREATE TRIGGER retain_history BEFORE UPDATE OR DELETE ON {schema}.{table}
            FOR EACH ROW EXECUTE FUNCTION approval.retain_history()""")


def downgrade() -> None:
    raise RuntimeError("Opening/Fill history retained; explicit migration plan required")
