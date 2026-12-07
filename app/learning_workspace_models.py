"""Editable course workspace and immutable publications; originals remain in Signal."""
from datetime import datetime
from sqlalchemy import DateTime,ForeignKey,Integer,JSON,String,UniqueConstraint
from sqlalchemy.orm import Mapped,mapped_column
from app.db import Base,now


class CourseWorkspace(Base):
    __tablename__='crm_course_workspaces'
    __table_args__=(UniqueConstraint('project_id','course_id',name='uq_course_workspace'),)
    id:Mapped[str]=mapped_column(String(36),primary_key=True)
    project_id:Mapped[str]=mapped_column(ForeignKey('projects.id'),index=True)
    course_id:Mapped[str]=mapped_column(String(200))
    revision:Mapped[int]=mapped_column(Integer,default=1)
    draft:Mapped[dict]=mapped_column(JSON,default=dict)
    published_id:Mapped[str|None]=mapped_column(String(36),nullable=True)
    updated_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)


class CoursePublication(Base):
    __tablename__='crm_course_publications'
    __table_args__=(UniqueConstraint('workspace_id','revision',name='uq_course_publication'),)
    id:Mapped[str]=mapped_column(String(36),primary_key=True)
    workspace_id:Mapped[str]=mapped_column(ForeignKey('crm_course_workspaces.id'),index=True)
    revision:Mapped[int]=mapped_column(Integer)
    schema_version:Mapped[str]=mapped_column(String(40),default='course-workspace/1')
    content:Mapped[dict]=mapped_column(JSON)
    sha256:Mapped[str]=mapped_column(String(64))
    actor_id:Mapped[int]=mapped_column(ForeignKey('admins.telegram_id'))
    created_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
