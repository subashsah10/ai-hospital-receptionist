"""heart clarification"""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("journeys", sa.Column("clarify_count", sa.Integer(), server_default="0", nullable=False))
    op.add_column("journeys", sa.Column("routine_confirmed_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("journeys", "routine_confirmed_at")
    op.drop_column("journeys", "clarify_count")
