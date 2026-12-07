"""CRM operator board; every read, count and action is scoped on the server."""
from datetime import timedelta
import hashlib,json,re,secrets
from typing import Literal
from fastapi import APIRouter,Depends,HTTPException
from pydantic import Field
from sqlalchemy import select,func,or_,exists,and_
from app import crm_deps as deps,inbox_service as service
from app.db import now,Project,Admin,Identity,Connection,Contact,Outbox,Run,Funnel,Version,Entry,Event
from app.crm_models import Person,Profile,Account
from app.crm_service import project_ids,audit,uid,manager_scope
from app.inbox_models import WorkTicket,TicketMessage,TicketRead,TicketPreference,TicketConfiguration,TicketCommand

router=APIRouter(prefix='/inbox-board')

class Query(deps.Body):
    state:Literal['new','reply','working','waiting','done']|None=None
    project_id:str=''
    client_mode:Literal['all','unassigned','selected','one']='all'
    person_ids:list[str]=Field(default_factory=list,max_length=500)
    period:Literal['day','all']='day'
    communication:bool=True
    technical:bool=True
    unread:bool=False
    mine:bool=False
    q:str=Field(default='',max_length=200)
    offsets:dict[str,int]=Field(default_factory=dict)
    limit:int=Field(default=30,ge=1,le=100)

def conditions(db,admin,b):
    expr=[service.visibility(db,admin)]
    if b.state:expr.append(WorkTicket.state==b.state)
    if b.client_mode=='unassigned':
        service.person_scope(db,admin,unassigned=True)
        expr.append(WorkTicket.person_id.in_(select(Person.id).where(service.unassigned_person())))
    elif b.project_id:
        if b.project_id not in project_ids(db,admin):raise HTTPException(404,'Проект недоступен')
        expr.append(WorkTicket.project_id==b.project_id)
    if b.client_mode in ('selected','one'):
        if not b.person_ids or b.client_mode=='one' and len(b.person_ids)!=1:raise HTTPException(422,'Выберите клиентов')
        accessible=set(db.scalars(select(Person.id).where(Person.id.in_(b.person_ids),service.person_scope(db,admin,b.project_id))))
        if accessible!=set(b.person_ids):raise HTTPException(404,'Выбранный клиент недоступен в этом проекте')
        expr.append(WorkTicket.person_id.in_(b.person_ids))
    types=[k for k in ('communication','technical') if getattr(b,k)]
    expr.append(WorkTicket.category.in_(types))
    if b.period=='day':expr.append(WorkTicket.last_activity_at>=now()-timedelta(hours=24))
    if b.mine:expr.append(WorkTicket.owner_id==admin.telegram_id)
    if b.q:
        pattern='%'+b.q.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%'
        expr.append(or_(WorkTicket.subject.ilike(pattern,escape='\\'),WorkTicket.person_id.in_(select(Person.id).where(Person.display_name.ilike(pattern,escape='\\')))))
    if b.unread:
        seen=select(TicketRead.sequence).where(TicketRead.ticket_id==WorkTicket.id,TicketRead.staff_id==admin.telegram_id).correlate(WorkTicket).scalar_subquery()
        expr.append(exists(select(TicketMessage.id).where(TicketMessage.ticket_id==WorkTicket.id,TicketMessage.sequence>func.coalesce(seen,0),TicketMessage.direction.in_(['inbound','system']))))
    return expr

@router.get('/meta')
def meta(admin=Depends(deps.crm_actor)):
    if not service.enabled():return {'enabled':False,'note':'Доска ещё не включена после выпуска'}
    with deps.Session() as db:
        p=db.get(TicketPreference,admin.telegram_id)
        return {'enabled':True,'configuration':service.configuration(db),'preferences':{'revision':p.revision if p else 0,'value':p.value if p else {}},'can_manage':admin.role=='owner',
            'projects':[{'id':p.id,'name':p.name,'unassigned':p.system_key=='start'} for p in db.scalars(select(Project).where(Project.id.in_(project_ids(db,admin))))]}

