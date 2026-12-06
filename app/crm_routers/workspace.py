"""The staff workspace reuses native data and checks the caller on every query."""
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field
from sqlalchemy import select, func, or_, exists, union_all

from app import inbox_service
from app.crm_deps import Body, Session, crm_actor
from app.crm_models import Profile, Person, ContactPoint, OidcLink, Consent, ImportBatch
from app.crm_service import project_ids, project_access, assigned_profile_filter, get_profile, audit, manager_scope
from app.db import Admin, Project, now
from app.inbox_models import WorkTicket, TicketMessage
from app.workspace_models import WorkspacePreference

router = APIRouter(prefix='/workspace')
SECTIONS = {'home','overview','readiness','contacts','activity','inbox','deals','products','tasks','orders','payments','connections','media','texts','chains','campaigns','analytics','imports','settings','backups','privacy','learning','workspace-settings'}
DEFAULTS = {'theme':'cream','dashboard':True,'assistant':'overlay','project_id':'','section':'home'}


class Preferences(Body):
    revision: int = Field(ge=0, strict=True)
    theme: Literal['white','cream','night'] = 'cream'
    dashboard: bool = True
    assistant: Literal['hidden','overlay','pinned'] = 'overlay'
    project_id: str = Field(default='', max_length=36)
    section: str = Field(default='home', max_length=40)


def preference_payload(db, admin):
    row = db.get(WorkspacePreference, admin.telegram_id)
    value = {**DEFAULTS, **(row.value if row else {})}
    if value['project_id'] and value['project_id'] not in project_ids(db, admin):
        value['project_id'] = ''
    if value['section'] not in SECTIONS:
        value['section'] = 'home'
    return {'revision':row.revision if row else 0,'value':value}


@router.get('/preferences')
def preferences(admin=Depends(crm_actor)):
    with Session() as db:
        return preference_payload(db, admin)


@router.put('/preferences')
def save_preferences(body: Preferences, admin=Depends(crm_actor)):
    if body.section not in SECTIONS:
        raise HTTPException(422,'Выберите раздел')
    with Session.begin() as db:
        db.scalar(select(Admin).where(Admin.telegram_id==admin.telegram_id).with_for_update())
        if body.project_id:
            project_access(db, admin, body.project_id)
        row = db.get(WorkspacePreference, admin.telegram_id)
        if (row.revision if row else 0) != body.revision:
            raise HTTPException(409,'Настройки изменились в другой вкладке. Обновите их перед сохранением')
        value = body.model_dump(exclude={'revision'})
        if row:
            row.value=value
            row.revision+=1
        else:
            db.add(WorkspacePreference(staff_id=admin.telegram_id,revision=1,value=value))
        db.flush()
        return preference_payload(db,admin)


def active_profile():
    return func.coalesce(Profile.extra['workspace_archived'].as_boolean(),False).is_(False)


@router.get('/summary')
def summary(project_id: str = '', admin=Depends(crm_actor)):
    with Session() as db:
        ids=project_ids(db,admin)
        if project_id:
            project_access(db,admin,project_id)
            ids=[project_id]
        profile_filter=[Profile.project_id.in_(ids),assigned_profile_filter(admin),active_profile()]
        people=db.scalar(select(func.count(func.distinct(func.coalesce(Profile.person_id,Profile.id)))).where(*profile_filter)) or 0
        ticket_projects=WorkTicket.project_id.in_(ids) if project_id else or_(WorkTicket.project_id.in_(ids),WorkTicket.project_id.is_(None))
        ticket_filter=[inbox_service.visibility(db,admin),ticket_projects]
        cutoff=now()-timedelta(hours=24)
        new_events=db.scalar(select(func.count()).select_from(TicketMessage).join(WorkTicket,WorkTicket.id==TicketMessage.ticket_id).where(*ticket_filter,TicketMessage.occurred_at>=cutoff,TicketMessage.direction.in_(['inbound','system']))) or 0
        reply=db.execute(select(func.count(),func.count(func.distinct(WorkTicket.person_id))).select_from(WorkTicket).where(*ticket_filter,WorkTicket.state=='reply')).one()
        if not project_id and admin.role=='owner':
            people+=db.scalar(select(func.count()).select_from(Person).where(Person.merged_into_id.is_(None),~exists(select(Profile.id).where(Profile.person_id==Person.id)))) or 0
        return {'project_id':project_id,'people':people,'new_events_24h':new_events,'needs_reply':reply[0],'people_needing_reply':reply[1],'generated_at':now().isoformat()}


