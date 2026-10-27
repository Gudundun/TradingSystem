"""T04 append-only candidates, operator decisions and frozen evidence contexts."""

from alembic import op

revision = "0004_verified_evidence"
down_revision = "0003_evidence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE de.extraction_candidates (
        id text PRIMARY KEY, raw_id text NOT NULL REFERENCES de.evidence(id),
        version integer NOT NULL CHECK(version>0),
        content_hash text NOT NULL CHECK(content_hash ~ '^[0-9a-f]{64}$'),
        content jsonb NOT NULL, validation text NOT NULL CHECK(validation IN ('PASS','FAIL')),
        created_at timestamptz NOT NULL, expires_at timestamptz NOT NULL,
        request_id text NOT NULL REFERENCES workflow.requests(id),
        UNIQUE(raw_id,version), CHECK(expires_at>created_at)
    );
    CREATE TABLE de.human_verifications (
        id text PRIMARY KEY,
        candidate_id text NOT NULL UNIQUE REFERENCES de.extraction_candidates(id),
        candidate_hash text NOT NULL,
        decision text NOT NULL CHECK(decision IN ('APPROVE','REJECT')),
        action jsonb NOT NULL, recorded_at timestamptz NOT NULL,
        request_id text NOT NULL REFERENCES workflow.requests(id)
    );
    CREATE TABLE de.structured_evidence (
        id text NOT NULL, version integer NOT NULL CHECK(version>0),
        owner text NOT NULL CHECK(owner='de'), contract_version text NOT NULL,
        candidate_id text NOT NULL UNIQUE REFERENCES de.extraction_candidates(id),
        verification_id text NOT NULL UNIQUE REFERENCES de.human_verifications(id),
        content jsonb NOT NULL, system_available_at timestamptz NOT NULL,
        market_available_at timestamptz, created_at timestamptz NOT NULL,
        PRIMARY KEY(id,version)
    );
    CREATE TABLE de.research_contexts (
        id text PRIMARY KEY, version integer NOT NULL CHECK(version=1),
        owner text NOT NULL CHECK(owner='de'), contract_version text NOT NULL,
        content_hash text NOT NULL, content jsonb NOT NULL, created_at timestamptz NOT NULL
    );
    CREATE TABLE de.t04_results (
        id text PRIMARY KEY, completion_id text NOT NULL UNIQUE,
        content jsonb NOT NULL, created_at timestamptz NOT NULL
    );
    CREATE TABLE de.t04_publications (
        id text PRIMARY KEY, completion_id text NOT NULL UNIQUE,
        result_id text NOT NULL UNIQUE REFERENCES de.t04_results(id),
        attempt_id text NOT NULL REFERENCES workflow.attempts(id), published_at timestamptz NOT NULL
    );
    CREATE TABLE de.t04_outbox (
        id text PRIMARY KEY REFERENCES de.t04_publications(id),
        result_id text NOT NULL REFERENCES de.t04_results(id)
    );
    CREATE FUNCTION de.retain_t04_history() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN RAISE EXCEPTION 'T04 history is append only'; END; $$;
    """)
    for table in (
        "extraction_candidates",
        "human_verifications",
        "structured_evidence",
        "research_contexts",
        "t04_results",
        "t04_publications",
        "t04_outbox",
    ):
        op.execute(f"""CREATE TRIGGER retain_history BEFORE UPDATE OR DELETE ON de.{table}
                       FOR EACH ROW EXECUTE FUNCTION de.retain_t04_history()""")


def downgrade() -> None:
    raise RuntimeError("T04 history retained; explicit migration plan required")
