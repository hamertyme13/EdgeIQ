"""Store reproducible SimLab research runs."""

import sqlalchemy as sa
from alembic import op

revision = "v15d8b7e2c63"
down_revision = "u14b6a9d3f52"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table("simlab_runs"):
        op.create_table(
            "simlab_runs",
            sa.Column("run_id", sa.String(64), primary_key=True),
            sa.Column("created_at", sa.String(50), nullable=False),
            sa.Column("engine_version", sa.String(32), nullable=False),
            sa.Column("inputs", sa.JSON(), nullable=False),
            sa.Column("result", sa.JSON(), nullable=False),
        )


def downgrade() -> None:
    op.drop_table("simlab_runs")