@router.get('/people')
def people(project_id:str='', unassigned:bool=False, q:str='', source:str='', batch_id:str='', archived:bool=False, offset:int=0, limit:int=50, admin=Depends(crm_actor)):
    if offset<0 or not 1<=limit<=500 or len(q)>200 or len(source)>200 or len(batch_id)>36:
        raise HTTPException(422,'Проверьте параметры списка')
    with Session() as db:
        ids=project_ids(db,admin)
        if project_id:
            project_access(db,admin,project_id)
            ids=[project_id]
        if unassigned:
            inbox_service.person_scope(db,admin,unassigned=True)
            ids=list(db.scalars(select(Project.id).where(Project.id.in_(ids),Project.system_key=='start')))
        expr=[Profile.project_id.in_(ids),assigned_profile_filter(admin)]
        if archived:expr.append(func.coalesce(Profile.extra['workspace_archived'].as_boolean(),False).is_(True))
        else:expr.append(active_profile())
        if q:
            escaped=q.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')
            expr.append(or_(*[f.ilike('%'+escaped+'%',escape='\\') for f in (Profile.name,Profile.email,Profile.phone,Profile.company)]))
        if source:expr.append(Profile.source==source)
        if batch_id:expr.append(Profile.extra['import_batch'].as_string()==batch_id)
        key=func.coalesce(Profile.person_id,Profile.id)
        profiles=select(key.label('person_key'),func.max(Profile.created_at).label('latest')).where(*expr).group_by(key)
        # A first cabinet message may create a Person before any project Profile.
        empty_expr=[Person.merged_into_id.is_(None),~exists(select(Profile.id).where(Profile.person_id==Person.id))]
        if q:empty_expr.append(or_(Person.display_name.ilike('%'+escaped+'%',escape='\\'),exists(select(ContactPoint.id).where(ContactPoint.person_id==Person.id,ContactPoint.normalized_value.ilike('%'+escaped+'%',escape='\\')))))
        if project_id or source or batch_id or archived or admin.role!='owner':empty_expr.append(False)
        candidates=union_all(profiles,select(Person.id.label('person_key'),Person.created_at.label('latest')).where(*empty_expr)).subquery()
        total=db.scalar(select(func.count()).select_from(candidates)) or 0
        keys=list(db.scalars(select(candidates.c.person_key).order_by(candidates.c.latest.desc(),candidates.c.person_key.desc()).offset(offset).limit(limit)))
        rows=list(db.scalars(select(Profile).where(*expr,or_(Profile.person_id.in_(keys),Profile.id.in_(keys))).order_by(Profile.id))) if keys else []
        names=dict(db.execute(select(Project.id,Project.name).where(Project.id.in_(ids))).all())
        persons={p.id:p for p in db.scalars(select(Person).where(Person.id.in_(keys)))} if keys else {}
        points={}
        for cp in db.scalars(select(ContactPoint).where(ContactPoint.person_id.in_(keys))):
            points.setdefault(cp.person_id,[]).append({'channel':cp.channel,'value':cp.normalized_value,'verified':cp.verified,'reachable':cp.reachable})
        registered=set(db.scalars(select(OidcLink.person_id).where(OidcLink.person_id.in_(keys),OidcLink.provisioning_status=='linked')))
        consents={}
        for person_id,channel,purpose,status in db.execute(select(ContactPoint.person_id,ContactPoint.channel,Consent.purpose,Consent.status).join(Consent,Consent.contact_point_id==ContactPoint.id).where(ContactPoint.person_id.in_(keys))):
            consents.setdefault(person_id,[]).append({'channel':channel,'purpose':purpose,'status':status})
        grouped={k:[] for k in keys}
        for row in rows:grouped[row.person_id or row.id].append(row)
        items=[]
        for person_key in keys:
            memberships=grouped[person_key];p=memberships[0] if memberships else None;person=persons.get(person_key)
            items.append({'key':person_key,'id':p.id if p else None,'person_id':p.person_id if p else person_key,'name':p.name if p else (person.display_name if person else 'Без имени'),'email':p.email if p else '', 'phone':p.phone if p else '', 'source':p.source if p else 'cabinet','project_id':p.project_id if p else '', 'project_name':names.get(p.project_id,'') if p else 'Без проекта','revision':p.revision if p else None,'archived':archived,'registered':person_key in registered,'channels':points.get(person_key,[]),'consents':consents.get(person_key,[]),'memberships':[{'id':r.id,'revision':r.revision,'project_id':r.project_id,'project_name':names.get(r.project_id,'')} for r in memberships]})
        return {'total':total,'offset':offset,'limit':limit,'items':items}


@router.get('/imports')
def imports(project_id:str='',admin=Depends(crm_actor)):
    with Session() as db:
        ids=project_ids(db,admin)
        if project_id:
            project_access(db,admin,project_id)
            ids=[project_id]
        query=select(ImportBatch).where(ImportBatch.project_id.in_(ids),ImportBatch.state=='done')
        if manager_scope(admin):query=query.where(ImportBatch.actor_id==admin.telegram_id)
        rows=db.scalars(query.order_by(ImportBatch.created_at.desc(),ImportBatch.id.desc()).limit(100))
        return {'items':[{'id':r.id,'project_id':r.project_id,'created_at':r.created_at.isoformat(),'created_count':r.report.get('created') if isinstance(r.report,dict) and isinstance(r.report.get('created'),int) else None} for r in rows]}


class MembershipChange(Body):
    items: list[dict] = Field(min_length=1,max_length=500)
    archived: bool = True


@router.post('/people/membership')
def membership(body:MembershipChange,admin=Depends(crm_actor)):
    if any(set(i)!={'id','revision'} or not isinstance(i['id'],str) or not isinstance(i['revision'],int) or isinstance(i['revision'],bool) for i in body.items):
        raise HTTPException(422,'Обновите список людей')
    if len({i['id'] for i in body.items})!=len(body.items):
        raise HTTPException(422,'Человек выбран дважды')
    with Session.begin() as db:
        rows=[]
        # Stable lock order avoids deadlocks in overlapping bulk selections.
        for item in sorted(body.items,key=lambda x:x['id']):
            row=get_profile(db,admin,item['id'])
            db.refresh(row,with_for_update=True)
            if row.revision!=item['revision']:
                raise HTTPException(409,'Список изменился. Обновите его перед действием')
            rows.append(row)
        for row in rows:
            row.extra={**(row.extra or {}),'workspace_archived':body.archived}
            row.revision+=1
            audit(db,admin,'project.person_archived' if body.archived else 'project.person_restored',project_id=row.project_id,profile_id=row.id)
        return {'changed':len(rows),'history_preserved':True,'paid_access_unchanged':True}
