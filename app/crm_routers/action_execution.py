"""Staff starts/controls the existing Run engine; no new sender or worker."""
import hashlib
import json
import secrets
from typing import Literal

from fastapi import APIRouter,Depends,HTTPException
from pydantic import Field
from sqlalchemy import select

from app.crm_deps import Body,Session,crm_actor,must
from app.crm_models import ActionChain,IntegrationInbox,Profile
from app.crm_service import available_identity,get_profile,project_access,uid,audit
from app.db import Connection,Contact,Entry,Funnel,Identity,Outbox,Run,Version,now
from app.runtime import LIVE,advance,cancel_run,pause_for_operator

router=APIRouter()


class Launch(Body):
    request_id:str=Field(pattern=r'^[a-f0-9-]{36}$')
    revision:int=Field(ge=1)
    connection_id:str=Field(min_length=1,max_length=36)
    profile_ids:list[str]=Field(min_length=1,max_length=500)


class Control(Body):
    action:Literal['pause','resume','stop']


@router.post('/action-chains/{cid}/launch')
def launch_chain(cid:str,body:Launch,admin=Depends(crm_actor)):
    with Session.begin() as db:
        chain=must(db.scalar(select(ActionChain).where(ActionChain.id==cid).with_for_update()));project_access(db,admin,chain.project_id)
        key=f'{admin.telegram_id}:{cid}:{body.request_id}';digest=hashlib.sha256(json.dumps(body.model_dump(),sort_keys=True).encode()).hexdigest()
        prior=db.scalar(select(IntegrationInbox).where(IntegrationInbox.source=='action-launch',IntegrationInbox.event_key==key))
        if prior:
            if prior.payload['hash']!=digest:raise HTTPException(409,'Запрос уже использован для другого запуска')
            return prior.payload['result']
        if chain.state!='published' or chain.revision!=body.revision:raise HTTPException(409,'Сначала опубликуйте актуальную цепочку')
        funnel=must(db.get(Funnel,chain.funnel_id));version=must(db.get(Version,funnel.published_version_id));connection=must(db.get(Connection,body.connection_id))
        if connection.project_id!=chain.project_id or not connection.active or connection.role=='channel':raise HTTPException(422,'Выберите подключение для личных сообщений этого проекта')
        if admin.role!='owner' and connection.id not in admin.connection_ids:raise HTTPException(403,'Подключение недоступно')
        for node in version.graph['nodes'].values():
            if node.get('type') in {'question','survey'} and connection.platform!='telegram':
                raise HTTPException(422,'Вопросы с ответом в цепочке доступны через личный Telegram. Для email выберите ссылку на опрос сайта.')
            if node.get('delivery_channel') and not node.get('delivery_connection_id') and node['delivery_channel']!=connection.platform:
                raise HTTPException(422,'Укажите подключение в каждом шаге с другим каналом')
            if node.get('delivery_connection_id'):
                c=db.get(Connection,node['delivery_connection_id'])
                if not c or not c.active or c.project_id!=chain.project_id or admin.role!='owner' and c.id not in admin.connection_ids:raise HTTPException(403,'Подключение шага недоступно')
        started=[];excluded=[]
        for pid in sorted(set(body.profile_ids)):
            profile=get_profile(db,admin,pid)
            if profile.project_id!=chain.project_id:raise HTTPException(404,'Человек относится к другому проекту')
            db.scalar(select(Contact).where(Contact.id==profile.contact_id).with_for_update())
            busy=db.scalar(select(Run.id).join(Identity,Identity.id==Run.identity_id).join(Version,Version.id==Run.version_id).join(Funnel,Funnel.id==Version.funnel_id).where(Identity.contact_id==profile.contact_id,Funnel.project_id==chain.project_id,Run.status.in_(LIVE)).limit(1))
            if busy:excluded.append({'profile_id':pid,'reason':'Уже есть активная или приостановленная цепочка'});continue
            recipient,reason=available_identity(db,profile,connection.id)
            if not recipient:excluded.append({'profile_id':pid,'reason':reason});continue
            identity=db.scalar(select(Identity).where(Identity.contact_id==profile.contact_id,Identity.connection_id==connection.id))
            if not identity and connection.platform=='email':
                # This is the explicitly selected CRM email, not an inferred account or a Telegram identity.
                other=db.scalar(select(Identity).where(Identity.connection_id==connection.id,Identity.external_user_id==profile.email))
                if other and other.contact_id!=profile.contact_id:excluded.append({'profile_id':pid,'reason':'Адрес связан с другим контактом; проверьте связь'});continue
                identity=other or Identity(id=uid(),contact_id=profile.contact_id,connection_id=connection.id,external_user_id=profile.email,chat_id=profile.email,name=profile.name);db.add(identity);db.flush()
            if not identity or str(identity.chat_id)!=str(recipient.chat_id):excluded.append({'profile_id':pid,'reason':'Не подтверждён канал связи'});continue
            token=secrets.token_urlsafe(18);db.add(Entry(token=token,funnel_id=funnel.id,connection_id=connection.id,attribution={'source':'action-chain','chain_id':cid},active=False));db.flush()
            run=Run(id=uid(),identity_id=identity.id,version_id=version.id,entry_token=token,current=version.graph['start'],status='active',state={'_r3_profile_id':pid,'_r3_actor_id':admin.telegram_id,'_r3_chain_id':cid,'_r3_started_at':now().isoformat(),'name':profile.name,'source':profile.source});db.add(run);db.flush();advance(db,run,identity)
            started.append({'profile_id':pid,'run_id':run.id,'state':run.status,'version_id':version.id})
        result={'chain_id':cid,'started':started,'excluded':excluded,'total':len(set(body.profile_ids))}
        db.add(IntegrationInbox(id=uid(),source='action-launch',event_key=key,kind='chain.launch',payload={'hash':digest,'result':result},state='applied'));audit(db,admin,'action_chain.launched',chain_id=cid,started=len(started));return result


