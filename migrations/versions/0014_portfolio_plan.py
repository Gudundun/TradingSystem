"""PC&R-only atomic construction DAG and append-only Plan/Actions history."""

from alembic import op

revision = "0014_portfolio_plan"
down_revision = "0013_portfolio_constraint_policy"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE pcr.snapshots (
        id text PRIMARY KEY, plan_id text NOT NULL, content_key text NOT NULL,
        content_hash text NOT NULL, frozen_at timestamptz NOT NULL
    );
    CREATE TABLE pcr.targets (
        id text PRIMARY KEY, snapshot_id text NOT NULL UNIQUE REFERENCES pcr.snapshots(id),
        content jsonb NOT NULL
    );
    CREATE TABLE pcr.assessments (
        id text PRIMARY KEY, target_id text NOT NULL UNIQUE REFERENCES pcr.targets(id),
        content jsonb NOT NULL
    );
    CREATE TABLE pcr.evaluations (
        id text PRIMARY KEY, assessment_id text NOT NULL UNIQUE REFERENCES pcr.assessments(id),
        content jsonb NOT NULL
    );
    CREATE TABLE pcr.plans (
        id text PRIMARY KEY, portfolio_run_id text NOT NULL REFERENCES portfolio.runs(id),
        version bigint NOT NULL CHECK(version>0),
        base_state_version bigint NOT NULL CHECK(base_state_version=0),
        snapshot_id text NOT NULL UNIQUE REFERENCES pcr.snapshots(id),
        evaluation_id text NOT NULL UNIQUE REFERENCES pcr.evaluations(id),
        completion_id text NOT NULL UNIQUE, content jsonb NOT NULL,
        request_id text NOT NULL UNIQUE REFERENCES workflow.requests(id),
        run_id text NOT NULL REFERENCES workflow.runs(id),
        attempt_id text NOT NULL REFERENCES workflow.attempts(id),
        generated_at timestamptz NOT NULL,
        UNIQUE(portfolio_run_id,version)
    );
    CREATE TABLE pcr.actions (
        id text PRIMARY KEY, plan_id text NOT NULL UNIQUE REFERENCES pcr.plans(id),
        content jsonb NOT NULL
    );
    CREATE TABLE pcr.heads (
        portfolio_run_id text PRIMARY KEY REFERENCES portfolio.runs(id),
        version bigint NOT NULL CHECK(version>=0), plan_id text UNIQUE REFERENCES pcr.plans(id),
        CHECK((version=0 AND plan_id IS NULL) OR (version>0 AND plan_id IS NOT NULL))
    );
    CREATE TABLE pcr.publications (
        id text PRIMARY KEY, completion_id text NOT NULL UNIQUE,
        plan_id text NOT NULL UNIQUE REFERENCES pcr.plans(id),
        attempt_id text NOT NULL REFERENCES workflow.attempts(id), published_at timestamptz NOT NULL
    );
    CREATE TABLE pcr.outbox (
        id text PRIMARY KEY REFERENCES pcr.publications(id),
        plan_id text NOT NULL UNIQUE REFERENCES pcr.plans(id)
    );
    CREATE FUNCTION pcr.retain_plan_history() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN RAISE EXCEPTION 'PC&R history is append only'; END; $$;
    """)
    for table in (
        "snapshots",
        "targets",
        "assessments",
        "evaluations",
        "plans",
        "actions",
        "publications",
        "outbox",
    ):
        op.execute(f"""CREATE TRIGGER retain_history BEFORE UPDATE OR DELETE ON pcr.{table}
            FOR EACH ROW EXECUTE FUNCTION pcr.retain_plan_history()""")


def downgrade() -> None:
    raise RuntimeError("Plan history retained; explicit migration plan required")
