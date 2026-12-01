"""Payment-first course mail and certificate policy over existing CRM records."""
import hashlib
from datetime import timezone
from fastapi import HTTPException
from sqlalchemy import select,func
from app.db import now
from app.crm_models import Payment,Profile,Order,AccessGrant,IntegrationInbox,Person
from app.crm_service import balance,uid

def queue_payment_receipt(db,payment_id,order,profile,financial,suffix=''):
    from app import integrations
    payment=db.get(Payment,payment_id)
    if not payment or payment.order_id!=order.id or payment.kind!='payment' or payment.provider not in ('yookassa','robokassa') or not profile.email:return None
    if any(x in (payment.evidence or '').lower() for x in ('sandbox','тест')):return None
    spec=((order.snapshot or {}).get('catalog') or {}).get('service') or {}
    hints=integrations._product_hints(order)
    steps=str(spec.get('onboarding_text') or '')
    if not steps:
        steps=('Откройте https://lms.solo-pr.ru/ . Если учебного аккаунта ещё нет, выберите регистрацию. Используйте email заказа. Покупка сохранена; повторно платить не нужно.'
            if hints.get('course_id') else 'Организатор свяжется с вами по указанному email для исполнения услуги.')
    def rub(value):
        value=int(value or 0);return f'{value//100},{value%100:02d} RUB'
    eid='payment_received:'+str(payment_id)+(':'+hashlib.sha256(suffix.encode()).hexdigest()[:24] if suffix else '')
    return integrations.enqueue_event(db,destination=integrations.DEST_SIGNAL,kind='payment.received',event_id=eid,correlation_id=order.id,
        payload={'event_id':eid,'event_type':'payment.received','email':profile.email,
            'service':str((order.snapshot or {}).get('name') or 'Оплаченная услуга')[:120],
            'order_id':order.id,'project_id':order.project_id,'payment_amount':rub(payment.amount_minor),
            'remaining_amount':rub(financial.get('balance_minor')),
            'course_start':str(spec.get('starts_at') or 'Дата начала — по условиям заказа'),
            'next_steps':steps[:2000],'source':'voronka'})

def eligible(db,email):
    found=[]
    for profile in db.scalars(select(Profile).where(func.lower(Profile.email)==email.lower())):
        for order in db.scalars(select(Order).where(Order.profile_id==profile.id,Order.state=='open',Order.academic_complete.is_(True))):
            if not balance(db,order)['fully_paid']:continue
            for grant in db.scalars(select(AccessGrant).where(AccessGrant.order_id==order.id,AccessGrant.capability=='certificate.issue')):
                from app.access_policy import access_reasons
                if access_reasons(order,grant,balance(db,order)):continue
                found.append((profile,order,grant))
    return found

def certificate_public(row):
    return {k:row.payload[k] for k in ('certificate_id','number','full_name','course_id','course_title','issued_at')}

def issue(db,email,course_id,full_name):
    candidates=[x for x in eligible(db,email) if x[2].resource==course_id]
    persons={p.person_id for p,o,g in candidates}
    if not candidates:raise HTTPException(403,'Сертификат пока недоступен: проверьте окончание курса и право выдачи у организатора')
    if None in persons or len(persons)!=1:raise HTTPException(409,'Связь участника неоднозначна; обратитесь к организатору')
    profile,order,grant=candidates[0]
    db.scalar(select(Person).where(Person.id==profile.person_id).with_for_update())
    db.scalar(select(Order).where(Order.id==order.id).with_for_update())
    db.refresh(order)
    from app.access_policy import access_reasons
    db.refresh(grant)
    if access_reasons(order,grant,balance(db,order)):
        raise HTTPException(409,'Право на сертификат изменилось; обратитесь к организатору')
    key='certificate:'+hashlib.sha256((profile.person_id+':'+course_id).encode()).hexdigest()
    prior=db.scalar(select(IntegrationInbox).where(IntegrationInbox.source=='certificates',IntegrationInbox.event_key==key))
    if prior:
        if prior.payload['full_name']!=full_name:raise HTTPException(409,'Сертификат уже выдан с другим ФИО. Исправление оформляет организатор с сохранением истории')
        return prior
    ident=uid();issued=now().isoformat()
    row=IntegrationInbox(id=ident,source='certificates',event_key=key,kind='certificate.issued',state='issued',
        profile_id=profile.id,correlation_id=order.id,payload={'certificate_id':ident,'number':'SOLO-'+ident[:8].upper(),
            'person_id':profile.person_id,'project_id':order.project_id,'email':email,
            'full_name':full_name,'course_id':course_id,'course_title':str((order.snapshot or {}).get('name') or 'Курс'),
            'issued_at':issued,'order_id':order.id})
    db.add(row);db.flush()
    from app.person_graph import record_interaction
    record_interaction(db,person_id=profile.person_id,project_id=order.project_id,kind='certificate.issued',direction='system',channel='document',
        source_service='solo_pr',external_event_key='certificate:'+ident,payload=certificate_public(row))
    return row


def ensure_certificate_grant(db,order):
    if (order.snapshot or {}).get('kind')!='course':return
    db.scalar(select(Order).where(Order.id==order.id).with_for_update())
    resource=str(((order.snapshot or {}).get('config') or {}).get('course_id') or '')
    if not resource:
        resources=set(db.scalars(select(AccessGrant.resource).where(AccessGrant.order_id==order.id,AccessGrant.capability.in_(['course.view','course.enter']))))
        if len(resources)!=1:return
        resource=next(iter(resources))
    if not db.scalar(select(AccessGrant.id).where(AccessGrant.order_id==order.id,AccessGrant.resource==resource,AccessGrant.capability=='certificate.issue')):
        db.add(AccessGrant(id=uid(),order_id=order.id,resource=resource,capability='certificate.issue',min_paid_percent=100))
        db.flush()
