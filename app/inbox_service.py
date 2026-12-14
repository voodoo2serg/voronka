"""Ticket projection over existing contacts, messages and business events. No network I/O."""
from datetime import timedelta,timezone
import hashlib,json,os
from uuid import uuid5,NAMESPACE_URL
from sqlalchemy import select,exists,and_,or_,func,text
from fastapi import HTTPException
from app.db import now,Contact,Connection,Identity,Event,Outbox,Project,Admin
from app.crm_models import Person,Profile,Interaction,Communication,Account
from app.crm_service import uid,project_ids,manager_scope
from app.inbox_models import WorkTicket,TicketMessage,TicketRead,TicketConfiguration

COLUMNS=[{'id':'new','name':'Новые'},{'id':'reply','name':'Нужен ответ'},{'id':'working','name':'В работе'},{'id':'waiting','name':'Ждём человека'},{'id':'done','name':'Завершено'}]
DEFAULT_CONFIG={'columns':COLUMNS,'colors':{'communication':'#A34B39','technical':'#8A9B80'},'reopen_on_inbound':True,'default_owner':None}
TECH_KINDS={'certificate.issued':'Выдан сертификат','certificate.delivery':'Доставка сертификата','diagnostic.completed':'Заполнена анкета','diagnostic.contact_verified':'Подтверждён контакт анкеты','deal.paid':'Поступила оплата','access.granted':'Открыт доступ','access.revoked':'Отозван доступ','learning.completed':'Завершено обучение','learning.progress':'Обновлён прогресс','order.catalog_accepted':'Подтверждены условия услуги'}
EVENT_KINDS=('message.received','message.sent','message.failed','message.unknown','manager.message_queued')
def enabled():return os.getenv('INBOX_BOARD_ENABLED','0')=='1'
def require_enabled():
    if not enabled():raise HTTPException(404,'Доска обращений пока выключена')
def aware(dt):return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt
def configuration(db):
    row=db.get(TicketConfiguration,'team');return {'revision':row.revision if row else 0,'value':row.value if row else DEFAULT_CONFIG}
def key(value):return hashlib.sha256(value.encode()).hexdigest()

def append(db,*,person_id,project_id,category,topic,subject,source_key,source_type,source_id,direction,channel,body,at=None,contact_id=None,identity_id=None,delivery='recorded',payload=None,ticket=None):
    at=aware(at or now())
    # Person lock serializes source replay, first ticket creation and sequence allocation.
    person=db.scalar(select(Person).where(Person.id==person_id).with_for_update())
    if not person:return None
    prior=db.scalar(select(TicketMessage).where(TicketMessage.source_key==source_key))
    if prior:
        if delivery!=prior.delivery:prior.delivery=delivery
        return db.get(WorkTicket,prior.ticket_id)
    tid=str(uuid5(NAMESPACE_URL,'solo-inbox:'+json.dumps([person_id,project_id,category,topic],ensure_ascii=False)))
    # A caller may have loaded the ticket before waiting for the Person lock.
    # Refresh it under the lock, including forced threads used by automated replies.
    t=db.scalar(select(WorkTicket).where(WorkTicket.id==ticket.id if ticket else WorkTicket.id==tid).with_for_update().execution_options(populate_existing=True))
    fresh=t is None
    if fresh:
        profile=db.scalar(select(Profile).where(Profile.person_id==person_id,Profile.project_id==project_id)) if project_id else None
        t=WorkTicket(id=tid,person_id=person_id,project_id=project_id,contact_id=contact_id,identity_id=identity_id,category=category,topic=topic[:240],subject=subject[:300],state='reply' if direction=='inbound' else 'new',owner_id=profile.owner_id if profile else None,message_seq=0,revision=1,created_at=at,last_activity_at=at)
        db.add(t);db.flush()
    t.message_seq+=1;t.revision+=1
    if at<aware(t.created_at):t.created_at=at
    current=at>=aware(t.last_activity_at)
    if current:
        t.last_activity_at=at
        if direction=='inbound' and configuration(db)['value'].get('reopen_on_inbound',True):t.state='reply'
        elif direction=='outbound' and t.state in ('new','reply'):t.state='waiting'
    if not t.identity_id and identity_id:t.identity_id=identity_id
    db.add(TicketMessage(id=uid(),ticket_id=t.id,source_key=source_key,source_type=source_type,source_id=source_id,sequence=t.message_seq,direction=direction,channel=channel,body=body[:200000],delivery=delivery,payload=payload or {},occurred_at=at))
    db.flush();return t

