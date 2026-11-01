"""Platform technical delivery and economic acknowledgement; no Ledger ownership."""

from alembic import op

revision = "0023_fill_delivery"
down_revision = "0022_approval_human_wait"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE platform.fill_deliveries (
        id text PRIMARY KEY, event_id text NOT NULL, consumer text NOT NULL,
        content jsonb NOT NULL, content_hash text NOT NULL,
        created_at timestamptz NOT NULL, UNIQUE (event_id,consumer)
    );
    CREATE TABLE platform.fill_delivery_acks (
        delivery_id text PRIMARY KEY REFERENCES platform.fill_deliveries(id),
        content jsonb NOT NULL, content_hash text NOT NULL, recorded_at timestamptz NOT NULL
    );
    CREATE FUNCTION platform.retain_fill_delivery() RETURNS trigger
    LANGUAGE plpgsql AS $$ BEGIN
        RAISE EXCEPTION 'Fill delivery history is immutable';
    END $$;
    CREATE TRIGGER retain_history BEFORE UPDATE OR DELETE ON platform.fill_deliveries
        FOR EACH ROW EXECUTE FUNCTION platform.retain_fill_delivery();
    CREATE TRIGGER retain_history BEFORE UPDATE OR DELETE ON platform.fill_delivery_acks
        FOR EACH ROW EXECUTE FUNCTION platform.retain_fill_delivery();
    """)


def downgrade() -> None:
    raise RuntimeError("Fill delivery history retained; explicit migration plan required")
