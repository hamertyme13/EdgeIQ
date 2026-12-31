"""Keep sequential streaks separate from the entry ledger."""

import sqlalchemy as sa
from alembic import op

revision = "w16e9c8f3d74"
down_revision = "v15d8b7e2c63"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("streaks"):
        return
    op.create_table(
        "streaks",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("slot", sa.Integer(), nullable=True),
        sa.Column("created_day", sa.String(10), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("state", sa.JSON(), nullable=False),
        sa.UniqueConstraint("slot", "created_day", name="uq_streak_slot_day"),
    )
    op.create_index("ix_streaks_slot", "streaks", ["slot"])
    op.create_index("ix_streaks_status", "streaks", ["status"])


def downgrade() -> None:
    op.drop_table("streaks")
