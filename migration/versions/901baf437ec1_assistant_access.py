"""Account-level assistant trial and owner approval, independent of email."""

import sqlalchemy as sa
from alembic import op

revision = "901baf437ec1"
down_revision = "4c582b14de50"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "user_table",
        sa.Column(
            "assistant_approved",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "user_table",
        sa.Column("assistant_used", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade():
    op.drop_column("user_table", "assistant_used")
    op.drop_column("user_table", "assistant_approved")
