from sqlalchemy import JSON, Boolean, Column, DateTime, ForeignKey, Integer, String

from src.utils.db import Base


class Account(Base):
    __tablename__ = "telegram_accounts"
    owner = Column(
        Integer, ForeignKey("user_table.id", ondelete="CASCADE"), primary_key=True
    )
    bot = Column(String(32), nullable=False)
    chat = Column(String(32), unique=True)
    code = Column(String(64), unique=True)
    expires = Column(DateTime)
    conversation = Column(Integer, ForeignKey("conversations.id", ondelete="SET NULL"))
    enabled = Column(Boolean, default=True, nullable=False)
    options = Column(JSON, default=dict, nullable=False)
    linked = Column(DateTime)


class Alert(Base):
    __tablename__ = "telegram_alerts"
    id = Column(Integer, primary_key=True)
    owner = Column(
        Integer,
        ForeignKey("telegram_accounts.owner", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    session_id = Column(
        Integer, ForeignKey("task_sessions.id", ondelete="CASCADE"), index=True
    )
    key = Column(String(48), unique=True, nullable=False)
    fingerprint = Column(String(64), unique=True, nullable=False)
    due = Column(DateTime, nullable=False, index=True)
    status = Column(String(18), default="pending", nullable=False)
    payload = Column(JSON, nullable=False)


class Cursor(Base):
    __tablename__ = "telegram_cursor"
    bot = Column(String(32), primary_key=True)
    position = Column(Integer, nullable=False)
    checked = Column(DateTime)
