"""Transactional capture assignment. No customer sends, consent changes or funnels."""
import hashlib
from datetime import datetime
from fastapi import HTTPException
from sqlalchemy import select, delete, func, text
from app.db import Admin, Connection, Contact, Identity, Project, now
from app.crm_models import Person, Profile, PersonLink, ContactPoint, Activity
from app.crm_service import uid, audit, manager_scope
from app import inbox_service as inbox
from app.inbox_models import TicketMessage, WorkTicket, TicketRead, TicketCommand
from app.person_graph import resolve_merged_person, ensure_person_for_contact
from .models import Item, Binding, Batch
from .auth import check, binding_actor


def get_item(db, actor, item_id, lock=False):
    q=select(Item).where(Item.id==item_id)
    row=db.scalar(q.with_for_update() if lock else q)
    if not row: raise HTTPException(404,'Пересылка не найдена')
    if actor.role!='owner':
        check(db,actor,row.connection_id,row.project_id)
        if not row.project_id and row.staff_id!=actor.telegram_id: raise HTTPException(404,'Пересылка недоступна')
        if manager_scope(actor):
            assigned=db.scalar(select(Profile.id).where(Profile.person_id==row.person_id,Profile.project_id==row.project_id,Profile.owner_id==actor.telegram_id)) if row.person_id else row.staff_id==actor.telegram_id
            if not assigned:raise HTTPException(404,'Пересылка недоступна')
    return row


def visible_person(db,actor,person_id,project_id):
    p=resolve_merged_person(db,db.get(Person,person_id))
    if not p: raise HTTPException(404,'Клиент не найден')
    if actor.role!='owner' and not db.scalar(select(Person.id).where(Person.id==p.id,inbox.person_scope(db,actor))):
        raise HTTPException(404,'Клиент недоступен в этом проекте')
    return p


def source_candidates(db, external_id):
    if not external_id: return []
    people={}
    for link in db.scalars(select(PersonLink).where(PersonLink.service=='telegram_capture',PersonLink.native_id=='user:'+external_id)):
        p=resolve_merged_person(db,db.get(Person,link.person_id))
        if p: people[p.id]=p
    for c in db.scalars(select(Contact).join(Identity,Identity.contact_id==Contact.id).join(Connection,Connection.id==Identity.connection_id).where(Connection.platform=='telegram',Identity.external_user_id==external_id)):
        p=ensure_person_for_contact(db,c)
        people[p.id]=p
    for cp in db.scalars(select(ContactPoint).where(ContactPoint.channel=='telegram',ContactPoint.normalized_value==external_id,ContactPoint.verified.is_(True))):
        p=resolve_merged_person(db,db.get(Person,cp.person_id))
        if p: people[p.id]=p
    return list(people.values())


def identity_lock(db,external_id):
    if external_id and db.bind.dialect.name=='postgresql':
        k=int.from_bytes(hashlib.sha256(('capture-person:'+external_id).encode()).digest()[:8],'big',signed=True)
        db.execute(text('select pg_advisory_xact_lock(:key)'),{'key':k})


