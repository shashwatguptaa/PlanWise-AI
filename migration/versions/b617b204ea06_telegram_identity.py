"""Keep Telegram sign-in independent of removable bot preferences."""

import sqlalchemy as sa
from alembic import op

revision = "b617b204ea06"
down_revision = "901baf437ec1"


def upgrade():
    op.add_column("user_table", sa.Column("telegram_identity", sa.String(64)))
    op.create_index(
        "ix_user_table_telegram_identity",
        "user_table",
        ["telegram_identity"],
        unique=True,
    )


def downgrade():
    op.drop_index("ix_user_table_telegram_identity", table_name="user_table")
    op.drop_column("user_table", "telegram_identity")