def identity_person(db,identity):
    from app.person_graph import ensure_person_for_contact
    contact=db.scalar(select(Contact).where(Contact.id==identity.contact_id).with_for_update())
    return ensure_person_for_contact(db,contact,identity.name)

def project_for_identity(db,identity):
    connection=db.get(Connection,identity.connection_id);return connection.project_id if connection else None

def on_outbox(db,row,ticket_id=None):
    if not enabled() or (row.payload or {}).get('type')=='ack':return
    if not row.identity_id:
        profile=db.get(Profile,(row.payload or {}).get('_course_code_profile_id')) if row.payload.get('_course_code_profile_id') else None
        connection=db.get(Connection,row.connection_id)
        if not profile or not profile.person_id or not connection or connection.platform!='email' or connection.project_id!=profile.project_id:return
        return append(db,person_id=profile.person_id,project_id=profile.project_id,category='communication',topic='email:'+profile.id+':'+connection.id,
            subject='Письмо с кодом · '+(profile.name or 'Участник'),source_key='outbox:'+row.id,source_type='outbox',source_id=row.id,direction='outbound',channel='email',
            body=str(row.payload.get('text') or 'Отправка персонального кода').replace('{code}','[персональный код]'),at=row.created_at,contact_id=profile.contact_id,delivery=row.status,
            payload={'code_id':row.payload.get('_course_code_id')})
    identity=db.get(Identity,row.identity_id)
    if not identity:return
    p=identity_person(db,identity);c=db.get(Connection,identity.connection_id)
    forced=db.get(WorkTicket,ticket_id or (row.payload or {}).get('_inbox_ticket_id')) if ticket_id or (row.payload or {}).get('_inbox_ticket_id') else None
    from app.telegram_capture.auth import connection_in_project
    if forced and (forced.person_id!=p.id or not connection_in_project(db,c,forced.project_id)):raise HTTPException(409,'Диалог не соответствует получателю')
    topic='identity:'+identity.id+(':run:'+row.run_id if row.run_id else '')
    text=str((row.payload or {}).get('text') or (row.payload or {}).get('caption') or 'Вложение / интерактивное сообщение')
    ticket=append(db,person_id=p.id,project_id=forced.project_id if forced else c.project_id,category='communication',topic=topic,subject='Переписка · '+(identity.name or c.platform),source_key='outbox:'+row.id,source_type='outbox',source_id=row.id,direction='outbound',channel=c.platform,body=text,at=row.created_at,contact_id=identity.contact_id,identity_id=identity.id,delivery=row.status or 'pending',ticket=forced,payload={k:row.payload[k] for k in ('asset_id','type','choices') if k in row.payload})
    if row.status in ('failed','unknown'):
        append(db,person_id=p.id,project_id=c.project_id,category='technical',topic='delivery:'+row.id,subject='Ошибка доставки' if row.status=='failed' else 'Неизвестен результат отправки',source_key='delivery:'+row.id+':'+row.status,source_type='outbox_status',source_id=row.id,direction='system',channel=c.platform,body='Статус: '+row.status+'. Причина: '+str(row.error or 'Нужна сверка с провайдером'),at=row.updated_at,contact_id=identity.contact_id,identity_id=identity.id,payload={'related_ticket_id':ticket.id})
    return ticket

def on_event(db,row):
    if not enabled() or row.kind not in EVENT_KINDS:return
    payload=row.payload or {}
    if payload.get('outbox_id'):
        out=db.get(Outbox,payload['outbox_id']);return on_outbox(db,out) if out else None
    if row.kind!='message.received' or not row.contact_id or not row.connection_id:return
    identity=db.scalar(select(Identity).where(Identity.contact_id==row.contact_id,Identity.connection_id==row.connection_id))
    if not identity:
        # Legacy inbound events may predate Identity creation; preserve them without
        # inventing a reply endpoint or repeatedly blocking the reconciliation batch.
        from app.person_graph import ensure_person_for_contact
        contact=db.get(Contact,row.contact_id);c=db.get(Connection,row.connection_id)
        if not contact or not c:return
        p=ensure_person_for_contact(db,contact,'')
        return append(db,person_id=p.id,project_id=c.project_id,category='communication',topic='legacy-contact:'+contact.id+':'+c.id,subject='Входящее сообщение · '+c.platform,source_key='event:'+row.id,source_type='event',source_id=row.id,direction='inbound',channel=c.platform,body=str(payload.get('text') or payload.get('answer') or 'Входящее сообщение'),at=row.created_at,contact_id=contact.id)
    p=identity_person(db,identity);c=db.get(Connection,row.connection_id)
    return append(db,person_id=p.id,project_id=c.project_id,category='communication',topic='identity:'+identity.id+(':run:'+row.run_id if row.run_id else ''),subject='Переписка · '+(identity.name or c.platform),source_key='event:'+row.id,source_type='event',source_id=row.id,direction='inbound',channel=c.platform,body=str(payload.get('text') or payload.get('answer') or 'Входящее сообщение'),at=row.created_at,contact_id=identity.contact_id,identity_id=identity.id)

