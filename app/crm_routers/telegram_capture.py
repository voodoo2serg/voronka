import copy,hashlib,json
from typing import Literal
from fastapi import APIRouter,Depends,HTTPException,Request
from fastapi.responses import FileResponse
from pydantic import Field
from sqlalchemy import select,func,or_,and_,exists,delete
from app import crm_deps as deps
from app.db import Admin,Connection,Project,now
from app.crm_models import Person,Profile,Account
from app.crm_service import uid,audit,project_ids,manager_scope
from app import inbox_service
from app.telegram_capture import auth,service,media
from app.telegram_capture.models import Bot,ProjectBot,Binding,Item,Command,LinkChallenge

router=APIRouter(prefix='/telegram-capture')


def item_scope(db,actor):
    if actor.role=='owner':return True
    allowed=project_ids(db,actor)
    mapped=exists(select(ProjectBot.connection_id).where(ProjectBot.connection_id==Item.connection_id,ProjectBot.project_id.in_(allowed)))
    expr=and_(mapped,or_(Item.project_id.in_(allowed),and_(Item.project_id.is_(None),Item.staff_id==actor.telegram_id)))
    if manager_scope(actor):expr=and_(expr,or_(and_(Item.person_id.is_(None),Item.staff_id==actor.telegram_id),exists(select(Profile.id).where(Profile.person_id==Item.person_id,Profile.project_id==Item.project_id,Profile.owner_id==actor.telegram_id))))
    return expr


@router.get('/settings')
def settings(actor=Depends(deps.crm_actor)):
    with deps.Session() as db:
        bots=[]
        for c in db.scalars(select(Connection).where(Connection.platform=='telegram').order_by(Connection.name)):
            if actor.role!='owner' and not auth.projects(db,actor,c.id):continue
            cfg=db.get(Bot,c.id)
            bots.append({'id':c.id,'name':c.name,'username':(c.config or {}).get('username',''),'active':c.active,
                'enabled':cfg.enabled if cfg else False,'revision':cfg.revision if cfg else 0,
                'project_ids':list(db.scalars(select(ProjectBot.project_id).where(ProjectBot.connection_id==c.id,ProjectBot.project_id.in_(project_ids(db,actor))))),
                'legacy_project_id':c.project_id})
        bindings=db.scalars(select(Binding).where(True if actor.role=='owner' else Binding.staff_id==actor.telegram_id))
        return {'available':auth.enabled(),'can_manage':actor.role=='owner','bots':bots,
            'projects':[{'id':p.id,'name':p.name} for p in db.scalars(select(Project).where(Project.id.in_(project_ids(db,actor))).order_by(Project.name))],
            'bindings':[{'id':b.id,'connection_id':b.connection_id,'staff_id':b.staff_id,'staff_name':db.scalar(select(Account.login).where(Account.admin_id==b.staff_id)) or 'Сотрудник','telegram_id':b.telegram_id,'active':b.active,
                         'work_mode':b.work_mode,'project_id':b.project_id,'is_me':b.staff_id==actor.telegram_id} for b in bindings]}


class BotUpdate(deps.Body):
    connection_id:str=Field(max_length=36)
    revision:int=Field(ge=0)
    enabled:bool
    project_ids:list[str]=Field(default_factory=list,max_length=100)


@router.put('/settings')
def configure(b:BotUpdate,actor=Depends(deps.crm_actor)):
    deps.staff_owner(actor)
    with deps.Session.begin() as db:
        c=db.scalar(select(Connection).where(Connection.id==b.connection_id).with_for_update())
        if not c or c.platform!='telegram':raise HTTPException(404,'Telegram-бот не найден')
        cfg=db.get(Bot,c.id)
        if (cfg.revision if cfg else 0)!=b.revision:raise HTTPException(409,'Настройки изменились. Обновите страницу')
        pids=set(b.project_ids)
        if len(pids)!=len(b.project_ids) or set(db.scalars(select(Project.id).where(Project.id.in_(pids))))!=pids:raise HTTPException(422,'Проверьте выбранные проекты')
        if b.enabled and (not pids or not c.active):raise HTTPException(422,'Выберите проекты и включите подключение бота')
        if not cfg:cfg=Bot(connection_id=c.id,enabled=b.enabled,revision=1);db.add(cfg)
        else:cfg.enabled=b.enabled;cfg.revision+=1
        db.execute(delete(ProjectBot).where(ProjectBot.connection_id==c.id))
        for pid in pids:db.add(ProjectBot(connection_id=c.id,project_id=pid))
        audit(db,actor,'capture.configured',connection_id=c.id,project_ids=sorted(pids),enabled=b.enabled)
        return {'ok':True,'revision':cfg.revision}


