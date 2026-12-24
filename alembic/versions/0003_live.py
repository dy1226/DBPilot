"""Persist sanitized DBPilot observations and reports."""

import sqlalchemy as sa

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "diagnosis_runs",
        sa.Column("run_id", sa.String(40), primary_key=True),
        sa.Column("owner_id", sa.String(64), index=True, nullable=False),
        sa.Column("target_id", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("report", sa.Text(), nullable=False),
        sa.Column("citations", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "observations",
        sa.Column(
            "run_id", sa.String(40), sa.ForeignKey("diagnosis_runs.run_id"), primary_key=True
        ),
        sa.Column("tool", sa.String(64), primary_key=True),
        sa.Column("payload", sa.Text(), nullable=False),
    )


def downgrade():
    op.drop_table("observations")
    op.drop_table("diagnosis_runs")
