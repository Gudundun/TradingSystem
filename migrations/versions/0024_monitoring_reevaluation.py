"""Durable Monitoring facts and distinct Main causal requests, TEST only in code."""

from alembic import op

revision = "0024_monitoring_reevaluation"
down_revision = "0023_fill_delivery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE monitoring.rules (
      producer text NOT NULL, rule_id text NOT NULL, version text NOT NULL,
      content jsonb NOT NULL, content_hash text NOT NULL,
      PRIMARY KEY (producer,rule_id,version)
    );
    CREATE TABLE monitoring.observations (
      id text PRIMARY KEY, content jsonb NOT NULL, content_hash text NOT NULL,
      observed_at timestamptz NOT NULL
    );
    CREATE TABLE monitoring.triggers (
      id text PRIMARY KEY, semantic_key text NOT NULL UNIQUE,
      observation_id text NOT NULL REFERENCES monitoring.observations(id),
      content jsonb NOT NULL, content_hash text NOT NULL, published_at timestamptz NOT NULL
    );
    CREATE TABLE workflow.monitoring_inputs (
      id text PRIMARY KEY REFERENCES monitoring.triggers(id),
      decision_id text NOT NULL UNIQUE, content jsonb NOT NULL, content_hash text NOT NULL
    );
    CREATE TABLE workflow.monitoring_requests (
      id text PRIMARY KEY REFERENCES workflow.monitoring_inputs(id),
      content jsonb NOT NULL, completion_id text NOT NULL UNIQUE,
      request_id text NOT NULL UNIQUE REFERENCES workflow.requests(id),
      run_id text NOT NULL UNIQUE REFERENCES workflow.runs(id),
      attempt_id text NOT NULL REFERENCES workflow.attempts(id), published_at timestamptz NOT NULL
    );
    CREATE TABLE workflow.monitoring_outbox (
      id text PRIMARY KEY,
      trigger_id text NOT NULL UNIQUE REFERENCES workflow.monitoring_requests(id)
    );
    """)
    for schema, tables in (
        ("monitoring", ("rules", "observations", "triggers")),
        ("workflow", ("monitoring_inputs", "monitoring_requests", "monitoring_outbox")),
    ):
        for table in tables:
            op.execute(f"""CREATE TRIGGER retain_history BEFORE UPDATE OR DELETE ON {schema}.{table}
            FOR EACH ROW EXECUTE FUNCTION approval.retain_history()""")


def downgrade() -> None:
    raise RuntimeError("Monitoring history retained; explicit migration plan required")
