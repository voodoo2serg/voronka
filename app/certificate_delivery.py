"""Certificate notifications use the existing durable transport, never a campaign."""
from fastapi import HTTPException
from sqlalchemy import select
from app.db import Admin,Connection,Identity,Outbox,Project
from app.crm_models import Profile,IntegrationInbox
from app.crm_service import get_profile,project_access,uid
from app import course_launch,person_graph


def recipient(db,admin,row,connection_id):
    pid=row.payload.get('project_id')
    project_access(db,admin,pid)
    profile=get_profile(db,admin,row.profile_id)
    connection=db.get(Connection,connection_id)
    if not connection or not connection.active or connection.platform!='telegram' or connection.role!='bot' or connection.project_id!=pid:
        raise HTTPException(404,'Выберите Telegram-бота этого проекта')
    if admin.role!='owner' and connection.id not in admin.connection_ids:raise HTTPException(403,'Нет доступа к этому боту')
    if profile.project_id!=pid or profile.person_id!=row.payload.get('person_id') or not course_launch.certificate_available(db,row):
        raise HTTPException(409,'Сертификат или его получатель больше недоступен')
    if profile.stopped:raise HTTPException(409,'Получатель отказался от сообщений')
    from app.privacy_guard import assert_allowed
    if profile.email:assert_allowed(db,email=profile.email)
    allowed,_=person_graph.send_allowed(db,person_id=profile.person_id,channel='telegram',purpose='service',connection_id=connection.id)
    if not allowed:raise HTTPException(409,'Сервисные сообщения на этот контакт отключены')
    identities=list(db.scalars(select(Identity).where(Identity.contact_id==profile.contact_id,Identity.connection_id==connection.id)))
    if len(identities)!=1:raise HTTPException(409,'Участник должен сначала открыть личный диалог с этим ботом')
    identity=identities[0]
    # Telegram private chat id equals the numeric user id; a group is not an address for a personal document.
    if not identity.chat_id.isdigit() or identity.chat_id!=identity.external_user_id or int(identity.chat_id)<=0:
        raise HTTPException(409,'Нужен подтверждённый личный диалог с ботом, а не группа')
    return identity


def queue_telegram(db,admin,row,connection_id):
    identity=recipient(db,admin,row,connection_id)
    db.scalar(select(Project).where(Project.id==row.payload['project_id']).with_for_update())
    key='certificate-telegram:'+row.id+':'+connection_id
    prior=db.scalar(select(IntegrationInbox).where(IntegrationInbox.source=='certificate-telegram',IntegrationInbox.event_key==key))
    if prior:
        delivery=db.get(Outbox,prior.payload['outbox_id'])
        return {'outbox_id':delivery.id,'state':delivery.status,'duplicate':True}
    text='Ваш сертификат «'+row.payload.get('course_title','Курс')+'» готов.\nОткройте раздел сертификатов в личном кабинете: https://solo-pr.ru/account\nВойдите с адресом, который указали при обучении.'
    delivery=Outbox(id=uid(),connection_id=connection_id,identity_id=identity.id,chat_id=identity.chat_id,
        payload={'type':'text','text':text,'_certificate_id':row.id,'_certificate_actor_id':admin.telegram_id})
    db.add(delivery);db.flush()
    db.add(IntegrationInbox(id=uid(),source='certificate-telegram',event_key=key,kind='certificate.delivery',state='queued',profile_id=row.profile_id,
        payload={'certificate_id':row.id,'outbox_id':delivery.id,'project_id':row.payload['project_id']}))
    return {'outbox_id':delivery.id,'state':'pending','duplicate':False}


def validate(db,delivery):
    if not delivery.payload.get('_certificate_id'):return True
    try:
        admin=db.get(Admin,delivery.payload.get('_certificate_actor_id'))
        row=db.get(IntegrationInbox,delivery.payload['_certificate_id'])
        if not admin or not admin.active or not row or row.source!='certificates':return False
        identity=recipient(db,admin,row,delivery.connection_id)
        return identity.id==delivery.identity_id and identity.chat_id==delivery.chat_id
    except HTTPException:return False


def state(db,row):
    deliveries=list(db.scalars(select(IntegrationInbox).where(IntegrationInbox.source=='certificate-telegram',IntegrationInbox.payload['certificate_id'].as_string()==row.id)))
    return [{'connection_id':db.get(Outbox,d.payload['outbox_id']).connection_id,'state':db.get(Outbox,d.payload['outbox_id']).status} for d in deliveries]