@router.get('/clients')
def clients(project_id:str='',unassigned:bool=False,q:str='',offset:int=0,limit:int=50,admin=Depends(deps.crm_actor)):
    service.require_enabled()
    if offset<0 or not 1<=limit<=100 or len(q)>200:raise HTTPException(422,'Проверьте параметры поиска')
    with deps.Session() as db:
        expr=[service.person_scope(db,admin,project_id,unassigned)]
        if q:expr.append(Person.display_name.ilike('%'+q.replace('%','').replace('_','')+'%'))
        count=db.scalar(select(func.count()).select_from(Person).where(*expr))
        rows=db.scalars(select(Person).where(*expr).order_by(Person.display_name,Person.id).offset(offset).limit(limit))
        return {'total':count,'items':[{'id':p.id,'name':p.display_name or 'Без имени','identity_status':p.lifecycle_stage} for p in rows]}

@router.post('/query')
def board(b:Query,admin=Depends(deps.crm_actor)):
    service.require_enabled()
    if any(not isinstance(n,int) or n<0 for n in b.offsets.values()):raise HTTPException(422,'Некорректная страница')
    with deps.Session.begin() as db:
        # Projection cannot send messages; bounded recovery includes events missed during downtime.
        service.sync(db,50)
        expr=conditions(db,admin,b);ids=select(WorkTicket.id).where(*expr)
        totals=db.execute(select(func.count(WorkTicket.id),func.count(func.distinct(WorkTicket.person_id))).where(*expr)).one()
        msg_expr=[TicketMessage.ticket_id.in_(ids)]
        if b.period=='day':
            cutoff=now()-timedelta(hours=24)
            msg_expr.append(or_(TicketMessage.occurred_at>=cutoff,and_(TicketMessage.source_type=='telegram_capture',TicketMessage.payload['received_at'].as_string()>=cutoff.isoformat())))
        messages=db.scalar(select(func.count()).select_from(TicketMessage).where(*msg_expr,TicketMessage.direction.in_(['inbound','outbound'])))
        events=db.scalar(select(func.count()).select_from(TicketMessage).where(*msg_expr,TicketMessage.direction=='system'))
        provisional=db.scalar(select(func.count(func.distinct(WorkTicket.person_id))).join(Person,Person.id==WorkTicket.person_id).where(*expr,Person.lifecycle_stage=='provisional'))
        result=[]
        for col in service.configuration(db)['value']['columns']:
            x=[*expr,WorkTicket.state==col['id']]
            n,people=db.execute(select(func.count(WorkTicket.id),func.count(func.distinct(WorkTicket.person_id))).where(*x)).one()
            offset=b.offsets.get(col['id'],0)
            rows=list(db.scalars(select(WorkTicket).where(*x).order_by(WorkTicket.last_activity_at.desc(),WorkTicket.id).offset(offset).limit(b.limit)))
            col_messages=db.scalar(select(func.count()).select_from(TicketMessage).where(*msg_expr,TicketMessage.ticket_id.in_(select(WorkTicket.id).where(*x)),TicketMessage.direction.in_(['inbound','outbound'])))
            result.append({**col,'total':n,'clients':people,'messages':col_messages,'offset':offset,'more':offset+len(rows)<n,'items':[service.serialize(db,t,admin) for t in rows]})
        return {'summary':{'tickets':totals[0],'clients':totals[1],'messages':messages,'technical_events':events,'unverified_clients':provisional,'columns':len(result)},'columns':result,'server_time':now(),'configuration':service.configuration(db)}

