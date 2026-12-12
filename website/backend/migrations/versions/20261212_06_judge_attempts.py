"""Checkpoint online judge attempts independently of final assessments."""

from alembic import op
import sqlalchemy as sa

revision = "20261212_06"
down_revision = "20261210_05"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "judge_attempts",
        sa.Column("job_id", sa.String(68), sa.ForeignKey("evaluation_jobs.id"), primary_key=True),
        sa.Column("task_id", sa.String(128), primary_key=True),
        sa.Column("repeat_index", sa.Integer(), primary_key=True),
        sa.Column("attempt", sa.Integer(), primary_key=True),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("judge_attempts")