@router.get('/action-chains/{cid}/executions')
def list_executions(cid:str,admin=Depends(crm_actor)):
    with Session() as db:
        chain=must(db.get(ActionChain,cid));project_access(db,admin,chain.project_id)
        rows=[]
        for run in db.scalars(select(Run).join(Version,Version.id==Run.version_id).where(Version.funnel_id==chain.funnel_id).order_by(Run.id.desc()).limit(500)):
            pid=(run.state or {}).get('_r3_profile_id')
            if not pid:continue
            try:profile=get_profile(db,admin,pid)
            except HTTPException:continue
            rows.append({'id':run.id,'profile_id':pid,'name':profile.name,'state':run.status,'step':run.current,'version_id':run.version_id,'started_at':run.state.get('_r3_started_at')})
        return {'items':rows}


@router.post('/action-executions/{rid}/control')
def control_execution(rid:str,body:Control,admin=Depends(crm_actor)):
    with Session.begin() as db:
        run=must(db.scalar(select(Run).where(Run.id==rid).with_for_update()));identity=must(db.get(Identity,run.identity_id));version=must(db.get(Version,run.version_id));funnel=must(db.get(Funnel,version.funnel_id));project_access(db,admin,funnel.project_id)
        pid=(run.state or {}).get('_r3_profile_id')
        if not pid:raise HTTPException(404,'Запуск не найден')
        get_profile(db,admin,pid)
        if body.action=='stop':cancel_run(db,run)
        elif body.action=='pause':
            if run.status not in LIVE:raise HTTPException(409,'Завершённую или остановленную цепочку нельзя возобновить через паузу')
            if run.status!='paused':pause_for_operator(db,run,identity,db.get(Contact,identity.contact_id),reason='staff_request')
        else:
            if run.status!='paused':raise HTTPException(409,'Цепочка не на паузе')
            previous=(run.state or {}).get('_before_pause','active');next_step=(run.state or {}).get('_escalate_next')
            if next_step:run.current=next_step;previous='active'
            state=dict(run.state or {});state.pop('_escalate_next',None);state.pop('_before_pause',None);state.pop('_pause_reason',None);run.state=state
            run.status=previous if previous in {'active','waiting','delayed'} else 'active'
            for out in db.scalars(select(Outbox).where(Outbox.run_id==run.id,Outbox.status=='held')):out.status='pending'
            if run.status=='active':advance(db,run,identity)
        audit(db,admin,'action_chain.'+body.action,run_id=rid);return {'run_id':rid,'state':run.status}
