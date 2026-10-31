"""Approval-owned pending requests and immutable mutually exclusive closure."""

from alembic import op

revision = "0022_approval_human_wait"
down_revision = "0021_nonzero_planning"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE approval.wait_requests (
        id text PRIMARY KEY, binding_hash text NOT NULL UNIQUE,
        content jsonb NOT NULL, content_hash text NOT NULL,
        created_at timestamptz NOT NULL, expires_at timestamptz NOT NULL,
        CHECK (expires_at > created_at)
    );
    CREATE TABLE approval.wait_closures (
        wait_id text PRIMARY KEY REFERENCES approval.wait_requests(id),
        kind text NOT NULL CHECK (kind IN ('SUBMITTED','CANCELLED','INVALIDATED')),
        content jsonb NOT NULL, content_hash text NOT NULL, recorded_at timestamptz NOT NULL
    );
    CREATE TRIGGER retain_history BEFORE UPDATE OR DELETE ON approval.wait_requests
        FOR EACH ROW EXECUTE FUNCTION approval.retain_history();
    CREATE TRIGGER retain_history BEFORE UPDATE OR DELETE ON approval.wait_closures
        FOR EACH ROW EXECUTE FUNCTION approval.retain_history();
    """)


def downgrade() -> None:
    raise RuntimeError("Human wait history retained; explicit migration plan required")
