"""Bind Calendar reconnects to the same Google account."""

import sqlalchemy as sa
from alembic import op

revision = "c840ea250f10"
down_revision = "b617b204ea06"


def upgrade():
    op.add_column("calendar_integrations", sa.Column("subject_hash", sa.String(64)))


def downgrade():
    op.drop_column("calendar_integrations", "subject_hash")
