"""T11 Portfolio Owner Genesis and its immutable State V0 projection."""

from alembic import op

revision = "0012_portfolio_genesis"
down_revision = "0011_decision"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE portfolio.commands (
        id text PRIMARY KEY, content jsonb NOT NULL,
        created_at timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    CREATE TABLE portfolio.runs (
        id text PRIMARY KEY REFERENCES portfolio.commands(id),
        environment text NOT NULL CHECK (environment IN ('DEV','TEST')),
        portfolio_mode text NOT NULL CHECK (portfolio_mode='SHADOW'),
        completion_id text NOT NULL UNIQUE,
        workflow_run_id text NOT NULL REFERENCES workflow.runs(id),
        request_id text NOT NULL UNIQUE REFERENCES workflow.requests(id),
        attempt_id text NOT NULL REFERENCES workflow.attempts(id),
        created_at timestamptz NOT NULL
    );
    CREATE TABLE portfolio.ledger (
        id text PRIMARY KEY, portfolio_run_id text NOT NULL UNIQUE REFERENCES portfolio.runs(id),
        sequence integer NOT NULL CHECK (sequence=0),
        event_type text NOT NULL CHECK (event_type='OPENING_CASH'),
        currency text NOT NULL CHECK (currency='CNY'),
        cash_delta numeric(18,2) NOT NULL CHECK (cash_delta=1000000.00),
        content jsonb NOT NULL, UNIQUE(id,portfolio_run_id)
    );
    CREATE TABLE portfolio.states (
        portfolio_run_id text PRIMARY KEY REFERENCES portfolio.runs(id),
        version integer NOT NULL CHECK (version=0),
        ledger_event_id text NOT NULL UNIQUE,
        content jsonb NOT NULL,
        FOREIGN KEY (ledger_event_id,portfolio_run_id)
            REFERENCES portfolio.ledger(id,portfolio_run_id)
    );
    CREATE TABLE portfolio.publications (
        id text PRIMARY KEY, completion_id text NOT NULL UNIQUE,
        portfolio_run_id text NOT NULL UNIQUE REFERENCES portfolio.states(portfolio_run_id),
        attempt_id text NOT NULL REFERENCES workflow.attempts(id), published_at timestamptz NOT NULL
    );
    CREATE TABLE portfolio.outbox (
        id text PRIMARY KEY REFERENCES portfolio.publications(id),
        portfolio_run_id text NOT NULL UNIQUE REFERENCES portfolio.states(portfolio_run_id)
    );
    CREATE FUNCTION portfolio.retain_t11_history() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN RAISE EXCEPTION 'T11 history is append only'; END; $$;
    """)
    for table in ("commands", "runs", "ledger", "states", "publications", "outbox"):
        op.execute(f"""CREATE TRIGGER retain_history BEFORE UPDATE OR DELETE ON portfolio.{table}
                       FOR EACH ROW EXECUTE FUNCTION portfolio.retain_t11_history()""")


def downgrade() -> None:
    raise RuntimeError("T11 history retained; explicit migration plan required")
