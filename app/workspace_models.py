"""Personal presentation settings; never a source of permissions or business data."""
from datetime import datetime
from sqlalchemy import BigInteger, ForeignKey, Integer, JSON, String, DateTime
from sqlalchemy.orm import Mapped, mapped_column
from app.db import Base


class WorkspacePreference(Base):
    __tablename__ = 'crm_workspace_preferences'
    staff_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('admins.telegram_id'), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    value: Mapped[dict] = mapped_column(JSON, default=dict)


class LearnerRead(Base):
    __tablename__ = 'crm_learner_reads'
    issuer: Mapped[str] = mapped_column(String(500), primary_key=True)
    subject: Mapped[str] = mapped_column(String(36), primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    message_id: Mapped[str] = mapped_column(String(36))
