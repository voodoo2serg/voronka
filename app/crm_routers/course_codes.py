from datetime import datetime
from typing import Literal
from uuid import UUID
from fastapi import APIRouter,Depends,HTTPException
from pydantic import Field,field_validator
from sqlalchemy import select
from app import crm_deps as deps,course_codes as service,secret_box
from app.db import Project
from app.crm_models import IntegrationInbox,Promo
from app.crm_service import project_access,audit

router=APIRouter()


class Delivery(deps.Body):
    connection_id:str=Field(min_length=1,max_length=36)
    title:str=Field(min_length=1,max_length=200)
    text:str=Field(min_length=1,max_length=12000)


def deliver(pid,bid,body,admin,queue):
    deps.staff_owner(admin)
    from app.course_code_delivery import prepare
    with deps.Session.begin() as db:
        result=prepare(db,admin,pid,bid,body,queue=queue)
        if queue:audit(db,admin,'course_codes.delivery_requested',project_id=pid,batch_id=bid,queued=result['queued'])
        return result


@router.post('/projects/{pid}/code-batches/{bid}/delivery-preview')
def preview_delivery(pid:str,bid:str,body:Delivery,admin=Depends(deps.crm_actor)):
    return deliver(pid,bid,body,admin,False)


@router.post('/projects/{pid}/code-batches/{bid}/send')
def send_delivery(pid:str,bid:str,body:Delivery,admin=Depends(deps.crm_actor)):
    return deliver(pid,bid,body,admin,True)


class Batch(deps.Body):
    request_id:str=Field(min_length=36,max_length=36)
    name:str=Field(min_length=2,max_length=150)
    revision_id:str=Field(min_length=1,max_length=36)
    publication_id:str=Field(min_length=1,max_length=36)
    mode:Literal['discount','course_access']
    count:int=Field(default=1,ge=1,le=200,strict=True)
    max_uses:int=Field(default=1,ge=1,le=1000,strict=True)
    percent:int=Field(default=10,ge=1,le=99,strict=True)
    expires_at:datetime
    access_days:int|None=Field(default=None,ge=1,le=3650,strict=True)
    profile_ids:list[str]=Field(default_factory=list,max_length=200)
    @field_validator('expires_at')
    @classmethod
    def aware(cls,value):
        if value.tzinfo is None:raise ValueError('Укажите часовой пояс срока действия')
        return value
    @field_validator('request_id')
    @classmethod
    def request_uuid(cls,value):return str(UUID(value))


@router.get('/projects/{pid}/code-batches')
def listing(pid:str,admin=Depends(deps.crm_actor)):
    deps.staff_owner(admin)
    with deps.Session() as db:
        project_access(db,admin,pid)
        rows=db.scalars(select(IntegrationInbox).where(IntegrationInbox.source=='course-code-batch',IntegrationInbox.payload['project_id'].as_string()==pid).order_by(IntegrationInbox.created_at.desc()).limit(100))
        return {'items':[{'id':r.id,'state':r.state,**{k:r.payload[k] for k in ['name','mode','count','expires_at']}} for r in rows]}


@router.post('/projects/{pid}/code-batches')
def create(pid:str,body:Batch,admin=Depends(deps.crm_actor)):
    deps.staff_owner(admin)
    with deps.Session.begin() as db:
        row=service.create(db,admin,pid,body)
        return {'id':row.id,'count':row.payload['count']}


@router.post('/projects/{pid}/code-batches/{bid}/export')
def export(pid:str,bid:str,admin=Depends(deps.crm_actor)):
    deps.staff_owner(admin)
    with deps.Session.begin() as db:
        project_access(db,admin,pid);batch=service.batch_for(db,pid,bid)
        items=[{'id':r.id,'code':secret_box.decrypt_mapping(r.payload['secret'])['code'],'email':r.payload['email'],'used':db.get(Promo,r.payload['promo_id']).reserved if r.payload['promo_id'] else r.payload['used'],'limit':r.payload['max_uses'],'state':r.state} for r in service.codes_for(db,bid)]
        audit(db,admin,'course_codes.exported',project_id=pid,batch_id=bid,count=len(items))
        return {'items':items,'expires_at':batch.payload['expires_at']}


@router.post('/projects/{pid}/code-batches/{bid}/revoke')
def revoke(pid:str,bid:str,admin=Depends(deps.crm_actor)):
    deps.staff_owner(admin)
    with deps.Session.begin() as db:
        project_access(db,admin,pid);db.scalar(select(Project).where(Project.id==pid).with_for_update());batch=service.batch_for(db,pid,bid);batch.state='revoked'
        for row in service.codes_for(db,bid):
            row.state='revoked'
            if row.payload['promo_id']:db.get(Promo,row.payload['promo_id']).active=False
        audit(db,admin,'course_codes.revoked',project_id=pid,batch_id=bid)
        return {'revoked':True,'existing_access_unchanged':True}
