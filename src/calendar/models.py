from sqlalchemy import JSON, Column, DateTime, ForeignKey, Integer, String, Text

from src.utils.db import Base


class Connection(Base):
    __tablename__ = "calendar_integrations"
    user_id = Column(
        Integer, ForeignKey("user_table.id", ondelete="CASCADE"), primary_key=True
    )
    subject_hash = Column(String(64))
    refresh = Column(Text, nullable=False)
    access = Column(Text, nullable=False)
    expires = Column(DateTime, nullable=False)


class Pending(Base):
    __tablename__ = "calendar_oauth"
    user_id = Column(
        Integer, ForeignKey("user_table.id", ondelete="CASCADE"), primary_key=True
    )
    state = Column(String(64), unique=True, nullable=False)
    browser = Column(String(64), nullable=False)
    verifier = Column(Text, nullable=False)
    expires = Column(DateTime, nullable=False)


class Link(Base):
    __tablename__ = "calendar_events"
    session_id = Column(
        Integer, ForeignKey("task_sessions.id", ondelete="CASCADE"), primary_key=True
    )
    owner = Column(
        Integer,
        ForeignKey("calendar_integrations.user_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    event_id = Column(String(64), nullable=False, unique=True)
    etag = Column(String(255))


class TasksConnection(Base):
    __tablename__ = "google_tasks_integrations"
    user_id = Column(
        Integer, ForeignKey("user_table.id", ondelete="CASCADE"), primary_key=True
    )
    refresh = Column(Text, nullable=False)
    access = Column(Text, nullable=False)
    expires = Column(DateTime, nullable=False)


class Activity(Base):
    __tablename__ = "calendar_activities"
    id = Column(Integer, primary_key=True)
    owner = Column(
        Integer,
        ForeignKey("calendar_integrations.user_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    event_id = Column(String(64), unique=True, nullable=False)
    etag = Column(String(255), nullable=False)
    details = Column(JSON, nullable=False)