def assign(db,actor,row,*,project_id,person_id='',name='',direction='inbound',topic='',automatic=False):
    check(db,actor,row.connection_id,project_id)
    if direction not in ('inbound','outbound'): raise HTTPException(422,'Выберите направление переписки')
    if direction=='outbound' and not person_id and not name.strip():raise HTTPException(422,'Выберите получателя своего ответа')
    n=row.normalized;external_id=n.get('author_id','') if direction=='inbound' else ''
    identity_lock(db,external_id)
    if person_id:
        person=visible_person(db,actor,person_id,project_id)
    else:
        candidates=source_candidates(db,external_id)
        if len(candidates)>1: raise HTTPException(409,'Найдено несколько связей. Выберите клиента')
        if candidates:
            person=visible_person(db,actor,candidates[0].id,project_id)
        else:
            name=(name or n.get('author_name','')).strip()
            if not name or len(name)>200: raise HTTPException(422,'Укажите имя нового контакта')
            if direction=='outbound' and automatic: raise HTTPException(422,'Выберите получателя своего ответа')
            person=Person(id=uid(),display_name=name,lifecycle_stage='provisional',extra={})
            db.add(person);db.flush()
            if external_id:
                db.add(PersonLink(id=uid(),person_id=person.id,service='telegram_capture',native_id='user:'+external_id,verified_by='telegram_origin'))
                # Source identity is factual, but forwarding grants no delivery permission.
                db.add(ContactPoint(id=uid(),person_id=person.id,channel='telegram',raw_value=external_id,normalized_value=external_id,
                    address_hash=hashlib.sha256(('telegram:'+external_id).encode()).hexdigest(),verified=False,reachable=False,connection_id=row.connection_id))
    db.scalar(select(Person).where(Person.id==person.id).with_for_update())
    if external_id and not source_candidates(db,external_id):
        # An explicit staff assignment can establish a factual source link, not consent.
        db.add(PersonLink(id=uid(),person_id=person.id,service='telegram_capture',native_id='user:'+external_id,verified_by='staff_assignment'))
        db.flush()
    profile=db.scalar(select(Profile).where(Profile.person_id==person.id,Profile.project_id==project_id))
    if profile and manager_scope(actor) and profile.owner_id!=actor.telegram_id: raise HTTPException(404,'Клиент недоступен')
    if not profile:
        contact=db.scalar(select(Contact).where(Contact.person_id==person.id).order_by(Contact.created_at,Contact.id))
        if not contact:
            contact=Contact(id=uid(),person_id=person.id);db.add(contact);db.flush()
        profile=Profile(id=uid(),contact_id=contact.id,person_id=person.id,project_id=project_id,name=person.display_name,
            source='telegram_capture',owner_id=actor.telegram_id,extra={})
        db.add(profile);db.flush()
    old={'person_id':row.person_id,'project_id':row.project_id,'ticket_id':row.ticket_id,'direction':row.direction}
    if row.message_id:
        message=db.get(TicketMessage,row.message_id)
        if message:
            old_ticket=db.get(WorkTicket,message.ticket_id)
            db.delete(message);db.flush()
            remaining=db.scalar(select(func.count()).select_from(TicketMessage).where(TicketMessage.ticket_id==old_ticket.id))
            if not remaining and not db.scalar(select(TicketCommand.id).where(TicketCommand.ticket_id==old_ticket.id).limit(1)):
                db.execute(delete(TicketRead).where(TicketRead.ticket_id==old_ticket.id));db.delete(old_ticket);db.flush()
            elif remaining:
                old_ticket.last_activity_at=db.scalar(select(func.max(TicketMessage.occurred_at)).where(TicketMessage.ticket_id==old_ticket.id))
                old_ticket.revision+=1
    if row.activity_id:
        a=db.get(Activity,row.activity_id)
        if a: db.delete(a)
    topic='capture:'+topic if topic else 'telegram_capture'
    existing=db.scalar(select(WorkTicket).where(WorkTicket.person_id==person.id,WorkTicket.project_id==project_id,WorkTicket.category=='communication',WorkTicket.topic==topic))
    last_original=db.scalar(select(func.max(TicketMessage.occurred_at)).where(TicketMessage.ticket_id==existing.id)) if existing else None
    prior_state=existing.state if existing else None
    at=datetime.fromisoformat(n['original_sent_at']) if n.get('original_sent_at') else inbox.aware(row.received_at)
    payload={'capture_id':row.id,'operator_id':row.staff_id,'received_at':inbox.aware(row.received_at).isoformat(),
        'origin':n.get('origin',{}),'attachments':[{k:v for k,v in a.items() if k not in ('path','file_id')} for a in n.get('attachments',[])],'batch_id':row.batch_id,'external_recorded':True}
    ticket=inbox.append(db,person_id=person.id,project_id=project_id,category='communication',topic=topic,
        subject='Переписка · '+(person.display_name or 'Клиент'),source_key='tg_capture:'+row.connection_id+':'+row.update_id,
        source_type='telegram_capture',source_id=row.id,direction=direction,channel='telegram',body=n.get('body',''),at=at,
        contact_id=profile.contact_id,delivery='external_recorded',payload=payload)
    if last_original and at<inbox.aware(last_original): ticket.state=prior_state
    elif direction=='inbound' and inbox.configuration(db)['value'].get('reopen_on_inbound',True): ticket.state='reply'
    elif direction=='outbound' and ticket.state in ('new','reply'): ticket.state='waiting'
    ticket.last_activity_at=max(inbox.aware(ticket.last_activity_at),inbox.aware(row.received_at))
    row.person_id=person.id;row.project_id=project_id;row.ticket_id=ticket.id;row.direction=direction;row.state='saved';row.error='';row.revision+=1
    row.message_id=db.scalar(select(TicketMessage.id).where(TicketMessage.source_key=='tg_capture:'+row.connection_id+':'+row.update_id))
    a=Activity(id=uid(),profile_id=profile.id,actor_id=actor.telegram_id,kind='telegram_capture',channel='telegram',
        outcome='Клиент → нам' if direction=='inbound' else 'Мы → клиенту',body=n.get('body',''),created_at=at)
    db.add(a);row.activity_id=a.id
    if row.batch_id:
        batch=db.get(Batch,row.batch_id)
        if batch and not batch.person_id: batch.person_id=person.id;batch.project_id=project_id
    audit(db,actor,'capture.assigned',capture_id=row.id,previous=old,person_id=person.id,project_id=project_id,direction=direction)
    db.flush()
    return ticket


def view(db,row):
    n=row.normalized or {};p=db.get(Person,row.person_id) if row.person_id else None
    project=db.get(Project,row.project_id) if row.project_id else None;c=db.get(Connection,row.connection_id)
    return {'id':row.id,'connection_id':row.connection_id,'project_id':row.project_id,'person_id':row.person_id,
        'project_name':project.name if project else 'Проект не выбран','bot_name':c.name if c else 'Telegram',
        'client_name':p.display_name if p else '', 'ticket_id':row.ticket_id,'direction':row.direction,'state':row.state,
        'revision':row.revision,'error':row.error,'staff_id':row.staff_id,'received_at':row.received_at,
        'original_sent_at':n.get('original_sent_at'),'body':n.get('body',''),'author_name':n.get('author_name',''),
        'source_kind':(n.get('origin') or {}).get('type','copy'),'batch_id':row.batch_id,
        'attachments':[{k:v for k,v in a.items() if k not in ('file_id','path')} for a in n.get('attachments',[])]}
