"""Persist the deployment's Verify LM settings."""

from alembic import op
import sqlalchemy as sa

revision = "20261214_07"
down_revision = "20261212_06"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "verify_lm_settings",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("base_url", sa.Text, nullable=False),
        sa.Column("model", sa.String(256), nullable=False),
        sa.Column("auth_scheme", sa.String(32), nullable=False),
        sa.Column("api_key", sa.Text, nullable=False),
    )


def downgrade():
    op.drop_table("verify_lm_settings")
