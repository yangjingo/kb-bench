"""Support keyset pagination using the public task identity on legacy imports."""

from alembic import op
import sqlalchemy as sa

revision = "20261227_08"
down_revision = "20261214_07"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index("ix_dataset_tasks_public_cursor", "dataset_tasks", [
        "dataset_id", sa.text("json_extract(public, '$.status')"), sa.text("json_extract(public, '$.id')"),
    ])


def downgrade():
    op.drop_index("ix_dataset_tasks_public_cursor", table_name="dataset_tasks")
