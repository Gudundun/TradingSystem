"""Persist versioned Main schedules and the scheduling decision history."""

from alembic import op

revision = "0026_scheduler"
down_revision = "0025_learning_review"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE workflow.schedule_definitions (
        schedule_id text NOT NULL,
        version integer NOT NULL CHECK (version > 0),
        first_date date NOT NULL,
        last_date date NOT NULL CHECK (last_date >= first_date),
        definition jsonb NOT NULL,
        content_hash text NOT NULL,
        registered_at timestamptz NOT NULL,
        PRIMARY KEY (schedule_id, version)
    );
    CREATE TABLE workflow.schedule_events (
        event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        schedule_id text NOT NULL,
        version integer NOT NULL,
        logical_date date,
        kind text NOT NULL CHECK (kind IN (
            'TICK','BATCH_OPEN','BATCH_DATE','BATCH_CLOSE','INTENT','CLAIM','RECEIPT','DISPOSITION'
        )),
        batch_id bigint REFERENCES workflow.schedule_events(event_id),
        trigger_id text,
        payload jsonb NOT NULL,
        recorded_at timestamptz NOT NULL,
        FOREIGN KEY (schedule_id, version)
            REFERENCES workflow.schedule_definitions(schedule_id, version),
        CHECK ((kind IN ('BATCH_DATE','INTENT','CLAIM','RECEIPT','DISPOSITION')) =
            (logical_date IS NOT NULL)),
        CHECK (kind NOT IN ('INTENT','CLAIM') OR trigger_id IS NOT NULL),
        CHECK (kind NOT IN ('BATCH_DATE','BATCH_CLOSE') OR batch_id IS NOT NULL)
    );
    CREATE INDEX schedule_event_scope
        ON workflow.schedule_events (schedule_id, version, event_id);
    CREATE UNIQUE INDEX schedule_date_intent
        ON workflow.schedule_events (schedule_id, logical_date) WHERE kind IN ('INTENT','CLAIM');
    CREATE UNIQUE INDEX schedule_trigger_intent
        ON workflow.schedule_events (trigger_id) WHERE kind IN ('INTENT','CLAIM');
    CREATE UNIQUE INDEX schedule_date_batch
        ON workflow.schedule_events (schedule_id, logical_date) WHERE kind='BATCH_DATE';
    CREATE UNIQUE INDEX schedule_batch_selection
        ON workflow.schedule_events (batch_id) WHERE kind='INTENT' AND batch_id IS NOT NULL;
    CREATE UNIQUE INDEX schedule_batch_close
        ON workflow.schedule_events (batch_id) WHERE kind='BATCH_CLOSE';
    CREATE TRIGGER retain_history BEFORE UPDATE OR DELETE ON workflow.schedule_definitions
        FOR EACH ROW EXECUTE FUNCTION approval.retain_history();
    CREATE TRIGGER retain_history BEFORE UPDATE OR DELETE ON workflow.schedule_events
        FOR EACH ROW EXECUTE FUNCTION approval.retain_history();
    """)


def downgrade() -> None:
    raise RuntimeError("Schedule history retained; explicit migration plan required")