def on_interaction(db,row):
    if not enabled() or row.kind not in TECH_KINDS:return
    payload=row.payload or {};body=TECH_KINDS[row.kind];subject=TECH_KINDS[row.kind]
    if row.kind=='deal.paid' and payload.get('sandbox'):subject='Тестовая оплата';body='Тестовая операция, не подтверждение рабочих денег.'
    if row.kind=='diagnostic.completed':
        summary=payload.get('summary') or {};body+=' · '+str(payload.get('cohort') or 'группа не указана')+'\n'+json.dumps(summary,ensure_ascii=False)
    elif payload.get('financial'):body+='\nФакт подтверждён CRM. Финансовые подробности — в заказе.'
    return append(db,person_id=row.person_id,project_id=row.project_id,category='technical',topic='interaction:'+row.id,subject=subject,source_key='interaction:'+row.id,source_type='interaction',source_id=row.id,direction='system',channel=row.channel or 'system',body=body,at=row.occurred_at,payload={k:payload[k] for k in ('diagnostic_id','order_id','payment_id','sandbox') if k in payload})

def on_communication(db,row):
    if not enabled():return
    # The existing SIGNAL contract archives a preview, never fabricate a full body.
    return append(db,person_id=row.person_id,project_id=row.project_id,category='communication',topic='signal:'+str(row.contact_point_id or row.person_id),subject='Переписка · '+(row.channel or 'SIGNAL'),source_key='communication:'+row.id,source_type='communication',source_id=row.id,direction=row.direction or 'outbound',channel=row.channel or 'email',body=row.body_preview or 'Сообщение SIGNAL',at=row.created_at,delivery=row.status,payload={'preview_only':True,'communication_id':row.id,'purpose':row.purpose})

def sync(db,limit=200,recent=True):
    """Bounded resumable reconciliation; source rows remain authoritative and unchanged."""
    if not enabled():return 0
    if db.bind.dialect.name=='postgresql' and not db.scalar(text('select pg_try_advisory_xact_lock(731549207)')):return 0
    did=0
    for Model,prefix,call,where in [(Event,'event:',on_event,Event.kind=='message.received'),(Outbox,'outbox:',on_outbox,Outbox.identity_id.is_not(None)),(Interaction,'interaction:',on_interaction,Interaction.kind.in_(list(TECH_KINDS))),(Communication,'communication:',on_communication,and_(Communication.direction.in_(['inbound','outbound']),Communication.outbox_id.is_(None)))]:
        if Model is Outbox:where=and_(where,or_(Outbox.payload['type'].as_string().is_(None),Outbox.payload['type'].as_string()!='ack'))
        order=[Model.created_at.desc(),Model.id.desc()] if recent else [Model.created_at,Model.id]
        query=select(Model).where(where,~exists(select(TicketMessage.id).where(TicketMessage.source_key==prefix+Model.id))).order_by(*order).limit(limit)
        for row in db.scalars(query):
            if Model is Outbox and (row.payload or {}).get('type')=='ack':continue
            if call(db,row) is not None:did+=1
    # Refresh delivery independently; this is read-only with respect to transports.
    for msg,out in db.execute(select(TicketMessage,Outbox).join(Outbox,Outbox.id==TicketMessage.source_id).where(TicketMessage.source_type=='outbox',TicketMessage.delivery!=Outbox.status).limit(limit)):
        on_outbox(db,out)
    for msg,comm in db.execute(select(TicketMessage,Communication).join(Communication,Communication.id==TicketMessage.source_id).where(TicketMessage.source_type=='communication',TicketMessage.delivery!=Communication.status).limit(limit)):
        msg.delivery=comm.status
    return did

