"""phase1

Revision ID: a3ec3a2c1400
Revises: 882584752e27
Create Date: 2026-12-18 14:45:23.813298

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a3ec3a2c1400"
down_revision: str | Sequence[str] | None = "882584752e27"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    conn = op.get_bind()
    if conn.execute(
        sa.text(
            "SELECT 1 FROM user_tasks t LEFT JOIN user_table u ON u.id=t.user_id WHERE u.id IS NULL OR t.title IS NULL LIMIT 1"
        )
    ).first():
        raise RuntimeError("Resolve ownerless or untitled tasks before migration.")
    if conn.execute(
        sa.text(
            "SELECT LOWER(email) FROM user_table WHERE email IS NOT NULL GROUP BY LOWER(email) HAVING COUNT(*)>1"
        )
    ).first():
        raise RuntimeError("Resolve duplicate email addresses before migration.")
    op.execute("UPDATE user_table SET email=LOWER(email)")
    op.execute("UPDATE user_tasks SET is_completed=0 WHERE is_completed IS NULL")
    op.create_table(
        "credentials",
        sa.Column("digest", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("purpose", sa.String(length=12), nullable=False),
        sa.Column("expires", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["user_table.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("digest"),
    )
    with op.batch_alter_table("credentials", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_credentials_user_id"), ["user_id"], unique=False
        )

    op.create_table(
        "task_dependencies",
        sa.Column("task_id", sa.Integer(), nullable=False),
        sa.Column("requires_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["requires_id"], ["user_tasks.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["task_id"], ["user_tasks.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("task_id", "requires_id"),
    )
    op.create_table(
        "task_history",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("task_id", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("changes", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["task_id"], ["user_tasks.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("task_history", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_task_history_task_id"), ["task_id"], unique=False
        )

    with op.batch_alter_table("user_table", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("verified", sa.Boolean(), server_default="0", nullable=False)
        )
        batch_op.add_column(
            sa.Column("token_version", sa.Integer(), server_default="0", nullable=False)
        )
        batch_op.create_unique_constraint("uq_user_email", ["email"])

    with op.batch_alter_table("user_tasks", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "category",
                sa.String(length=64),
                server_default="general",
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "priority",
                sa.String(length=12),
                server_default="medium",
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "status", sa.String(length=16), server_default="pending", nullable=False
            )
        )
        batch_op.add_column(sa.Column("due_date", sa.DateTime(), nullable=True))
        batch_op.add_column(
            sa.Column("estimated_duration", sa.Integer(), nullable=True)
        )
        batch_op.add_column(
            sa.Column("predicted_duration", sa.Integer(), nullable=True)
        )
        batch_op.add_column(
            sa.Column(
                "actual_duration", sa.Integer(), server_default="0", nullable=False
            )
        )
        batch_op.add_column(
            sa.Column("remaining_duration", sa.Integer(), nullable=True)
        )
        batch_op.add_column(sa.Column("parent_task_id", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column("is_splittable", sa.Boolean(), server_default="1", nullable=False)
        )
        batch_op.add_column(
            sa.Column(
                "minimum_session_duration",
                sa.Integer(),
                server_default="1",
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column("recurrence", sa.String(length=10), nullable=True)
        )
        batch_op.add_column(
            sa.Column("is_flexible", sa.Boolean(), server_default="1", nullable=False)
        )
        batch_op.add_column(
            sa.Column(
                "completion_percentage",
                sa.Integer(),
                server_default="0",
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "source", sa.String(length=20), server_default="manual", nullable=False
            )
        )
        batch_op.add_column(sa.Column("created_at", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("updated_at", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("completed_at", sa.DateTime(), nullable=True))
        batch_op.alter_column(
            "title", existing_type=sa.VARCHAR(length=255), nullable=False
        )
        batch_op.alter_column(
            "is_completed", existing_type=sa.BOOLEAN(), nullable=False
        )
        batch_op.alter_column("user_id", existing_type=sa.INTEGER(), nullable=False)
        batch_op.create_index(
            batch_op.f("ix_user_tasks_due_date"), ["due_date"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_user_tasks_user_id"), ["user_id"], unique=False
        )
        batch_op.create_foreign_key(
            "fk_parent_task",
            "user_tasks",
            ["parent_task_id"],
            ["id"],
            ondelete="SET NULL",
        )

    op.execute(
        "UPDATE user_tasks SET status='completed', completion_percentage=100, remaining_duration=0 WHERE is_completed=1"
    )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("user_tasks", schema=None) as batch_op:
        batch_op.drop_constraint("fk_parent_task", type_="foreignkey")
        batch_op.drop_index(batch_op.f("ix_user_tasks_user_id"))
        batch_op.drop_index(batch_op.f("ix_user_tasks_due_date"))
        batch_op.alter_column("user_id", existing_type=sa.INTEGER(), nullable=True)
        batch_op.alter_column("is_completed", existing_type=sa.BOOLEAN(), nullable=True)
        batch_op.alter_column(
            "title", existing_type=sa.VARCHAR(length=255), nullable=True
        )
        batch_op.drop_column("completed_at")
        batch_op.drop_column("updated_at")
        batch_op.drop_column("created_at")
        batch_op.drop_column("source")
        batch_op.drop_column("completion_percentage")
        batch_op.drop_column("is_flexible")
        batch_op.drop_column("recurrence")
        batch_op.drop_column("minimum_session_duration")
        batch_op.drop_column("is_splittable")
        batch_op.drop_column("parent_task_id")
        batch_op.drop_column("remaining_duration")
        batch_op.drop_column("actual_duration")
        batch_op.drop_column("predicted_duration")
        batch_op.drop_column("estimated_duration")
        batch_op.drop_column("due_date")
        batch_op.drop_column("status")
        batch_op.drop_column("priority")
        batch_op.drop_column("category")

    with op.batch_alter_table("user_table", schema=None) as batch_op:
        batch_op.drop_constraint("uq_user_email", type_="unique")
        batch_op.drop_column("token_version")
        batch_op.drop_column("verified")

    with op.batch_alter_table("task_history", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_task_history_task_id"))

    op.drop_table("task_history")
    op.drop_table("task_dependencies")
    with op.batch_alter_table("credentials", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_credentials_user_id"))

    op.drop_table("credentials")
