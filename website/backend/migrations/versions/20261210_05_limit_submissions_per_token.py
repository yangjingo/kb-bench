"""Track the lifetime submission quota for each API token digest."""

from alembic import op
import sqlalchemy as sa

revision = "20261210_05"
down_revision = "20261210_04"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "submission_token_usage",
        sa.Column("token_digest", sa.String(64), primary_key=True),
        sa.Column("used", sa.Integer(), nullable=False),
        sa.CheckConstraint("used BETWEEN 0 AND 10", name="ck_submission_token_usage_limit"),
    )


def downgrade():
    op.drop_table("submission_token_usage")
