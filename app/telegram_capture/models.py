from datetime import datetime
from sqlalchemy import String, Integer, BigInteger, Boolean, DateTime, JSON, ForeignKey, UniqueConstraint, Text
from sqlalchemy.orm import Mapped, mapped_column
from app.db import Base, now


class Bot(Base):
    __tablename__ = 'crm_capture_bots'
    connection_id: Mapped[str] = mapped_column(ForeignKey('connections.id'), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    revision: Mapped[int] = mapped_column(Integer, default=1)


class ProjectBot(Base):
    __tablename__ = 'crm_capture_project_bots'
    connection_id: Mapped[str] = mapped_column(ForeignKey('connections.id'), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey('projects.id'), primary_key=True)


class Binding(Base):
    __tablename__ = 'crm_capture_bindings'
    __table_args__ = (UniqueConstraint('connection_id', 'telegram_id'), UniqueConstraint('connection_id', 'staff_id'))
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    connection_id: Mapped[str] = mapped_column(ForeignKey('connections.id'))
    staff_id: Mapped[int] = mapped_column(ForeignKey('admins.telegram_id'))
    telegram_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    work_mode: Mapped[bool] = mapped_column(Boolean, default=True)
    project_id: Mapped[str | None] = mapped_column(ForeignKey('projects.id'), nullable=True)
    context: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class LinkChallenge(Base):
    __tablename__ = 'crm_capture_link_challenges'
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    binding_id: Mapped[str] = mapped_column(ForeignKey('crm_capture_bindings.id'))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Batch(Base):
    __tablename__ = 'crm_capture_batches'
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    binding_id: Mapped[str] = mapped_column(ForeignKey('crm_capture_bindings.id'))
    source_key: Mapped[str] = mapped_column(String(240), unique=True)
    person_id: Mapped[str | None] = mapped_column(ForeignKey('crm_persons.id'), nullable=True)
    project_id: Mapped[str | None] = mapped_column(ForeignKey('projects.id'), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Item(Base):
    __tablename__ = 'crm_capture_items'
    __table_args__ = (UniqueConstraint('connection_id', 'update_id'),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    connection_id: Mapped[str] = mapped_column(ForeignKey('connections.id'), index=True)
    binding_id: Mapped[str] = mapped_column(ForeignKey('crm_capture_bindings.id'))
    staff_id: Mapped[int] = mapped_column(ForeignKey('admins.telegram_id'), index=True)
    update_id: Mapped[str] = mapped_column(String(100))
    batch_id: Mapped[str | None] = mapped_column(ForeignKey('crm_capture_batches.id'), nullable=True)
    raw: Mapped[dict] = mapped_column(JSON)
    normalized: Mapped[dict] = mapped_column(JSON, default=dict)
    project_id: Mapped[str | None] = mapped_column(ForeignKey('projects.id'), nullable=True, index=True)
    person_id: Mapped[str | None] = mapped_column(ForeignKey('crm_persons.id'), nullable=True)
    ticket_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    activity_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    direction: Mapped[str] = mapped_column(String(20), default='inbound')
    state: Mapped[str] = mapped_column(String(30), default='received', index=True)
    error: Mapped[str] = mapped_column(String(80), default='')
    revision: Mapped[int] = mapped_column(Integer, default=1)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    media_pending: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Receipt(Base):
    """Deduplicate staff commands/callbacks independently of customer Inbox."""
    __tablename__ = 'crm_capture_receipts'
    id: Mapped[str] = mapped_column(String(240), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Command(Base):
    __tablename__ = 'crm_capture_commands'
    __table_args__ = (UniqueConstraint('item_id', 'request_key'),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    item_id: Mapped[str] = mapped_column(ForeignKey('crm_capture_items.id'))
    actor_id: Mapped[int] = mapped_column(ForeignKey('admins.telegram_id'))
    request_key: Mapped[str] = mapped_column(String(100))
    payload_hash: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict] = mapped_column(JSON)
