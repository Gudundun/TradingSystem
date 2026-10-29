"""T13 action -> decision -> exact envelope, atomic publication and revocation audit."""

from alembic import op

revision = "0016_approval_authorization"
down_revision = "0015_approval_display"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    ALTER TABLE governance.families DROP CONSTRAINT families_id_check;
    ALTER TABLE governance.families ADD CONSTRAINT families_id_check CHECK(id IN
      ('InvestmentScopePolicy','PortfolioConstraintPolicy','ApprovalPolicy'));
    CREATE TABLE approval.actions (
        id text PRIMARY KEY, content jsonb NOT NULL, content_hash text NOT NULL,
        acted_at timestamptz NOT NULL
    );
    CREATE TABLE approval.decisions (
        id text PRIMARY KEY REFERENCES approval.actions(id),
        content jsonb NOT NULL, completion_id text NOT NULL UNIQUE,
        request_id text NOT NULL UNIQUE REFERENCES workflow.requests(id),
        run_id text NOT NULL REFERENCES workflow.runs(id),
        attempt_id text NOT NULL REFERENCES workflow.attempts(id),
        issued_at timestamptz NOT NULL
    );
    CREATE TABLE approval.envelopes (
        id text PRIMARY KEY, decision_id text NOT NULL UNIQUE REFERENCES approval.decisions(id),
        content jsonb NOT NULL
    );
    CREATE TABLE approval.publications (
        id text PRIMARY KEY, decision_id text NOT NULL UNIQUE REFERENCES approval.decisions(id),
        completion_id text NOT NULL UNIQUE,
        attempt_id text NOT NULL REFERENCES workflow.attempts(id),
        published_at timestamptz NOT NULL
    );
    CREATE TABLE approval.outbox (
        id text PRIMARY KEY REFERENCES approval.publications(id),
        decision_id text NOT NULL UNIQUE REFERENCES approval.decisions(id)
    );
    CREATE TABLE approval.revocations (
        id text PRIMARY KEY, envelope_id text NOT NULL UNIQUE REFERENCES approval.envelopes(id),
        local_principal text NOT NULL, reason text NOT NULL CHECK(length(trim(reason))>0),
        revoked_at timestamptz NOT NULL
    );
    """)
    for table in ("actions", "decisions", "envelopes", "publications", "outbox", "revocations"):
        op.execute(f"""CREATE TRIGGER retain_history BEFORE UPDATE OR DELETE ON approval.{table}
            FOR EACH ROW EXECUTE FUNCTION approval.retain_history()""")


def downgrade() -> None:
    raise RuntimeError("Approval authority history retained; explicit migration plan required")
