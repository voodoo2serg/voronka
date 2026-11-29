"""Operator inbox: durable tickets/messages and independent per-staff read state."""
from datetime import datetime
from sqlalchemy import String,Integer,BigInteger,Text,JSON,DateTime,ForeignKey,UniqueConstraint
from sqlalchemy.orm import Mapped,mapped_column
from app.db import Base,now

class WorkTicket(Base):
    __tablename__='crm_inbox_tickets'
    id:Mapped[str]=mapped_column(String(36),primary_key=True)
    person_id:Mapped[str]=mapped_column(ForeignKey('crm_persons.id'),index=True)
    project_id:Mapped[str|None]=mapped_column(ForeignKey('projects.id'),nullable=True,index=True)
    contact_id:Mapped[str|None]=mapped_column(ForeignKey('contacts.id'),nullable=True)
    identity_id:Mapped[str|None]=mapped_column(ForeignKey('identities.id'),nullable=True)
    category:Mapped[str]=mapped_column(String(20))
    topic:Mapped[str]=mapped_column(String(240))
    subject:Mapped[str]=mapped_column(String(300))
    state:Mapped[str]=mapped_column(String(40),default='new',index=True)
    owner_id:Mapped[int|None]=mapped_column(ForeignKey('admins.telegram_id'),nullable=True)
    message_seq:Mapped[int]=mapped_column(Integer,default=0)
    revision:Mapped[int]=mapped_column(Integer,default=1)
    created_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
    last_activity_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now,index=True)

class TicketMessage(Base):
    __tablename__='crm_inbox_messages'
    __table_args__=(UniqueConstraint('ticket_id','sequence'),)
    id:Mapped[str]=mapped_column(String(36),primary_key=True)
    ticket_id:Mapped[str]=mapped_column(ForeignKey('crm_inbox_tickets.id'),index=True)
    source_key:Mapped[str]=mapped_column(String(240),unique=True)
    source_type:Mapped[str]=mapped_column(String(30))
    source_id:Mapped[str]=mapped_column(String(80))
    sequence:Mapped[int]=mapped_column(Integer)
    direction:Mapped[str]=mapped_column(String(20))
    channel:Mapped[str]=mapped_column(String(30))
    body:Mapped[str]=mapped_column(Text)
    delivery:Mapped[str]=mapped_column(String(30),default='recorded')
    payload:Mapped[dict]=mapped_column(JSON,default=dict)
    occurred_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
    created_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)

class TicketRead(Base):
    __tablename__='crm_inbox_reads'
    ticket_id:Mapped[str]=mapped_column(ForeignKey('crm_inbox_tickets.id'),primary_key=True)
    staff_id:Mapped[int]=mapped_column(ForeignKey('admins.telegram_id'),primary_key=True)
    sequence:Mapped[int]=mapped_column(Integer,default=0)

class TicketPreference(Base):
    __tablename__='crm_inbox_preferences'
    staff_id:Mapped[int]=mapped_column(ForeignKey('admins.telegram_id'),primary_key=True)
    revision:Mapped[int]=mapped_column(Integer,default=1)
    value:Mapped[dict]=mapped_column(JSON,default=dict)

class TicketConfiguration(Base):
    __tablename__='crm_inbox_configuration'
    id:Mapped[str]=mapped_column(String(40),primary_key=True)
    revision:Mapped[int]=mapped_column(Integer,default=1)
    value:Mapped[dict]=mapped_column(JSON,default=dict)

class TicketCommand(Base):
    __tablename__='crm_inbox_commands'
    __table_args__=(UniqueConstraint('ticket_id','request_key'),)
    id:Mapped[str]=mapped_column(String(36),primary_key=True)
    ticket_id:Mapped[str]=mapped_column(ForeignKey('crm_inbox_tickets.id'))
    request_key:Mapped[str]=mapped_column(String(100))
    actor_id:Mapped[int]=mapped_column(ForeignKey('admins.telegram_id'))
    kind:Mapped[str]=mapped_column(String(30))
    payload_hash:Mapped[str]=mapped_column(String(64))
    result:Mapped[dict]=mapped_column(JSON,default=dict)
    created_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
