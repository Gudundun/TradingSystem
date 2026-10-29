"""T14 adopted rejection stage only: no order, Fill or permission consumption table."""

from alembic import op

revision = "0017_execution_rejection"
down_revision = "0016_approval_authorization"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    ALTER TABLE governance.families DROP CONSTRAINT families_id_check;
    ALTER TABLE governance.families ADD CONSTRAINT families_id_check CHECK(id IN
      ('InvestmentScopePolicy','PortfolioConstraintPolicy','ApprovalPolicy','ExecutionPolicy'));
    CREATE TABLE execution.inputs (
        id text PRIMARY KEY, content jsonb NOT NULL, content_hash text NOT NULL
    );
    CREATE TABLE execution.assessments (
        id text PRIMARY KEY REFERENCES execution.inputs(id), content jsonb NOT NULL,
        completion_id text NOT NULL UNIQUE,
        request_id text NOT NULL UNIQUE REFERENCES workflow.requests(id),
        run_id text NOT NULL REFERENCES workflow.runs(id),
        attempt_id text NOT NULL REFERENCES workflow.attempts(id),
        evaluated_at timestamptz NOT NULL
    );
    CREATE TABLE execution.publications (
        id text PRIMARY KEY,
        assessment_id text NOT NULL UNIQUE REFERENCES execution.assessments(id),
        completion_id text NOT NULL UNIQUE,
        attempt_id text NOT NULL REFERENCES workflow.attempts(id), published_at timestamptz NOT NULL
    );
    CREATE TABLE execution.outbox (
        id text PRIMARY KEY REFERENCES execution.publications(id),
        assessment_id text NOT NULL UNIQUE REFERENCES execution.assessments(id)
    );
    """)
    for table in ("inputs", "assessments", "publications", "outbox"):
        op.execute(f"""CREATE TRIGGER retain_history BEFORE UPDATE OR DELETE ON execution.{table}
            FOR EACH ROW EXECUTE FUNCTION approval.retain_history()""")


def downgrade() -> None:
    raise RuntimeError("Execution refusal history retained; explicit migration plan required")