@router.get('/tickets/{tid}')
def detail(tid:str,before:int|None=None,limit:int=50,admin=Depends(deps.crm_actor)):
    service.require_enabled()
    if not 1<=limit<=100 or before is not None and before<1:raise HTTPException(422,'Некорректная страница')
    with deps.Session() as db:
        t=service.get_ticket(db,admin,tid);q=select(TicketMessage).where(TicketMessage.ticket_id==tid)
        if before:q=q.where(TicketMessage.sequence<before)
        rows=list(db.scalars(q.order_by(TicketMessage.sequence.desc()).limit(limit+1)));more=len(rows)>limit;rows=rows[:limit]
        identities=[]
        # A project-bound ticket never lists connection details from another project.
        from app.telegram_capture.models import ProjectBot
        contacts=select(Contact.id).where(or_(Contact.person_id==t.person_id,Contact.id==t.contact_id))
        eligible=or_(Connection.project_id==t.project_id,Connection.id.in_(select(ProjectBot.connection_id).where(ProjectBot.project_id==t.project_id)))
        for i,c in db.execute(select(Identity,Connection).join(Connection,Connection.id==Identity.connection_id).where(Identity.contact_id.in_(contacts),eligible,Connection.active.is_(True))):
            identities.append({'id':i.id,'name':c.name,'platform':c.platform})
        runs=[]
        if identities:
            for r,f in db.execute(select(Run,Funnel).join(Version,Version.id==Run.version_id).join(Funnel,Funnel.id==Version.funnel_id).where(Run.identity_id.in_([i['id'] for i in identities]),Funnel.project_id==t.project_id,Run.status.in_(['active','waiting','delayed','paused']))):runs.append({'id':r.id,'name':f.name,'status':r.status,'identity_id':r.identity_id})
        chains=[{'id':f.id,'name':f.name} for f in db.scalars(select(Funnel).where(Funnel.project_id==t.project_id,Funnel.published_version_id.is_not(None)))] if t.project_id else []
        profiles=list(db.scalars(select(Profile.id).where(Profile.person_id==t.person_id,Profile.project_id==t.project_id)))
        return {'ticket':service.serialize(db,t,admin),'messages':[service.message_payload(m) for m in reversed(rows)],'more':more,'read_sequence':t.message_seq,'identities':identities,'runs':runs,'chains':chains,'profile_id':profiles[0] if profiles else None,'signal_url':'https://signal.vodopetov.ru/app/?person='+t.person_id}

class Read(deps.Body):
    sequence:int=Field(ge=0,strict=True)
@router.post('/tickets/{tid}/read')
def read(tid:str,b:Read,admin=Depends(deps.crm_actor)):
    service.require_enabled()
    with deps.Session.begin() as db:
        t=service.get_ticket(db,admin,tid,True)
        if b.sequence>t.message_seq:raise HTTPException(422,'Нельзя прочитать будущие сообщения')
        row=db.get(TicketRead,(tid,admin.telegram_id))
        if row:row.sequence=max(row.sequence,b.sequence)
        else:db.add(TicketRead(ticket_id=tid,staff_id=admin.telegram_id,sequence=b.sequence))
        return {'ok':True}

class Change(deps.Body):
    revision:int=Field(ge=1)
    subject:str|None=Field(default=None,min_length=2,max_length=300)
    state:str|None=Field(default=None,max_length=40)
    owner_id:int|None=None
    assign:bool=False
@router.patch('/tickets/{tid}')
def change(tid:str,b:Change,admin=Depends(deps.crm_actor)):
    service.require_enabled()
    with deps.Session.begin() as db:
        t=service.get_ticket(db,admin,tid,True)
        if t.revision!=b.revision:raise HTTPException(409,'Обращение изменилось. Обновите карточку')
        if b.state:
            if b.state not in [c['id'] for c in service.configuration(db)['value']['columns']]:raise HTTPException(422,'Неизвестная колонка')
            t.state=b.state
        if b.subject:t.subject=b.subject
        if b.assign:
            if manager_scope(admin) and b.owner_id!=admin.telegram_id:raise HTTPException(403,'Менеджер может назначить только себя')
            if b.owner_id is not None:
                owner=db.get(Admin,b.owner_id)
                if not owner or not owner.active or owner.role not in ('owner','editor','manager') or owner.role!='owner' and (not t.project_id or t.project_id not in project_ids(db,owner)):raise HTTPException(422,'Сотрудник вне проекта')
            t.owner_id=b.owner_id
        t.revision+=1;audit(db,admin,'inbox.ticket_changed',ticket_id=t.id,state=t.state)
        return service.serialize(db,t,admin)

class Personal(deps.Body):
    revision:int=Field(ge=0)
    view:Literal['board','compact','list']='board'
    preview:bool=True
    date:bool=True
    owner:bool=True
    project_id:str=''
    client_mode:Literal['all','unassigned','selected','one']='all'
    person_ids:list[str]=Field(default_factory=list,max_length=500)
    period:Literal['day','all']='day'
    communication:bool=True
    technical:bool=True
