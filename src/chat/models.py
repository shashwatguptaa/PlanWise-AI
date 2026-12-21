from sqlalchemy import JSON, Column, DateTime, ForeignKey, Integer, Text

from src.task.models import utcnow
from src.utils.db import Base


class Conversation(Base):
    __tablename__ = "conversations"
    id = Column(Integer, primary_key=True)
    owner = Column(
        Integer,
        ForeignKey("user_table.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    pending = Column(JSON)
    memory = Column(JSON)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class Turn(Base):
    __tablename__ = "chat_turns"
    id = Column(Integer, primary_key=True)
    conversation_id = Column(
        Integer,
        ForeignKey("conversations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    message = Column(Text, nullable=False)
    reply = Column(Text, nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)
