from sqlalchemy import JSON, Column, DateTime, ForeignKey, Integer, String

from src.task.models import utcnow
from src.utils.db import Base


class Goal(Base):
    __tablename__ = "goals"
    id = Column(Integer, primary_key=True)
    owner = Column(
        Integer,
        ForeignKey("user_table.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    title = Column(String(255), nullable=False)
    due = Column(DateTime, nullable=False)
    created = Column(DateTime, default=utcnow, nullable=False)


class Milestone(Base):
    __tablename__ = "goal_milestones"
    goal_id = Column(
        Integer, ForeignKey("goals.id", ondelete="CASCADE"), primary_key=True
    )
    position = Column(Integer, primary_key=True)
    task_id = Column(
        Integer,
        ForeignKey("user_tasks.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    objectives = Column(JSON)
    outcome = Column(String(500), nullable=False)
