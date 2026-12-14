"""Personal code delivery in native Outbox; bearer code is decrypted only for transport."""
from types import SimpleNamespace
from fastapi import HTTPException
from sqlalchemy import select
from app.db import Admin,Connection,Identity,Outbox,Project
from app.crm_models import IntegrationInbox
from app.crm_service import get_profile,project_access,uid,available_identity
from app import course_codes,person_graph,secret_box
from app.communication_templates import render


def recipient(db,admin,code,connection):
    pid=code.payload['project_id'];project_access(db,admin,pid)
    profile=get_profile(db,admin,code.profile_id) if code.profile_id else None
    if not profile:raise HTTPException(409,'Общий код передаётся вручную; для рассылки создайте персональные коды')
    if not connection or not connection.active or connection.project_id!=pid or connection.platform not in {'email','telegram'} or connection.role!='bot':raise HTTPException(404,'Выберите подключение email или Telegram этого проекта')
    if admin.role!='owner' and connection.id not in admin.connection_ids:raise HTTPException(403,'Подключение недоступно')
    course_codes.validate(db,code,profile)
    if profile.stopped:raise HTTPException(409,'Получатель отказался от сообщений')
    if code.kind=='discount':
        identity,reason=available_identity(db,profile,connection.id)
        if not identity:raise HTTPException(409,reason)
    else:
        from app.privacy_guard import assert_allowed
        assert_allowed(db,email=profile.email)
        allowed,reason=person_graph.send_allowed(db,person_id=profile.person_id,channel=connection.platform,purpose='service',connection_id=connection.id)
        if not allowed:raise HTTPException(409,'Сервисные сообщения отключены: '+reason)
        identity=SimpleNamespace(id=None,chat_id=profile.email) if connection.platform=='email' else db.scalar(select(Identity).where(Identity.contact_id==profile.contact_id,Identity.connection_id==connection.id))
        if not identity:raise HTTPException(409,'Участник ещё не начал диалог с этим ботом')
    if connection.platform=='telegram' and (not identity.chat_id.isdigit() or identity.chat_id!=db.get(Identity,identity.id).external_user_id):
        raise HTTPException(409,'Для персонального кода нужен личный диалог с ботом')
    return profile,identity


def prepare(db,admin,pid,bid,body,queue=False):
    project_access(db,admin,pid)
    if queue:db.scalar(select(Project).where(Project.id==pid).with_for_update())
    batch=course_codes.batch_for(db,pid,bid);connection=db.get(Connection,body.connection_id)
    if body.text.count('{code}')!=1 or '\n' in body.title or '\r' in body.title:raise HTTPException(422,'В тексте нужен один {code}; тема вводится одной строкой')
    try:render(body.text.replace('{code}','КОД'));render(body.title)
    except ValueError as exc:raise HTTPException(422,str(exc)) from exc
    result=[]
    for code in course_codes.codes_for(db,bid):
        try:
            profile,identity=recipient(db,admin,code,connection)
            marker='CODE'+uid().replace('-','')
            text=render(body.text.replace('{code}',marker),name=profile.name,course=batch.payload['name']).replace(marker,'{code}')
            title=render(body.title,name=profile.name,course=batch.payload['name'])
            if not queue:result.append({'id':code.id,'name':profile.name,'eligible':True,'text':text.replace('{code}','••••'),'purpose':'marketing' if code.kind=='discount' else 'service'});continue
            key=code.id+':'+connection.id
            previous=db.scalar(select(IntegrationInbox).where(IntegrationInbox.source=='course-code-delivery',IntegrationInbox.event_key==key))
            if previous:
                out=db.get(Outbox,previous.payload['outbox_id'])
                if out.payload['text']!=text or out.payload['subject']!=title:raise HTTPException(409,'Для кода уже подготовлено другое письмо; проверьте историю отправки')
            else:
                out=Outbox(id=uid(),connection_id=connection.id,identity_id=identity.id,chat_id=identity.chat_id,payload={'type':'text','subject':title,'text':text,'_course_code_id':code.id,'_course_code_actor':admin.telegram_id,'_course_code_profile_id':profile.id})
                db.add(out);db.flush()
                db.add(IntegrationInbox(id=uid(),source='course-code-delivery',event_key=key,kind='code.delivery',profile_id=profile.id,correlation_id=bid,payload={'outbox_id':out.id,'project_id':pid}))
            from app.inbox_service import on_outbox
            on_outbox(db,out)
            result.append({'id':code.id,'name':profile.name,'eligible':True,'outbox_id':out.id,'state':out.status})
        except HTTPException as exc:result.append({'id':code.id,'eligible':False,'reason':str(exc.detail)})
    return {'items':result,'queued':sum(r.get('state')=='pending' for r in result),'sent':False}


def allowed(db,row):
    if not row.payload.get('_course_code_id'):return True
    try:
        admin=db.get(Admin,row.payload.get('_course_code_actor'));code=db.get(IntegrationInbox,row.payload['_course_code_id']);connection=db.get(Connection,row.connection_id)
        if not admin or not admin.active or not code or code.source!='course-code':return False
        _,identity=recipient(db,admin,code,connection)
        return identity.id==row.identity_id and identity.chat_id==row.chat_id
    except HTTPException:return False


def resolve(db,payload):
    if not payload.get('_course_code_id'):return payload
    code=db.get(IntegrationInbox,payload['_course_code_id'])
    return {**payload,'text':payload['text'].replace('{code}',secret_box.decrypt_mapping(code.payload['secret'])['code'])}
