"""T16 isolated TEST Portfolio authority; T11 schema and history stay immutable."""

from alembic import op

revision = "0020_portfolio_accounting"
down_revision = "0019_reevaluation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE portfolio.accounting_inputs (
        id text PRIMARY KEY, content jsonb NOT NULL, content_hash text NOT NULL
    );
    CREATE TABLE portfolio.accounting_runs (
        id text PRIMARY KEY REFERENCES portfolio.runs,
        command_id text NOT NULL UNIQUE REFERENCES portfolio.accounting_inputs,
        content jsonb NOT NULL, content_hash text NOT NULL
    );
    CREATE TABLE portfolio.accounting_events (
        id text PRIMARY KEY, run_id text NOT NULL REFERENCES portfolio.accounting_runs,
        sequence integer NOT NULL CHECK(sequence>=0),
        command_id text NOT NULL UNIQUE REFERENCES portfolio.accounting_inputs,
        content jsonb NOT NULL, content_hash text NOT NULL,
        recorded_at timestamptz NOT NULL, UNIQUE(run_id,sequence), UNIQUE(id,run_id)
    );
    CREATE TABLE portfolio.accounting_states (
        run_id text NOT NULL REFERENCES portfolio.accounting_runs,
        version integer NOT NULL CHECK(version>=0), event_id text NOT NULL UNIQUE,
        content jsonb NOT NULL, content_hash text NOT NULL, PRIMARY KEY(run_id,version),
        FOREIGN KEY(event_id,run_id) REFERENCES portfolio.accounting_events(id,run_id)
    );
    CREATE TABLE portfolio.accounting_heads (
        run_id text PRIMARY KEY REFERENCES portfolio.accounting_runs,
        version integer NOT NULL,
        FOREIGN KEY(run_id,version) REFERENCES portfolio.accounting_states(run_id,version)
    );
    CREATE TABLE portfolio.accounting_publications (
        id text PRIMARY KEY REFERENCES portfolio.accounting_inputs,
        completion_id text NOT NULL UNIQUE, run_id text NOT NULL, version integer NOT NULL,
        event_id text NOT NULL, workflow_run_id text NOT NULL REFERENCES workflow.runs,
        request_id text NOT NULL UNIQUE REFERENCES workflow.requests,
        attempt_id text NOT NULL REFERENCES workflow.attempts,
        published_at timestamptz NOT NULL,
        FOREIGN KEY(run_id,version) REFERENCES portfolio.accounting_states(run_id,version),
        FOREIGN KEY(event_id,run_id) REFERENCES portfolio.accounting_events(id,run_id)
    );
    CREATE TABLE portfolio.accounting_outbox (
        id text PRIMARY KEY REFERENCES portfolio.accounting_publications(completion_id),
        command_id text NOT NULL UNIQUE REFERENCES portfolio.accounting_publications
    );
    CREATE TABLE portfolio.accounting_receipts (
        fill_id text PRIMARY KEY, fill_version text NOT NULL CHECK(fill_version='1'),
        run_id text NOT NULL REFERENCES portfolio.accounting_runs,
        event_id text NOT NULL UNIQUE,
        FOREIGN KEY(event_id,run_id) REFERENCES portfolio.accounting_events(id,run_id)
    );
    """)
    for table in ("inputs", "runs", "events", "states", "publications", "outbox", "receipts"):
        op.execute(f"""CREATE TRIGGER retain_history BEFORE UPDATE OR DELETE
            ON portfolio.accounting_{table}
            FOR EACH ROW EXECUTE FUNCTION portfolio.retain_t11_history()""")


def downgrade() -> None:
    raise RuntimeError("T16 authority retained; explicit migration plan required")
