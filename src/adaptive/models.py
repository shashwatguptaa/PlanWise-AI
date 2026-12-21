from sqlalchemy import JSON, Column, DateTime, ForeignKey, Integer, String

from src.task.models import utcnow
from src.utils.db import Base


def owner_id():
    return Column(
        Integer,
        ForeignKey("user_table.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )


class ExceptionWindow(Base):
    __tablename__ = "availability_exceptions"
    id = Column(Integer, primary_key=True)
    owner = owner_id()
    start = Column(DateTime, nullable=False)
    end = Column(DateTime, nullable=False)
    label = Column(String(120), nullable=False)


class Revision(Base):
    __tablename__ = "schedule_revisions"
    id = Column(Integer, primary_key=True)
    owner = owner_id()
    state = Column(String(24), nullable=False, default="draft")
    created = Column(DateTime, nullable=False, default=utcnow)
    details = Column(JSON, nullable=False)


class Monitor(Base):
    __tablename__ = "schedule_monitors"
    owner = Column(
        Integer, ForeignKey("user_table.id", ondelete="CASCADE"), primary_key=True
    )
    checked = Column(DateTime)
    findings = Column(JSON)


class Notice(Base):
    __tablename__ = "whatsapp_notices"
    id = Column(Integer, primary_key=True)
    owner = owner_id()
    session_id = Column(
        Integer, ForeignKey("task_sessions.id", ondelete="CASCADE"), index=True
    )
    fingerprint = Column(String(64), unique=True, nullable=False)
    due = Column(DateTime, index=True, nullable=False)
    status = Column(String(20), default="pending", nullable=False)
    payload = Column(JSON, nullable=False)
    attempts = Column(Integer, default=0, nullable=False)
