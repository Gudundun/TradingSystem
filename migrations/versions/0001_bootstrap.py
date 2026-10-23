"""Reserve owner namespaces; no business tables or Workflow runtime."""

from alembic import op

from trading_system.platform.database import SCHEMAS

revision = "0001_bootstrap"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    for schema in SCHEMAS:
        op.execute(f'CREATE SCHEMA "{schema}"')


def downgrade() -> None:
    # RESTRICT refuses to remove a namespace containing later objects.
    for schema in reversed(SCHEMAS):
        op.execute(f'DROP SCHEMA "{schema}" RESTRICT')
