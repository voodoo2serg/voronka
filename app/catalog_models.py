"""Additive service catalogue. Published documents and order terms are append-only."""
from sqlalchemy import String, Integer, BigInteger, JSON, ForeignKey, DateTime, UniqueConstraint, Text
from sqlalchemy.orm import Mapped, mapped_column
from datetime import datetime
from app.db import Base, now


class CatalogRevision(Base):
    __tablename__ = "crm_catalog_revisions"
    __table_args__ = (UniqueConstraint("product_id", "version"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    product_id: Mapped[str] = mapped_column(ForeignKey("crm_products.id"), index=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    payload: Mapped[dict] = mapped_column(JSON)
    sha256: Mapped[str] = mapped_column(String(64))
    actor_id: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class CatalogPublication(Base):
    __tablename__ = "crm_catalog_publications"
    __table_args__ = (UniqueConstraint("project_id", "version"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    payload: Mapped[dict] = mapped_column(JSON)
    sha256: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(30), default="pending")
    actor_id: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CatalogPaymentLink(Base):
    __tablename__ = "crm_catalog_payment_links"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    revision_id: Mapped[str] = mapped_column(ForeignKey("crm_catalog_revisions.id"))
    publication_id: Mapped[str] = mapped_column(ForeignKey("crm_catalog_publications.id"))
    order_id: Mapped[str | None] = mapped_column(ForeignKey("crm_orders.id"), nullable=True)
    recipient_email: Mapped[str] = mapped_column(String(250), default="")
    campaign_id: Mapped[str] = mapped_column(String(100), default="")
    part_index: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class CatalogAcceptance(Base):
    __tablename__ = "crm_catalog_acceptances"
    __table_args__ = (UniqueConstraint("order_id", "request_key"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("crm_orders.id"))
    request_key: Mapped[str] = mapped_column(String(100))
    publication_id: Mapped[str] = mapped_column(ForeignKey("crm_catalog_publications.id"))
    revision_id: Mapped[str] = mapped_column(ForeignKey("crm_catalog_revisions.id"))
    evidence: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class CatalogAction(Base):
    __tablename__ = "crm_catalog_actions"
    __table_args__ = (UniqueConstraint("order_id", "request_key"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("crm_orders.id"), index=True)
    kind: Mapped[str] = mapped_column(String(30))
    request_key: Mapped[str] = mapped_column(String(100))
    payload: Mapped[dict] = mapped_column(JSON)
    state: Mapped[str] = mapped_column(String(30), default="prepared")
    connection_id: Mapped[str | None] = mapped_column(ForeignKey("crm_connection_vault.id"), nullable=True)
    next_poll_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    poll_attempts: Mapped[int] = mapped_column(Integer, default=0)
    poll_error: Mapped[str] = mapped_column(String(120), default="")

    external_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    actor_id: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
