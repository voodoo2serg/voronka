"""Receipts commit atomically with native drafts. No delivery objects are created."""

from sqlalchemy import JSON, Column, Float, String

from app.db import Base


class HubBuilderNonce(Base):
    __tablename__ = "hub_builder_nonces"
    nonce = Column(String(36), primary_key=True)
    created = Column(Float, nullable=False)


class HubBuilderReceipt(Base):
    __tablename__ = "hub_builder_receipts"
    operation_key = Column(String(100), primary_key=True)
    workspace = Column(String(100), nullable=False, index=True)
    scope = Column(String(100), nullable=False)
    actor = Column(String(150), nullable=False)
    plan_hash = Column(String(64), nullable=False)
    payload_hash = Column(String(64), nullable=False)
    resource_id = Column(String(36), nullable=False, index=True)
    objects = Column(JSON, nullable=False)
    fingerprint = Column(String(64), nullable=False)
    state = Column(String(30), nullable=False)
    created = Column(Float, nullable=False)


def protected_resource(db, resource_id):
    from sqlalchemy import inspect, select

    if not inspect(db.connection()).has_table(HubBuilderReceipt.__tablename__):
        return False
    return bool(
        db.scalar(
            select(HubBuilderReceipt.operation_key).where(
                HubBuilderReceipt.resource_id == resource_id
            )
        )
    )
