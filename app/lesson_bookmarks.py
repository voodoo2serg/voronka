"""Playback bookmarks are navigation state, never academic results or completion."""
import hashlib,math
from fastapi import HTTPException
from sqlalchemy import select
from app.crm_models import IntegrationInbox
from app.db import now,Project
from app.crm_service import uid
from app.course_workspace import learner_resource


def key(value,workspace_id,publication_id,lesson_id,asset_id):
    raw='\0'.join([value['issuer'],value['subject'],workspace_id,publication_id,lesson_id,asset_id])
    return hashlib.sha256(raw.encode()).hexdigest()


def get(db,value,workspace_id,publication_id,lesson_id,asset_id):
    record=db.scalar(select(IntegrationInbox).where(IntegrationInbox.source=='lesson-bookmark',IntegrationInbox.event_key==key(value,workspace_id,publication_id,lesson_id,asset_id)))
    return {'position':record.payload['position'],'updated_at':record.payload['updated_at']} if record else None


def save(db,value,body):
    fields=['workspace_id','publication_id','lesson_id','asset_id']
    if any(not isinstance(body.get(f),str) or not 1<=len(body[f])<=64 for f in fields):raise HTTPException(422,'Выберите материал урока')
    position=body.get('position');duration=body.get('duration')
    if any(isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v) for v in [position,duration]) or not 0<=position<=duration<=7*24*3600:
        raise HTTPException(422,'Некорректная позиция видео')
    pid,reference=learner_resource(db,value,*(body[f] for f in fields))
    if not reference['content_type'].startswith(('video/','audio/')):raise HTTPException(422,'Позиция сохраняется только у видео и аудио')
    db.scalar(select(Project).where(Project.id==pid).with_for_update())
    event_key=key(value,*(body[f] for f in fields))
    row=db.scalar(select(IntegrationInbox).where(IntegrationInbox.source=='lesson-bookmark',IntegrationInbox.event_key==event_key))
    payload={**{f:body[f] for f in fields},'position':round(position,2),'duration':round(duration,2),'updated_at':now().isoformat()}
    if row:row.payload=payload
    else:db.add(IntegrationInbox(id=uid(),source='lesson-bookmark',event_key=event_key,kind='lesson.playback',state='saved',payload=payload))
    return {'saved':True}
