"""T03 RAW Authority; expand-only, no rewrite of T01/T02 history."""

from alembic import op

revision = "0003_evidence"
down_revision = "0002_workflow"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE de.raw_artifacts (
        sha256 text PRIMARY KEY CHECK (sha256 ~ '^[0-9a-f]{64}$'),
        storage_key text NOT NULL UNIQUE, byte_length bigint NOT NULL CHECK (byte_length > 0),
        media_type text NOT NULL CHECK (media_type='application/pdf'),
        ingested_at timestamptz NOT NULL
    );
    CREATE TABLE de.evidence (
        id text PRIMARY KEY, version text NOT NULL CHECK (version='1'),
        owner text NOT NULL CHECK (owner='de'), contract_version text NOT NULL,
        sha256 text NOT NULL UNIQUE REFERENCES de.raw_artifacts(sha256),
        document_identity text NOT NULL UNIQUE, fixture boolean NOT NULL,
        origin_request_id text NOT NULL REFERENCES workflow.requests(id),
        metadata jsonb NOT NULL, ingested_at timestamptz NOT NULL,
        available_at timestamptz, unit text,
        CHECK (available_at IS NULL AND unit IS NULL)
    );
    CREATE TABLE de.sources (
        id text PRIMARY KEY CHECK (id IN ('SZSE','CNINFO')),
        role text NOT NULL CHECK ((id='SZSE' AND role='PRIMARY') OR
                                (id='CNINFO' AND role='VERIFICATION'))
    );
    CREATE TABLE de.lineage (
        id text PRIMARY KEY, evidence_id text NOT NULL REFERENCES de.evidence(id),
        source_id text NOT NULL REFERENCES de.sources(id), url text NOT NULL,
        relation text NOT NULL CHECK (relation IN ('PRIMARY_ARTIFACT','SAME_ARTIFACT_MIRROR')),
        independence_group text NOT NULL REFERENCES de.evidence(id),
        submission jsonb NOT NULL, usage_basis_key text NOT NULL,
        run_id text NOT NULL REFERENCES workflow.runs(id),
        request_id text NOT NULL REFERENCES workflow.requests(id),
        attempt_id text NOT NULL REFERENCES workflow.attempts(id), recorded_at timestamptz NOT NULL,
        UNIQUE (request_id,source_id)
    );
    CREATE TABLE de.results (
        id text PRIMARY KEY, completion_id text NOT NULL UNIQUE,
        evidence_id text NOT NULL REFERENCES de.evidence(id),
        evidence_version text NOT NULL CHECK (evidence_version='1'), created_at timestamptz NOT NULL
    );
    CREATE TABLE de.publications (
        id text PRIMARY KEY, completion_id text NOT NULL UNIQUE,
        result_id text NOT NULL UNIQUE REFERENCES de.results(id),
        attempt_id text NOT NULL REFERENCES workflow.attempts(id), published_at timestamptz NOT NULL
    );
    CREATE TABLE de.outbox (
        id text PRIMARY KEY REFERENCES de.publications(id),
        result_id text NOT NULL REFERENCES de.results(id)
    );
    """)


def downgrade() -> None:
    raise RuntimeError("Evidence history retained; explicit migration plan required")
