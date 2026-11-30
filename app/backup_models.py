"""Owner-managed backup plans and durable, append-only run outcomes."""
from datetime import datetime
from sqlalchemy import String, Integer, BigInteger, JSON, Text, DateTime, UniqueConstraint
from sqlalchemy.orm import Mapped,mapped_column
from app.db import Base,now

class BackupPlan(Base):
    __tablename__='crm_backup_plans'
    id:Mapped[str]=mapped_column(String(40),primary_key=True)
    revision:Mapped[int]=mapped_column(Integer,default=1)
    settings:Mapped[dict]=mapped_column(JSON,default=dict)
    secrets_blob:Mapped[str|None]=mapped_column(Text,nullable=True)
    updated_by:Mapped[int|None]=mapped_column(BigInteger,nullable=True)
    updated_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)

class BackupRun(Base):
    __tablename__='crm_backup_runs'
    __table_args__=(UniqueConstraint('request_key',name='uq_backup_request'),)
    id:Mapped[str]=mapped_column(String(36),primary_key=True)
    request_key:Mapped[str]=mapped_column(String(140))
    kind:Mapped[str]=mapped_column(String(24))
    state:Mapped[str]=mapped_column(String(24),default='queued',index=True)
    plan_revision:Mapped[int]=mapped_column(Integer)
    plan_snapshot:Mapped[dict]=mapped_column(JSON,default=dict)
    created_by:Mapped[int|None]=mapped_column(BigInteger,nullable=True)
    created_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
    started_at:Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)
    finished_at:Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)
    lease_id:Mapped[str|None]=mapped_column(String(64),nullable=True)
    summary:Mapped[dict]=mapped_column(JSON,default=dict)
    error_code:Mapped[str|None]=mapped_column(String(80),nullable=True)
