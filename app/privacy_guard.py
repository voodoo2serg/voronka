"""Durable intake suppression. A queued deletion is already a hold, never consent."""
import hashlib
from fastapi import HTTPException
from sqlalchemy import select,text
from app.crm_models import IntegrationInbox,ContactPoint,Consent,Profile,OidcLink,PersonLink
from app.crm_service import uid,audit
from app.db import now

def tokens(*,email='',subject='',external_id=''):
    result=[]
    for kind,value in [('email',email.strip().lower()),('subject',subject.strip()),('subject',external_id.strip())]:
        if value:result.append(hashlib.sha256((kind+':'+value).encode()).hexdigest())
    return sorted(set(result))

def lock(db,keys):
    if db.get_bind().dialect.name=='postgresql':
        for key in sorted(set(keys)):
            db.execute(text('SELECT pg_advisory_xact_lock(:key)'),{'key':int.from_bytes(bytes.fromhex(key)[:8],signed=True)})

def request_tokens(row):
    data=row.payload.get('data',row.payload)
    return tokens(email=str(data.get('email') or ''),subject=str(data.get('user_id') or ''),external_id=str(data.get('external_id') or ''))

def assert_allowed(db,*,email='',subject='',external_id=''):
    keys=tokens(email=email,subject=subject,external_id=external_id)
    lock(db,keys)
    for key in keys:
        if db.scalar(select(IntegrationInbox.id).where(IntegrationInbox.source=='privacy_tombstone',IntegrationInbox.event_key==key)):
            raise HTTPException(410,'Контакт отозван; позднее событие не применяется')
    for row in db.scalars(select(IntegrationInbox).where(IntegrationInbox.kind=='subject.delete',IntegrationInbox.state.in_(['pending_review','revoked']))):
        if set(keys).intersection(request_tokens(row)):
            raise HTTPException(410,'Запрос удаления блокирует повторное создание контакта')

def decide(db,row,decision,actor):
    if decision not in {'revoke','retain'}:raise HTTPException(422,'Выберите отзыв или сохранение')
    keys=request_tokens(row);lock(db,keys)
    if row.kind!='subject.delete':raise HTTPException(422,'Это не запрос удаления')
    if row.state!='pending_review':
        if row.state==('revoked' if decision=='revoke' else 'retained'):return row
        raise HTTPException(409,'Решение уже принято; повторный отзыв не восстанавливает контакт')
    if decision=='revoke':
        for key in keys:
            if not db.scalar(select(IntegrationInbox.id).where(IntegrationInbox.source=='privacy_tombstone',IntegrationInbox.event_key==key)):
                db.add(IntegrationInbox(id=uid(),source='privacy_tombstone',event_key=key,kind='privacy.revoked',state='applied',payload={'request_id':row.id,'decided_at':now().isoformat()}))
        # Preserve financial/audit history; stop matching profiles and revoke all channel permissions.
        people=set()
        for cp in db.scalars(select(ContactPoint)):
            if cp.channel=='email' and set(tokens(email=cp.normalized_value)).intersection(keys):
                people.add(cp.person_id)
        for link in db.scalars(select(OidcLink)):
            if set(tokens(subject=link.subject)).intersection(keys):people.add(link.person_id);link.provisioning_status='revoked'
        # A reconsent subject belongs to one fresh service request. A later
        # subject-only revocation must also stop that request, never just OIDC.
        for link in db.scalars(select(PersonLink).where(PersonLink.service=='crm_reconsent')):
            if set(tokens(subject=link.native_id)).intersection(keys):people.add(link.person_id)
        for profile in db.scalars(select(Profile).where(Profile.person_id.in_(people))):profile.stopped=True
        # Cover legacy identities too: a missing service permission otherwise
        # soft-allows an already queued messenger reply in the delivery guard.
        from app.db import Identity,Contact,Connection
        from app.crm_models import Person
        from app.person_graph import upsert_contact_point
        for identity in db.scalars(select(Identity).join(Contact,Identity.contact_id==Contact.id).where(Contact.person_id.in_(people))):
            contact=db.get(Contact,identity.contact_id);connection=db.get(Connection,identity.connection_id)
            if connection:
                upsert_contact_point(db,db.get(Person,contact.person_id),channel=connection.platform,
                    value=identity.chat_id,connection_id=identity.connection_id,identity_id=identity.id)
        db.flush()
        for point in db.scalars(select(ContactPoint).where(ContactPoint.person_id.in_(people))):
            for purpose in ('service','marketing','transactional','analytics'):
                consent=db.scalar(select(Consent).where(Consent.contact_point_id==point.id,Consent.purpose==purpose))
                if consent is None:
                    consent=Consent(id=uid(),contact_point_id=point.id,purpose=purpose,
                        evidence='privacy:'+row.id,status='revoked')
                    db.add(consent)
                consent.status='revoked';consent.revoked_at=now()
        row.state='revoked'
    else:row.state='retained'
    audit(db,actor,'privacy.decision',request_id=row.id,decision=decision)
    return row
