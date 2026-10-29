"""Extend the established Governance family allowlist; retain all old policy history."""

from alembic import op

revision = "0013_portfolio_constraint_policy"
down_revision = "0012_portfolio_genesis"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""ALTER TABLE governance.families DROP CONSTRAINT families_id_check;
        ALTER TABLE governance.families ADD CONSTRAINT families_id_check
        CHECK(id IN ('InvestmentScopePolicy','PortfolioConstraintPolicy'));""")


def downgrade() -> None:
    raise RuntimeError("Policy history retained; explicit migration plan required")
