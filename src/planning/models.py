from sqlalchemy import JSON, Boolean, Column, DateTime, ForeignKey, Integer, String

from src.utils.db import Base


class Preferences(Base):
    __tablename__ = "user_preferences"
    user_id = Column(
        Integer, ForeignKey("user_table.id", ondelete="CASCADE"), primary_key=True
    )
    settings = Column(JSON, nullable=False)


class WorkSession(Base):
    __tablename__ = "task_sessions"
    id = Column(Integer, primary_key=True)
    task_id = Column(
        Integer,
        ForeignKey("user_tasks.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    start = Column(DateTime, nullable=False, index=True)
    end = Column(DateTime, nullable=False)
    status = Column(String(16), nullable=False, default="scheduled")
    locked = Column(Boolean, nullable=False, server_default="0")
    running_since = Column(DateTime)
    worked_seconds = Column(Integer, nullable=False, default=0)
    finished_at = Column(DateTime)
    events = Column(JSON, nullable=False, default=list)
