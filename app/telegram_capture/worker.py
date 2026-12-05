import copy
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from datetime import timedelta
from sqlalchemy import select
from fastapi import HTTPException
from app.db import Connection, now
from app.crm_service import uid
from app.inbox_models import TicketMessage
from .auth import enabled, binding_actor
from .models import Item, Binding, Bot, Batch
from .normalize import normalize
from .service import assign
from . import bot, media

_media_pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='capture-media')
_media_job=None


def tick(Session):
    if not enabled():return False
    with Session.begin() as db:
        # A separate table means old customer workers cannot consume these updates.
        row=db.scalar(select(Item).join(Bot,Bot.connection_id==Item.connection_id).where(
            Item.state=='received',Item.available_at<=now(),Bot.enabled.is_(True)).order_by(Item.received_at,Item.id).with_for_update(skip_locked=True).limit(1))
        if not row:return False
        row.attempts+=1
        try:
            with db.begin_nested():
                b=db.scalar(select(Binding).where(Binding.id==row.binding_id).with_for_update());actor=binding_actor(db,b)
                n=normalize(row.raw);continuation=(row.normalized or {}).get('continuation');row.normalized=n
                row.media_pending=bool(n.get('attachments'))
                if n.get('media_group_id'):
                    source=row.connection_id+':'+str(b.telegram_id)+':'+n['media_group_id']
                    batch=db.scalar(select(Batch).where(Batch.source_key==source))
                    if not batch:
                        batch=Batch(id=uid(),binding_id=b.id,source_key=source);db.add(batch);db.flush()
                    row.batch_id=batch.id
                    if batch.person_id:continuation={'person_id':batch.person_id,'project_id':batch.project_id,'direction':row.direction}
                is_staff=bool(n.get('author_id') and db.scalar(select(Binding.id).where(Binding.telegram_id==int(n['author_id'])).limit(1)))
                row.direction='outbound' if is_staff else 'inbound'
                row.state='needs_assignment';row.revision+=1
                if continuation:
                    try:
                        with db.begin_nested():
                            assign(db,actor,row,project_id=continuation['project_id'],person_id=continuation['person_id'],direction=continuation.get('direction',row.direction))
                    except HTTPException:pass
                elif row.project_id and n.get('author_id') and not is_staff:
                    try:
                        with db.begin_nested():assign(db,actor,row,project_id=row.project_id,direction='inbound',automatic=True)
                    except HTTPException:
                        # Ambiguity is a normal operator decision, not a lost update.
                        pass
                bot.item_menu(db,b,row)
        except HTTPException:
            row.state='failed';row.error='operator_access_changed';row.revision+=1
        except Exception as error:
            row.error=type(error).__name__
            row.available_at=now()+timedelta(seconds=min(300,2**row.attempts))
            if row.attempts>=5:row.state='failed'
    return True


def media_tick(Session):
    global _media_job
    if not enabled():return False
    # Network I/O must not stall existing customer funnels, timers or acknowledgements.
    if _media_job:
        future,item_id,index=_media_job
        if not future.done():return False
        try:state=future.result()
        except Exception as error:state={'state':'failed','error':str(error) if isinstance(error,ValueError) else type(error).__name__}
        with Session.begin() as db:
            row=db.scalar(select(Item).where(Item.id==item_id).with_for_update())
            if row:
                try:binding_actor(db,db.get(Binding,row.binding_id))
                except HTTPException:state={'state':'failed','error':'operator_access_changed'}
                n=copy.deepcopy(row.normalized);n['attachments'][index]={**n['attachments'][index],**state};n['attachments'][index].pop('lease_until',None);row.normalized=n
                row.media_pending=any(a.get('state') in ('pending','loading') for a in n['attachments'])
                if row.message_id:
                    message=db.get(TicketMessage,row.message_id)
                    if message:message.payload={**message.payload,'attachments':[{k:v for k,v in a.items() if k not in ('path','file_id')} for a in n['attachments']]}
        _media_job=None
        return True
    # A loading lease survives restarts; an interrupted download is retried in place.
    with Session.begin() as db:
        rows=db.scalars(select(Item).join(Bot,Bot.connection_id==Item.connection_id).where(
            Item.media_pending.is_(True),Item.state.in_(['saved','needs_assignment']),Bot.enabled.is_(True)).order_by(Item.received_at).with_for_update(skip_locked=True).limit(50))
        for row in rows:
            for index,a in enumerate((row.normalized or {}).get('attachments',[])):
                if a.get('state')!='pending' and not (a.get('state')=='loading' and a.get('lease_until','')<now().isoformat()):continue
                n=copy.deepcopy(row.normalized)
                try:
                    binding_actor(db,db.get(Binding,row.binding_id))
                except HTTPException:
                    n['attachments'][index]={**a,'state':'failed','error':'operator_access_changed'};row.normalized=n
                    row.media_pending=any(v.get('state') in ('pending','loading') for v in n['attachments']);return True
                c=db.get(Connection,row.connection_id)
                n['attachments'][index]={**a,'state':'loading','lease_until':(now()+timedelta(minutes=3)).isoformat()};row.normalized=n
                future=_media_pool.submit(media.download,SimpleNamespace(token_env=c.token_env),row.id,index,copy.deepcopy(a))
                _media_job=(future,row.id,index)
                return True
    return False


def validate_staff_send(db,outbox):
    bid=(outbox.payload or {}).get('_capture_staff_binding')
    if not bid:return True
    try:
        b=db.get(Binding,bid);binding_actor(db,b)
        return str(b.telegram_id)==str(outbox.chat_id)
    except HTTPException:return False