def visibility(db,admin):
    projects=project_ids(db,admin)
    expr=WorkTicket.project_id.in_(projects)
    if admin.role=='owner':expr=or_(expr,WorkTicket.project_id.is_(None))
    if manager_scope(admin):expr=and_(expr,or_(WorkTicket.owner_id==admin.telegram_id,exists(select(Profile.id).where(Profile.person_id==WorkTicket.person_id,Profile.project_id==WorkTicket.project_id,Profile.owner_id==admin.telegram_id))))
    return expr

def get_ticket(db,admin,tid,lock=False):
    q=select(WorkTicket).where(WorkTicket.id==tid,visibility(db,admin))
    row=db.scalar(q)
    if not row:raise HTTPException(404,'Обращение недоступно')
    if lock:
        if row.contact_id:db.scalar(select(Contact).where(Contact.id==row.contact_id).with_for_update())
        db.scalar(select(Person).where(Person.id==row.person_id).with_for_update())
        row=db.scalar(q.with_for_update().execution_options(populate_existing=True))
        if not row:raise HTTPException(404,'Обращение недоступно')
    return row

def validate_board_send(db,row):
    """Recheck ACL, current opt-out and exact recipient immediately before a queued send."""
    if not (row.payload or {}).get('_inbox_ticket_id'):return True,'not_board'
    from app.crm_routers.inbox_board import check_recipient
    try:
        actor=db.get(Admin,row.payload.get('_inbox_actor_id'))
        if not actor or not actor.active:raise HTTPException(403,'Сотрудник отключён')
        t=get_ticket(db,actor,row.payload['_inbox_ticket_id'])
        if t.person_id!=row.payload.get('_inbox_person_id'):raise HTTPException(409,'Получатель изменился')
        check_recipient(db,t,db.get(Identity,row.identity_id),row.payload.get('_inbox_purpose','marketing'),need_inbound=row.payload.get('_inbox_purpose')=='service')
        return True,'ok'
    except HTTPException:return False,'inbox_permission_or_recipient_revoked'

def unassigned_person():
    return ~exists(select(Profile.id).join(Project,Project.id==Profile.project_id).where(Profile.person_id==Person.id,or_(Project.system_key.is_(None),Project.system_key!='start')))

def person_scope(db,admin,project_id='',unassigned=False):
    if unassigned:
        if admin.role!='owner':raise HTTPException(403,'Контакты без проекта доступны владельцу')
        return unassigned_person()
    allowed=project_ids(db,admin)
    if project_id and project_id not in allowed:raise HTTPException(404,'Проект недоступен')
    expr=or_(exists(select(Profile.id).where(Profile.person_id==Person.id,Profile.project_id.in_([project_id] if project_id else allowed),Profile.owner_id==admin.telegram_id if manager_scope(admin) else True)),exists(select(WorkTicket.id).where(WorkTicket.person_id==Person.id,visibility(db,admin),WorkTicket.project_id==project_id if project_id else True)))
    if not project_id and admin.role=='owner':expr=or_(expr,unassigned_person())
    return expr

def serialize(db,t,admin):
    p=db.get(Person,t.person_id);project=db.get(Project,t.project_id) if t.project_id else None
    read=db.get(TicketRead,(t.id,admin.telegram_id));last=db.scalar(select(TicketMessage).where(TicketMessage.ticket_id==t.id).order_by(TicketMessage.occurred_at.desc(),TicketMessage.sequence.desc()).limit(1))
    unread=db.scalar(select(func.count()).select_from(TicketMessage).where(TicketMessage.ticket_id==t.id,TicketMessage.sequence>(read.sequence if read else 0),TicketMessage.direction.in_(['inbound','system'])))
    owner=db.scalar(select(Account.login).where(Account.admin_id==t.owner_id)) if t.owner_id else None
    return {c.name:getattr(t,c.name) for c in t.__table__.columns}|{'client_name':p.display_name or 'Клиент без имени','identity_status':p.lifecycle_stage,'project_name':project.name if project else 'Без проекта','unread':unread,'owner_name':owner or ('Сотрудник' if t.owner_id else 'Не назначен'),'last_message':message_payload(last) if last else None,
        'message_count':db.scalar(select(func.count()).select_from(TicketMessage).where(TicketMessage.ticket_id==t.id,TicketMessage.direction.in_(['inbound','outbound'])))}

def message_payload(m):
    return {c.name:getattr(m,c.name) for c in m.__table__.columns if c.name not in ('source_key',)}
