from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String

from src.utils.db import Base


class UserModel(Base):
    __tablename__ = "user_table"
    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False)
    username = Column(String(64), nullable=False, unique=True)
    hash_password = Column(String(255), nullable=False)
    telegram_identity = Column(String(64), unique=True, index=True)
    email = Column(String(254), unique=True)
    verified = Column(Boolean, nullable=False, default=False)
    assistant_approved = Column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    assistant_used = Column(Integer, nullable=False, default=0, server_default="0")
    token_version = Column(Integer, nullable=False, default=0)


class Credential(Base):
    __tablename__ = "credentials"
    digest = Column(String(64), primary_key=True)
    user_id = Column(
        Integer,
        ForeignKey("user_table.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    purpose = Column(String(12), nullable=False)
    expires = Column(DateTime, nullable=False)
