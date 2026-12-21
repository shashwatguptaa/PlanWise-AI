from datetime import UTC, datetime

from sqlalchemy import JSON, Boolean, Column, DateTime, ForeignKey, Integer, String

from src.utils.db import Base


def utcnow():
    return datetime.now(UTC).replace(tzinfo=None)


class TaskModel(Base):
    __tablename__ = "user_tasks"
    id = Column(Integer, primary_key=True)
    title = Column(String(255), nullable=False)
    description = Column(String(255))
    is_completed = Column(Boolean, nullable=False, default=False)
    user_id = Column(
        Integer,
        ForeignKey("user_table.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    category = Column(String(64), nullable=False, default="general")
    priority = Column(String(12), nullable=False, default="medium")
    status = Column(String(16), nullable=False, default="pending")
    due_date = Column(DateTime, index=True)
    estimated_duration = Column(Integer)
    predicted_duration = Column(Integer)
    actual_duration = Column(Integer, nullable=False, default=0)
    remaining_duration = Column(Integer)
    parent_task_id = Column(Integer, ForeignKey("user_tasks.id", ondelete="SET NULL"))
    is_splittable = Column(Boolean, nullable=False, default=True)
    minimum_session_duration = Column(Integer, nullable=False, default=1)
    recurrence = Column(String(10))
    is_flexible = Column(Boolean, nullable=False, default=True)
    completion_percentage = Column(Integer, nullable=False, default=0)
    source = Column(String(20), nullable=False, default="manual")
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)
    completed_at = Column(DateTime)


class Dependency(Base):
    __tablename__ = "task_dependencies"
    task_id = Column(
        Integer, ForeignKey("user_tasks.id", ondelete="CASCADE"), primary_key=True
    )
    requires_id = Column(
        Integer, ForeignKey("user_tasks.id", ondelete="CASCADE"), primary_key=True
    )


class History(Base):
    __tablename__ = "task_history"
    id = Column(Integer, primary_key=True)
    task_id = Column(
        Integer,
        ForeignKey("user_tasks.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    action = Column(String(32), nullable=False)
    changes = Column(JSON, nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)
