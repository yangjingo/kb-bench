"""Record actual queue start and completion times for operational reporting."""

from alembic import op
import sqlalchemy as sa


revision = "20261210_03"
down_revision = "20261209_02"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "evaluation_job_timings",
        sa.Column("job_id", sa.String(68), sa.ForeignKey("evaluation_jobs.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("first_claimed_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
    )
    op.create_index(op.f("ix_evaluation_job_timings_first_claimed_at"), "evaluation_job_timings", ["first_claimed_at"])


def downgrade():
    op.drop_index(op.f("ix_evaluation_job_timings_first_claimed_at"), table_name="evaluation_job_timings")
    op.drop_table("evaluation_job_timings")
