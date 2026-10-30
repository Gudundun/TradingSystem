"""Explicit nonzero planning; retain old DTOs, content and history."""

from alembic import op

revision = "0021_nonzero_planning"
down_revision = "0020_portfolio_accounting"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE portfolio.planning_snapshots (
        id text PRIMARY KEY, content jsonb NOT NULL, content_hash text NOT NULL
    );
    CREATE TRIGGER retain_history BEFORE UPDATE OR DELETE ON portfolio.planning_snapshots
    FOR EACH ROW EXECUTE FUNCTION portfolio.retain_t11_history();
    ALTER TABLE pcr.plans DROP CONSTRAINT plans_base_state_version_check;
    ALTER TABLE pcr.plans ADD CONSTRAINT plans_base_state_version_check CHECK (
        base_state_version>=0 AND
        (content->'state_ref'->>'version')::bigint=base_state_version AND
        (base_state_version=0 OR content->>'contract_version'='pcr.plan@2')
    );
    """)


def downgrade() -> None:
    raise RuntimeError("Planning history retained; explicit migration plan required")