@router.put('/preferences')
def preferences(b:Personal,admin=Depends(deps.crm_actor)):
    service.require_enabled()
    with deps.Session.begin() as db:
        db.scalar(select(Admin).where(Admin.telegram_id==admin.telegram_id).with_for_update())
        p=db.get(TicketPreference,admin.telegram_id)
        if (p.revision if p else 0)!=b.revision:raise HTTPException(409,'Настройки изменены в другой вкладке')
        value=b.model_dump(exclude={'revision'})
        if p:p.value=value;p.revision+=1
        else:p=TicketPreference(staff_id=admin.telegram_id,revision=1,value=value);db.add(p)
        return {'revision':p.revision,'value':p.value}

class Configuration(deps.Body):
    revision:int=Field(ge=0)
    columns:list[dict]=Field(min_length=1,max_length=12)
    colors:dict
    reopen_on_inbound:bool=True
@router.put('/configuration')
def configure(b:Configuration,admin=Depends(deps.crm_actor)):
    service.require_enabled();deps.staff_owner(admin)
    cols=b.columns
    if any(set(c)!= {'id','name'} or not isinstance(c['id'],str) or not re.fullmatch('[a-z][a-z0-9_]{0,39}',c['id']) or not isinstance(c['name'],str) or not 1<=len(c['name'])<=60 for c in cols):raise HTTPException(422,'Проверьте названия колонок')
    ids=[c['id'] for c in cols]
    if len(set(ids))!=len(ids) or not {'new','reply','working','waiting','done'}<=set(ids):raise HTTPException(422,'Основные колонки должны сохраниться')
    if set(b.colors)!= {'communication','technical'} or any(not isinstance(v,str) or not re.fullmatch('#[A-Fa-f0-9]{6}',v) for v in b.colors.values()):raise HTTPException(422,'Цвет должен быть в формате #A34B39')
    with deps.Session.begin() as db:
        db.scalar(select(Admin).where(Admin.telegram_id==admin.telegram_id).with_for_update())
        cfg=db.get(TicketConfiguration,'team')
        if (cfg.revision if cfg else 0)!=b.revision:raise HTTPException(409,'Общие настройки уже изменились')
        if db.scalar(select(WorkTicket.id).where(WorkTicket.state.notin_(ids)).limit(1)):raise HTTPException(409,'Нельзя удалить колонку с обращениями')
        value=b.model_dump(exclude={'revision'})
        if cfg:cfg.value=value;cfg.revision+=1
        else:cfg=TicketConfiguration(id='team',revision=1,value=value);db.add(cfg)
        audit(db,admin,'inbox.configuration_changed',revision=cfg.revision)
        return {'revision':cfg.revision,'value':cfg.value}

class Command(deps.Body):
    request_key:str=Field(min_length=8,max_length=100)
    kind:Literal['reply','note','start','pause','stop','new_topic']
    text:str=Field(default='',max_length=4000)
    identity_id:str=''
    funnel_id:str=''
    run_id:str=''
    purpose:Literal['service','marketing']='service'
    subject:str=Field(default='',max_length=300)

def check_recipient(db,t,identity,purpose,need_inbound=False):
    from app.person_graph import send_allowed
    from app.telegram_capture.auth import connection_in_project
    from app.person_graph import resolve_merged_person
    contact=db.get(Contact,identity.contact_id) if identity else None
    person=resolve_merged_person(db,db.get(Person,contact.person_id)) if contact and contact.person_id else None
    if not identity or identity.contact_id!=t.contact_id and (not person or person.id!=t.person_id):raise HTTPException(422,'Получатель не связан с этим обращением')
    c=db.get(Connection,identity.connection_id)
    if not c or not c.active or not connection_in_project(db,c,t.project_id):raise HTTPException(422,'Подключение недоступно в этом проекте')
    if need_inbound:
        actual=db.scalar(select(Event.id).where(Event.kind=='message.received',Event.connection_id==c.id,Event.contact_id==identity.contact_id).limit(1))
        historical=db.scalar(select(TicketMessage.id).join(WorkTicket,WorkTicket.id==TicketMessage.ticket_id).where(WorkTicket.person_id==t.person_id,WorkTicket.identity_id==identity.id,TicketMessage.direction=='inbound',TicketMessage.source_type!='telegram_capture').limit(1))
        if not actual and not historical:raise HTTPException(422,'Для сервисного ответа нужен входящий диалог этого подключения')
    profile=db.scalar(select(Profile).where(Profile.person_id==t.person_id,Profile.project_id==t.project_id))
    if purpose=='marketing' and profile and profile.stopped:raise HTTPException(409,'Рекламные сообщения остановлены для клиента')
    allowed,reason=send_allowed(db,person_id=t.person_id,channel=c.platform,purpose=purpose,connection_id=c.id,missing_policy='deny' if purpose=='marketing' or c.platform=='email' else 'soft_allow')
    if not allowed:raise HTTPException(409,'Отправка запрещена: '+reason)
    return c

