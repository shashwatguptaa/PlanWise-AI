"""Baseline for fresh installs and existing task manager databases."""

import sqlalchemy as sa
from alembic import op

revision = "882584752e27"
down_revision = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("user_table"):
        op.create_table(
            "user_table",
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("name", sa.String(120), nullable=False),
            sa.Column("username", sa.String(64), nullable=False, unique=True),
            sa.Column("hash_password", sa.String(255), nullable=False),
            sa.Column("email", sa.String(254)),
        )
    if not inspector.has_table("user_tasks"):
        op.create_table(
            "user_tasks",
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("title", sa.String(255)),
            sa.Column("description", sa.String(255)),
            sa.Column("is_completed", sa.Boolean),
            sa.Column(
                "user_id",
                sa.Integer,
                sa.ForeignKey("user_table.id", ondelete="CASCADE"),
            ),
        )
    elif "user_id" not in {c["name"] for c in inspector.get_columns("user_tasks")}:
        raise RuntimeError(
            "Legacy tasks lack ownership. Assign user_id and a cascading user foreign key before upgrading."
        )


def downgrade():
    raise RuntimeError(
        "Baseline may contain pre-existing user data. Restore a backup instead."
    )
