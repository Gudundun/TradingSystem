"""T06 Model Services history; no business authority tables."""

from alembic import op

revision = "0006_model_gateway"
down_revision = "0005_market_reference"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE model.prompts (
        name text NOT NULL, version text NOT NULL, template_hash text NOT NULL,
        PRIMARY KEY(name,version)
    );
    CREATE TABLE model.runs (
        id text PRIMARY KEY REFERENCES workflow.requests(id),
        workflow_run_id text NOT NULL,
        snapshot_ref text NOT NULL, snapshot_hash text NOT NULL,
        context jsonb NOT NULL, created_at timestamptz NOT NULL
    );
    CREATE TABLE model.calls (
        id text PRIMARY KEY, model_run_id text NOT NULL REFERENCES model.runs(id),
        ordinal integer NOT NULL CHECK(ordinal>0),
        workflow_attempt_id text NOT NULL REFERENCES workflow.attempts(id),
        started_at timestamptz NOT NULL, UNIQUE(model_run_id,ordinal)
    );
    CREATE TABLE model.outcomes (
        call_id text PRIMARY KEY REFERENCES model.calls(id),
        content jsonb NOT NULL, recorded_at timestamptz NOT NULL
    );
    CREATE TABLE model.results (
        id text PRIMARY KEY, completion_id text NOT NULL UNIQUE,
        model_run_id text NOT NULL UNIQUE REFERENCES model.runs(id),
        call_id text NOT NULL REFERENCES model.outcomes(call_id),
        created_at timestamptz NOT NULL
    );
    CREATE TABLE model.publications (
        id text PRIMARY KEY, completion_id text NOT NULL UNIQUE,
        result_id text NOT NULL UNIQUE REFERENCES model.results(id),
        attempt_id text NOT NULL REFERENCES workflow.attempts(id),
        published_at timestamptz NOT NULL
    );
    CREATE TABLE model.outbox (
        id text PRIMARY KEY REFERENCES model.publications(id),
        result_id text NOT NULL REFERENCES model.results(id)
    );
    CREATE FUNCTION model.retain_t06_history() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN RAISE EXCEPTION 'T06 history is append only'; END; $$;
    """)
    for table in ("prompts", "runs", "calls", "outcomes", "results", "publications", "outbox"):
        op.execute(f"""CREATE TRIGGER retain_history BEFORE UPDATE OR DELETE ON model.{table}
                       FOR EACH ROW EXECUTE FUNCTION model.retain_t06_history()""")


def downgrade() -> None:
    raise RuntimeError("T06 history retained; explicit migration plan required")