class Link(deps.Body):
    connection_id:str=Field(max_length=36)


@router.post('/link')
def link(b:Link,request:Request,actor=Depends(deps.crm_actor)):
    deps.throttle(request,'capture-link',15)
    if not auth.enabled():raise HTTPException(409,'Приём пересылок ещё не включён после выпуска')
    with deps.Session.begin() as db:
        cfg=db.get(Bot,b.connection_id)
        if not cfg or not cfg.enabled:raise HTTPException(409,'Включите приём для выбранного бота')
        return auth.challenge(db,actor,b.connection_id)


@router.delete('/bindings/{binding_id}')
def revoke(binding_id:str,actor=Depends(deps.crm_actor)):
    with deps.Session.begin() as db:
        b=db.scalar(select(Binding).where(Binding.id==binding_id).with_for_update())
        if not b or actor.role!='owner' and b.staff_id!=actor.telegram_id:raise HTTPException(404,'Связь не найдена')
        b.active=False;b.work_mode=False;b.context={}
        for challenge in db.scalars(select(LinkChallenge).where(LinkChallenge.binding_id==b.id,LinkChallenge.used_at.is_(None))):challenge.used_at=now()
        audit(db,actor,'capture.binding_revoked',binding_id=b.id)
        return {'ok':True}


class Preference(deps.Body):
    project_id:str=Field(max_length=36)
    work_mode:bool=True


@router.put('/bindings/{binding_id}/preference')
def preference(binding_id:str,b:Preference,actor=Depends(deps.crm_actor)):
    with deps.Session.begin() as db:
        row=db.scalar(select(Binding).where(Binding.id==binding_id).with_for_update())
        if not row or row.staff_id!=actor.telegram_id:raise HTTPException(404,'Связь не найдена')
        auth.binding_actor(db,row);auth.check(db,actor,row.connection_id,b.project_id)
        row.project_id=b.project_id;row.work_mode=b.work_mode;row.context={}
        audit(db,actor,'capture.preference_changed',binding_id=row.id,project_id=b.project_id)
        return {'ok':True}


@router.get('/items')
def items(state:Literal['pending','all','saved','failed','cancelled']='pending',project_id:str='',connection_id:str='',offset:int=0,limit:int=30,actor=Depends(deps.crm_actor)):
    if offset<0 or not 1<=limit<=100:raise HTTPException(422,'Проверьте страницу')
    with deps.Session() as db:
        expr=[item_scope(db,actor)]
        if state=='pending':expr.append(Item.state.in_(['received','needs_assignment','failed']))
        elif state!='all':expr.append(Item.state==state)
        if project_id:
            if project_id not in project_ids(db,actor):raise HTTPException(404,'Проект недоступен')
            expr.append(Item.project_id==project_id)
        if connection_id:expr.append(Item.connection_id==connection_id)
        query=select(Item).where(*expr)
        return {'total':db.scalar(select(func.count()).select_from(Item).where(*expr)),
            'pending':db.scalar(select(func.count()).select_from(Item).where(item_scope(db,actor),Item.state.in_(['received','needs_assignment','failed']))),
            'items':[service.view(db,i) for i in db.scalars(query.order_by(Item.received_at.desc(),Item.id).offset(offset).limit(limit))]}


@router.get('/clients')
def clients(project_id:str,connection_id:str,q:str='',offset:int=0,actor=Depends(deps.crm_actor)):
    if len(q)>200 or offset<0:raise HTTPException(422,'Проверьте поиск')
    with deps.Session() as db:
        auth.check(db,actor,connection_id,project_id)
        expr=inbox_service.person_scope(db,actor)
        query=select(Person).where(expr)
        if q:query=query.where(Person.display_name.ilike('%'+q.replace('%','').replace('_','')+'%'))
        return {'items':[{'id':p.id,'name':p.display_name} for p in db.scalars(query.order_by(Person.display_name,Person.id).offset(offset).limit(30))]}


