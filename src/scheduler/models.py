from sqlalchemy import JSON, Column, DateTime, ForeignKey, Integer, String

from src.utils.db import Base


class Proposal(Base):
    __tablename__ = "schedule_proposals"
    id = Column(Integer, primary_key=True)
    user_id = Column(
        Integer,
        ForeignKey("user_table.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    state = Column(String(16), nullable=False, default="draft")
    created_at = Column(DateTime, nullable=False)
    inputs = Column(JSON, nullable=False)
    fingerprint = Column(String(64), nullable=False)
    plan = Column(JSON, nullable=False)
