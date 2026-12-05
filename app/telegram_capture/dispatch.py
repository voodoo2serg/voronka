import hashlib
from sqlalchemy import select
from fastapi import HTTPException
from app.db import Outbox, now
from app.crm_service import uid
from .auth import enabled, claim, binding_actor, projects
from .models import Bot, Binding, Receipt, Item
from . import bot


def dispatch(db,connection,raw):
    if connection.platform!='telegram':return False
    query=raw.get('callback_query') or {};m=query.get('message') or raw.get('message') or {}
    user=query.get('from') or m.get('from') or {};tid=user.get('id');chat=m.get('chat') or {}
    if chat.get('type')!='private' or not isinstance(tid,int) or tid<=0 or str(chat.get('id'))!=str(tid):return False
    text=str(m.get('text') or '') if not query else ''
    data=str(query.get('data') or '')
    special=data.startswith('sc:') or text.split(' ',1)[0] in ('/crm','/crm_off','/crm_done','/crm_new') or text.startswith('/start scap_')
    if text.startswith('/') and not special:return False
    if query and not data.startswith('sc:'):return False
    b=db.scalar(select(Binding).where(Binding.connection_id==connection.id,Binding.telegram_id==tid).with_for_update())
    forwarded=bool(m.get('forward_origin') or m.get('forward_from') or m.get('forward_sender_name') or m.get('contact'))
    capture=bool(b and ((b.work_mode and (forwarded or (b.context or {}).get('action') in ('name','search','note','copy'))) or (not b.active and forwarded)))
    if not special and not capture:return False
    # Never put staff updates into the legacy customer Inbox, including during rollback.
    delivery=str(raw.get('update_id',''))
    if not delivery or len(delivery)>100:raise HTTPException(400,'Неизвестный номер события')
    receipt_key=connection.id+':'+delivery
    if db.get(Receipt,receipt_key):return True
    db.add(Receipt(id=receipt_key));db.flush()
    if query.get('id'):
        db.add(Outbox(id=uid(),connection_id=connection.id,chat_id=str(tid),payload={'type':'ack','callback_id':query['id']}))
    def reject(message):
        db.add(Outbox(id=uid(),connection_id=connection.id,chat_id=str(tid),payload={'type':'text','text':message,'_capture_staff_notice':True}))
    cfg=db.get(Bot,connection.id)
    if not enabled() or not cfg or not cfg.enabled:
        reject('Приём пересылок пока выключен. Настройки доступны в CRM.');return True
    try:
        with db.begin_nested():
            if text.startswith('/start scap_'):
                # Bound attempts by provider identity without persisting the secret in raw events.
                from app.auth import cache
                key='capture-link:'+connection.id+':'+str(tid)
                count=cache.incr(key)
                if count==1:cache.expire(key,300)
                if count>10:raise HTTPException(429,'Слишком много попыток. Попробуйте позже')
                b=claim(db,connection.id,text[len('/start scap_'):],tid);bot.menu(db,b);return True
            if not b:reject('Подключите свой Telegram через CRM → Подключения → Приём пересылок.');return True
            actor=binding_actor(db,b)
            if text=='/crm':b.work_mode=True;bot.menu(db,b);return True
            if text=='/crm_off':b.work_mode=False;b.context={};bot.say(db,b,'Режим участника. Для работы с CRM отправьте /crm.');return True
            if text=='/crm_done':b.context={};bot.say(db,b,'Пакет завершён.');return True
            if data.startswith('sc:'):bot.handle_callback(db,b,data);return True
            if text=='/crm_new':bot.context(b,action='copy');bot.say(db,b,'Пришлите текст или контакт для сохранения.');return True
            if not forwarded and bot.handle_text(db,b,text):return True
            pid=b.project_id if b.project_id in projects(db,actor,connection.id) else None
            row=Item(id=uid(),connection_id=connection.id,update_id=delivery,binding_id=b.id,staff_id=b.staff_id,raw=raw,project_id=pid)
            continuation=(b.context or {}).get('continuation')
            if continuation and continuation.get('expires_at','')>=now().isoformat():
                row.normalized={'continuation':continuation}
            db.add(row);db.flush()
    except HTTPException as error:
        reject(str(error.detail))
    return True