@router.get('/items/{item_id}')
def detail(item_id:str,actor=Depends(deps.crm_actor)):
    with deps.Session() as db:return service.view(db,service.get_item(db,actor,item_id))


class Action(deps.Body):
    revision:int=Field(ge=1)
    request_key:str=Field(min_length=8,max_length=100)
    project_id:str=Field(default='',max_length=36)
    person_id:str=Field(default='',max_length=36)
    name:str=Field(default='',max_length=200)
    direction:Literal['inbound','outbound']='inbound'
    topic:str=Field(default='',max_length=150)


def act(db,actor,item_id,body,kind):
    row=service.get_item(db,actor,item_id,True)
    digest=hashlib.sha256(json.dumps({'kind':kind,**body.model_dump(exclude={'request_key'})},sort_keys=True).encode()).hexdigest()
    previous=db.scalar(select(Command).where(Command.item_id==row.id,Command.request_key==body.request_key))
    if previous:
        if previous.actor_id!=actor.telegram_id or previous.payload_hash!=digest:raise HTTPException(409,'Это другое действие с тем же ключом')
        return previous.result
    if row.revision!=body.revision:raise HTTPException(409,'Пересылка изменилась. Обновите карточку')
    if kind=='assign':
        if row.state not in ('needs_assignment','saved'):raise HTTPException(409,'Дождитесь обработки или повторите ошибку')
        service.assign(db,actor,row,project_id=body.project_id,person_id=body.person_id,name=body.name,direction=body.direction,topic=body.topic)
    elif kind=='cancel':
        if row.state=='saved':raise HTTPException(409,'Сообщение уже в истории. Можно изменить его назначение')
        row.state='cancelled';row.revision+=1;audit(db,actor,'capture.cancelled',capture_id=row.id)
    elif kind=='retry':
        n=copy.deepcopy(row.normalized or {});attachments=n.get('attachments',[])
        if row.state=='failed':row.state='received';row.error='';row.attempts=0;row.available_at=now()
        for a in attachments:
            if a.get('state')=='failed':a['state']='pending';a.pop('error',None)
        row.normalized=n;row.revision+=1;audit(db,actor,'capture.retried',capture_id=row.id)
        row.media_pending=any(a.get('state')=='pending' for a in attachments)
    result=service.view(db,row)
    # Store only JSON scalar output; datetimes are represented consistently.
    result=json.loads(json.dumps(result,default=lambda v:v.isoformat()))
    db.add(Command(id=uid(),item_id=row.id,actor_id=actor.telegram_id,request_key=body.request_key,payload_hash=digest,result=result))
    return result


@router.post('/items/{item_id}/assign')
def assign(item_id:str,b:Action,actor=Depends(deps.crm_actor)):
    with deps.Session.begin() as db:return act(db,actor,item_id,b,'assign')


@router.post('/items/{item_id}/cancel')
def cancel(item_id:str,b:Action,actor=Depends(deps.crm_actor)):
    with deps.Session.begin() as db:return act(db,actor,item_id,b,'cancel')


@router.post('/items/{item_id}/retry')
def retry(item_id:str,b:Action,actor=Depends(deps.crm_actor)):
    with deps.Session.begin() as db:return act(db,actor,item_id,b,'retry')


@router.get('/items/{item_id}/attachments/{index}')
def attachment(item_id:str,index:int,actor=Depends(deps.crm_actor)):
    with deps.Session() as db:
        row=service.get_item(db,actor,item_id);attachments=(row.normalized or {}).get('attachments',[])
        if index<0 or index>=len(attachments):raise HTTPException(404,'Вложение не найдено')
        a=attachments[index]
        try:path=media.local(a)
        except FileNotFoundError:raise HTTPException(404,'Вложение ещё не загружено')
        name=str(a.get('name') or 'attachment').replace('\\','/').rsplit('/',1)[-1].replace('\r','').replace('\n','') or 'attachment'
        return FileResponse(path,filename=name,media_type='application/octet-stream',headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})
