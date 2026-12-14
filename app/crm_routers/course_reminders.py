"""Prepare dated native campaigns; launch and delivery stay in the existing pipeline."""
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo
import hashlib,json
from typing import Literal
from fastapi import APIRouter,Depends,HTTPException
from pydantic import Field
from sqlalchemy import select
from app import crm_deps as deps
from app.db import Project,Connection,Admin,now
from app.crm_models import Campaign,IntegrationInbox
from app.crm_service import project_access,get_profile,available_identity,audit,uid
from app.communication_templates import render
from app.crm_routers.course_calendar import bridge

router=APIRouter()
OFFSETS={'day':-1440,'two_hours':-120,'quarter_hour':-15,'after':30}


class Step(deps.Body):
    kind:Literal['day','two_hours','quarter_hour','after']
    title:str=Field(min_length=1,max_length=200)
    text:str=Field(min_length=1,max_length=12000)


class Plan(deps.Body):
    request_id:str=Field(min_length=36,max_length=36)
    session_id:str=Field(min_length=36,max_length=36)
    revision:int=Field(ge=1)
    connection_id:str=Field(min_length=1,max_length=36)
    profile_ids:list[str]=Field(min_length=1,max_length=500)
    steps:list[Step]=Field(min_length=1,max_length=4)


@router.post('/projects/{pid}/courses/{cid}/reminders')
def prepare(pid:str,cid:str,body:Plan,admin=Depends(deps.crm_actor)):
    value=bridge(admin,pid,cid,'list')
    session=next((v for v in value['items'] if v['id']==body.session_id),None)
    if not session or session['state']!='scheduled' or session['revision']!=body.revision:raise HTTPException(409,'Занятие перенесено или отменено. Обновите расписание.')
    if len({s.kind for s in body.steps})!=len(body.steps):raise HTTPException(422,'Выберите каждый срок один раз')
    for step in body.steps:
        if '\n' in step.title or '\r' in step.title:raise HTTPException(422,'Тема вводится одной строкой')
        try:render(step.text);render(step.title)
        except ValueError as exc:raise HTTPException(422,str(exc)) from exc
    digest=hashlib.sha256(json.dumps(body.model_dump(),sort_keys=True).encode()).hexdigest()
    request_key=f'{pid}:{body.request_id}'
    with deps.Session.begin() as db:
        project_access(db,admin,pid);db.scalar(select(Project).where(Project.id==pid).with_for_update())
        prior=db.scalar(select(IntegrationInbox).where(IntegrationInbox.source=='course-reminders',IntegrationInbox.event_key==request_key))
        if prior:
            if prior.payload['digest']!=digest:raise HTTPException(409,'Запрос уже использован для другого плана')
            return prior.payload['result']
        connection=db.get(Connection,body.connection_id)
        if not connection or not connection.active or connection.project_id!=pid or admin.role!='owner' and connection.id not in admin.connection_ids:
            raise HTTPException(404,'Подключение недоступно')
        ids=list(dict.fromkeys(body.profile_ids));recipients=[]
        for profile_id in ids:
            profile=get_profile(db,admin,profile_id)
            if profile.project_id!=pid:raise HTTPException(404,'Клиент другого проекта')
            identity,reason=available_identity(db,profile,connection.id)
            recipients.append({'profile_id':profile.id,'eligible':identity is not None,'reason':reason})
        items=[]
        for step in body.steps:
            key=f'{body.session_id}:{body.revision}:{body.connection_id}:{step.kind}'
            previous=db.scalar(select(Campaign).where(Campaign.project_id==pid,Campaign.state!='cancelled',Campaign.report['preparation']['session_guard']['key'].as_string()==key))
            if previous:
                if previous.title!=step.title or previous.text!=step.text or sorted(previous.profile_ids)!=sorted(ids):
                    raise HTTPException(409,'Для этого срока уже есть другой план. Откройте прежнюю кампанию или сначала остановите её.')
                items.append({'kind':step.kind,'campaign_id':previous.id,'state':previous.state,'existing':True});continue
            anchor=datetime.fromisoformat(session['ends_at'] if step.kind=='after' else session['starts_at'])
            due=anchor+timedelta(minutes=OFFSETS[step.kind])
            if due<=now():items.append({'kind':step.kind,'state':'past','campaign_id':None});continue
            preparation={'course':cid,'event_name':session['title'],'scheduled_at':due.isoformat(),
                'session_guard':{'key':key,'session_id':body.session_id,'revision':body.revision,'course_id':cid,'project_id':pid,'actor_id':admin.telegram_id}}
            campaign=Campaign(id=uid(),project_id=pid,connection_id=connection.id,title=step.title,text=step.text,profile_ids=ids,
                report={'preparation':preparation,'recipients':recipients,'asset_blocker':None})
            db.add(campaign);db.flush();items.append({'kind':step.kind,'campaign_id':campaign.id,'state':'draft','scheduled_at':due.isoformat()})
        result={'items':items,'launched':False}
        db.add(IntegrationInbox(id=uid(),source='course-reminders',event_key=request_key,kind='reminders.prepared',payload={'digest':digest,'result':result},state='applied'))
        audit(db,admin,'course.reminders_prepared',session_id=body.session_id,revision=body.revision)
        return result


def check_guard(db,guard):
    """Called immediately before the sender, never treating a failed lookup as approval."""
    try:
        if not isinstance(guard,dict):return False
        admin=db.get(Admin,guard['actor_id'])
        if not admin or not admin.active:return False
        value=bridge(admin,guard['project_id'],guard['course_id'],'list')
        row=next((v for v in value['items'] if v['id']==guard['session_id']),None)
        return bool(row and row['revision']==guard['revision'] and row['state']=='scheduled')
    except HTTPException as exc:
        if exc.status_code in {403,404}:return False
        return None
    except (KeyError,TypeError):return False
