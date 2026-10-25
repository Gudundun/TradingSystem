"""T02 durable control plane and isolated synthetic capability fixture."""

from alembic import op

revision = "0002_workflow"
down_revision = "0001_bootstrap"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE workflow.runs (
        id text PRIMARY KEY, intake_key text NOT NULL UNIQUE,
        definition text NOT NULL, specification jsonb NOT NULL,
        state text NOT NULL CHECK (state IN ('PENDING','RUNNING','WAITING','SUCCEEDED',
            'TERMINAL_FAILURE','CANCELLED','OBSOLETE')),
        created_at timestamptz NOT NULL, deadline timestamptz NOT NULL,
        blocked_reason text
    );
    CREATE TABLE workflow.requests (
        id text PRIMARY KEY, run_id text NOT NULL REFERENCES workflow.runs(id),
        step integer NOT NULL, operation text NOT NULL,
        specification jsonb NOT NULL, completion_id text NOT NULL UNIQUE,
        state text NOT NULL CHECK (state IN ('PENDING','READY','RUNNING','WAITING',
            'RETRYABLE_FAILURE','SUCCEEDED','TERMINAL_FAILURE','CANCELLED','OBSOLETE')),
        attempts integer NOT NULL DEFAULT 0, retry_at timestamptz,
        result_ref text, UNIQUE(run_id,step),
        CHECK ((state = 'SUCCEEDED') = (result_ref IS NOT NULL)),
        CHECK ((state = 'RETRYABLE_FAILURE') = (retry_at IS NOT NULL))
    );
    CREATE TABLE workflow.dependencies (
        request_id text NOT NULL REFERENCES workflow.requests(id),
        producer_id text NOT NULL REFERENCES workflow.requests(id),
        state text NOT NULL CHECK (state IN ('UNRESOLVED','SATISFIED','IMPOSSIBLE')),
        result_ref text, PRIMARY KEY(request_id,producer_id),
        CHECK ((state = 'SATISFIED') = (result_ref IS NOT NULL))
    );
    CREATE TABLE workflow.attempts (
        id text PRIMARY KEY, request_id text NOT NULL REFERENCES workflow.requests(id),
        ordinal integer NOT NULL, state text NOT NULL CHECK (state IN ('CREATED',
            'DISPATCHED','RUNNING','RECONCILING','SUCCEEDED','FAILED','TIMED_OUT','CANCELLED')),
        context jsonb NOT NULL, started_at timestamptz NOT NULL,
        lease_until timestamptz NOT NULL, failure_class text,
        UNIQUE(request_id,ordinal)
    );
    CREATE UNIQUE INDEX one_active_attempt ON workflow.attempts(request_id)
        WHERE state IN ('CREATED','DISPATCHED','RUNNING','RECONCILING');
    CREATE TABLE workflow.transitions (
        sequence bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        entity_id text NOT NULL, state text NOT NULL, reason text NOT NULL,
        recorded_at timestamptz NOT NULL
    );
    CREATE TABLE platform.t02_results (
        id text PRIMARY KEY, completion_id text NOT NULL UNIQUE,
        operation text NOT NULL, value bigint NOT NULL,
        published_at timestamptz NOT NULL
    );
    CREATE TABLE platform.t02_publications (
        id text PRIMARY KEY, completion_id text NOT NULL UNIQUE,
        result_id text NOT NULL UNIQUE REFERENCES platform.t02_results(id),
        attempt_id text NOT NULL REFERENCES workflow.attempts(id),
        published_at timestamptz NOT NULL
    );
    CREATE TABLE platform.t02_outbox (
        id text PRIMARY KEY REFERENCES platform.t02_publications(id),
        result_id text NOT NULL REFERENCES platform.t02_results(id),
        deliveries integer NOT NULL DEFAULT 0, acknowledged boolean NOT NULL DEFAULT false
    );
    CREATE TABLE platform.t02_receipts (
        event_id text PRIMARY KEY REFERENCES platform.t02_outbox(id),
        result_id text NOT NULL REFERENCES platform.t02_results(id),
        received_at timestamptz NOT NULL
    );
    """)


def downgrade() -> None:
    raise RuntimeError("T02 history is retained; downgrade requires an explicit migration plan")