def pause_automation(db,identity):
    connection=db.get(Connection,identity.connection_id);contact=db.get(Contact,identity.contact_id)
    scope=Run.identity_id==identity.id
    if connection and connection.project_id and contact:
        profiles=select(Profile.id).where(Profile.project_id==connection.project_id)
        profiles=profiles.where(Profile.person_id==contact.person_id) if contact.person_id else profiles.where(Profile.contact_id==identity.contact_id)
        # R3 runs retain the selected CRM profile server-side. Pause only the
        # same person's runs in this project, including a different channel.
        scope=or_(scope,Run.state['_r3_profile_id'].as_string().in_(profiles))
    paused=[]
    for r in db.scalars(select(Run).where(scope,Run.status.in_(['active','waiting','delayed'])).with_for_update()):
        r.state={**r.state,'_before_pause':r.status,'_pause_reason':'staff_reply'};r.status='paused';paused.append(r.id)
    for out in db.scalars(select(Outbox).where(Outbox.run_id.in_(paused),Outbox.status=='pending').with_for_update()):out.status='held'
    return len(paused)

@router.post('/tickets/{tid}/commands')
def command(tid:str,b:Command,admin=Depends(deps.crm_actor)):
    service.require_enabled()
    with deps.Session.begin() as db:
        t=service.get_ticket(db,admin,tid,True)
        digest=hashlib.sha256(json.dumps(b.model_dump(exclude={'request_key'}),sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        prior=db.scalar(select(TicketCommand).where(TicketCommand.ticket_id==tid,TicketCommand.request_key==b.request_key))
        if prior:
            if prior.payload_hash!=digest or prior.actor_id!=admin.telegram_id:raise HTTPException(409,'Ключ относится к другому действию')
            return prior.result
        result={'ok':True}
        if b.kind in ('reply','note') and not b.text.strip():raise HTTPException(422,'Введите текст')
        if b.kind=='reply' and t.topic.startswith('cabinet:'):
            if t.category!='communication' or b.purpose!='service':raise HTTPException(422,'В кабинете доступен ответ на обращение')
            actual=db.scalar(select(TicketMessage.id).where(TicketMessage.ticket_id==t.id,TicketMessage.source_type=='learner_cabinet',TicketMessage.direction=='inbound',TicketMessage.channel=='web').limit(1))
            if not actual:raise HTTPException(422,'Не найдено обращение из кабинета')
            service.append(db,person_id=t.person_id,project_id=t.project_id,category=t.category,topic=t.topic,subject=t.subject,source_key='cabinet-reply:'+tid+':'+b.request_key,source_type='staff_cabinet',source_id=str(admin.telegram_id),direction='outbound',channel='web',body=b.text,ticket=t)
            from app.person_graph import record_interaction
            record_interaction(db,person_id=t.person_id,kind='message.sent',direction='outbound',channel='web',project_id=t.project_id,source_service='solo_pr_cabinet',external_event_key='reply:'+tid+':'+b.request_key,payload={'text':b.text,'ticket_id':tid})
            result={'ok':True,'status':'available','note':'Ответ доступен в кабинете слушателя'}
        elif b.kind=='reply':
            if t.category!='communication':raise HTTPException(422,'Сначала создайте связанное обращение для переписки')
            identity=db.scalar(select(Identity).where(Identity.id==b.identity_id).with_for_update());c=check_recipient(db,t,identity,b.purpose,need_inbound=b.purpose=='service')
            paused=pause_automation(db,identity)
            payload={'type':'text','text':b.text,'_inbox_ticket_id':t.id,'_inbox_person_id':t.person_id,'_inbox_purpose':b.purpose,'_inbox_actor_id':admin.telegram_id}
            out=Outbox(id=uid(),identity_id=identity.id,connection_id=c.id,chat_id=identity.chat_id,payload=payload,status='pending',created_at=now())
            db.add(out);db.flush();service.on_outbox(db,out,t.id);t.state='waiting'
            result={'ok':True,'outbox_id':out.id,'status':'pending','paused_automations':paused,'note':'Сообщение в очереди. Уже выполняемую отправку остановить задним числом нельзя.'}
        elif b.kind=='note':
            service.append(db,person_id=t.person_id,project_id=t.project_id,category=t.category,topic=t.topic,subject=t.subject,source_key='note:'+tid+':'+b.request_key,source_type='staff_note',source_id=str(admin.telegram_id),direction='internal',channel='internal',body=b.text,ticket=t)
        elif b.kind=='new_topic':
            if len(b.subject.strip())<2:raise HTTPException(422,'Укажите тему нового обращения')
            new=service.append(db,person_id=t.person_id,project_id=t.project_id,category='communication',topic='manual:'+uid(),subject=b.subject,source_key='topic:'+tid+':'+b.request_key,source_type='staff_note',source_id=str(admin.telegram_id),direction='internal',channel='internal',body='Связано с обращением '+t.id,contact_id=t.contact_id,identity_id=t.identity_id)
            result={'ok':True,'ticket_id':new.id}
        elif b.kind=='start':
            if t.category!='communication':raise HTTPException(422,'Создайте связанное обращение для переписки')
            if not t.project_id:raise HTTPException(422,'Сначала свяжите клиента и подключение с проектом')
            # A generic published chain may contain promotional steps: require marketing permission.
            identity=db.scalar(select(Identity).where(Identity.id==b.identity_id).with_for_update());c=check_recipient(db,t,identity,'marketing')
            f=db.get(Funnel,b.funnel_id)
            if not f or f.project_id!=t.project_id or not f.published_version_id or c.id not in f.connection_ids:raise HTTPException(422,'Нужна опубликованная цепочка и подходящее подключение своего проекта')
            if db.scalar(select(Run.id).where(Run.identity_id==identity.id,Run.status.in_(['active','waiting','delayed','paused','blocked'])).limit(1)):raise HTTPException(409,'У клиента уже есть активная или приостановленная цепочка. Сначала остановите её')
            v=db.get(Version,f.published_version_id);token=secrets.token_urlsafe(18)
            db.add(Entry(token=token,funnel_id=f.id,connection_id=c.id,attribution={'source':'inbox','ticket_id':t.id},active=False));db.flush()
            run=Run(id=uid(),identity_id=identity.id,version_id=v.id,entry_token=token,current=v.graph['start'],status='active',state={'_inbox_ticket_id':t.id,'_inbox_person_id':t.person_id,'_inbox_purpose':'marketing','_inbox_actor_id':admin.telegram_id})
            db.add(run);db.flush()
            from app.runtime import advance
            advance(db,run,identity)
            result={'ok':True,'run_id':run.id,'status':run.status};t.state='working'
        elif b.kind in ('pause','stop'):
            r=db.scalar(select(Run).where(Run.id==b.run_id).with_for_update());i=db.get(Identity,r.identity_id) if r else None
            if not r or not i or i.contact_id!=t.contact_id:raise HTTPException(404,'Цепочка недоступна')
            f=db.get(Funnel,db.get(Version,r.version_id).funnel_id)
            if f.project_id!=t.project_id:raise HTTPException(404,'Цепочка другого проекта')
            if b.kind=='pause':pause_automation(db,i)
            else:
                from app.runtime import cancel_run
                cancel_run(db,r)
            result={'ok':True,'run_id':r.id,'status':r.status}
        t.revision+=1
        db.add(TicketCommand(id=uid(),ticket_id=t.id,request_key=b.request_key,actor_id=admin.telegram_id,kind=b.kind,payload_hash=digest,result=result))
        audit(db,admin,'inbox.'+b.kind,project_id=t.project_id,**{'ticket_id':t.id,**result})
        return result
