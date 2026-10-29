"""Immutable actual CLI output receipts; no permission policy or authorization."""

from alembic import op

revision = "0015_approval_display"
down_revision = "0014_portfolio_plan"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE approval.displays (
        id text PRIMARY KEY,
        plan_id text NOT NULL REFERENCES pcr.plans(id),
        plan_version bigint NOT NULL CHECK(plan_version>0),
        plan_hash text NOT NULL,
        display_hash text NOT NULL,
        content_key text NOT NULL,
        content_hash text NOT NULL,
        local_principal text NOT NULL,
        emitted_at timestamptz NOT NULL,
        transport text NOT NULL CHECK(transport='CLI_STDOUT_FLUSHED'),
        UNIQUE(id,plan_id,plan_version)
    );
    CREATE FUNCTION approval.retain_history() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN RAISE EXCEPTION 'Approval history is append only'; END; $$;
    CREATE TRIGGER retain_history BEFORE UPDATE OR DELETE ON approval.displays
    FOR EACH ROW EXECUTE FUNCTION approval.retain_history();
    """)


def downgrade() -> None:
    raise RuntimeError("Approval history retained; explicit migration plan required")
