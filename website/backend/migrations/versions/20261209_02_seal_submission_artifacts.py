"""Record immutable, tenant-scoped evidence objects."""

from alembic import op
import sqlalchemy as sa


revision = "20261209_02"
down_revision = "20261209_01"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "submission_artifacts",
        sa.Column("submission_id", sa.String(64), nullable=False),
        sa.Column("tenant", sa.String(128), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("manifest", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["submission_id"], ["evaluation_submissions.id"]),
        sa.PrimaryKeyConstraint("submission_id"),
    )


def downgrade():
    op.drop_table("submission_artifacts")
