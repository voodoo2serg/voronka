import hashlib, os, re, secrets
from datetime import timedelta
from fastapi import HTTPException
from sqlalchemy import select
from app.db import Admin, Connection, now
from app.crm_service import project_ids, uid, audit
from app.inbox_service import aware
from .models import Bot, Binding, ProjectBot, LinkChallenge


def enabled():
    return os.getenv('TELEGRAM_CAPTURE_ENABLED', '0') == '1'


def connection_in_project(db, connection, project_id):
    return connection.project_id == project_id or bool(db.get(ProjectBot, (connection.id, project_id)))


def projects(db, actor, connection_id):
    if not actor or not actor.active or actor.role not in ('owner', 'editor', 'manager'):
        return []
    allowed = set(project_ids(db, actor))
    return [p for p in db.scalars(select(ProjectBot.project_id).where(ProjectBot.connection_id == connection_id)) if p in allowed]


def check(db, actor, connection_id, project_id=None):
    c = db.get(Connection, connection_id)
    allowed = projects(db, actor, connection_id)
    if not c or not c.active or c.platform != 'telegram' or not allowed or project_id and project_id not in allowed:
        raise HTTPException(404, 'Бот или проект недоступен')
    return c


def binding_actor(db, binding):
    actor = db.get(Admin, binding.staff_id) if binding and binding.active else None
    if not actor or not actor.active or actor.role not in ('owner', 'editor', 'manager'):
        raise HTTPException(403, 'Рабочий доступ отключён')
    check(db, actor, binding.connection_id)
    return actor


def challenge(db, actor, connection_id):
    c = check(db, actor, connection_id)
    username = str((c.config or {}).get('username') or '').lstrip('@')
    if not re.fullmatch(r'[A-Za-z0-9_]{5,32}', username):
        raise HTTPException(422, 'В подключении нужно указать имя Telegram-бота')
    # Serialize relinks per staff account; do not assume its primary key is a Telegram id.
    db.scalar(select(Admin).where(Admin.telegram_id == actor.telegram_id).with_for_update())
    b = db.scalar(select(Binding).where(Binding.staff_id == actor.telegram_id, Binding.connection_id == connection_id))
    if not b:
        b = Binding(id=uid(), staff_id=actor.telegram_id, connection_id=connection_id)
        db.add(b); db.flush()
    for row in db.scalars(select(LinkChallenge).where(LinkChallenge.binding_id == b.id, LinkChallenge.used_at.is_(None))):
        row.used_at = now()
    token = secrets.token_urlsafe(24)
    db.add(LinkChallenge(token_hash=hashlib.sha256(token.encode()).hexdigest(), binding_id=b.id, expires_at=now()+timedelta(minutes=10)))
    audit(db, actor, 'capture.link_requested', connection_id=connection_id)
    return {'url': f'https://t.me/{username}?start=scap_{token}', 'expires_in': 600}


def claim(db, connection_id, token, telegram_id):
    row = db.scalar(select(LinkChallenge).where(LinkChallenge.token_hash == hashlib.sha256(token.encode()).hexdigest()).with_for_update())
    if not row or row.used_at or aware(row.expires_at) <= now():
        raise HTTPException(410, 'Ссылка устарела. Создайте новую в CRM')
    b = db.scalar(select(Binding).where(Binding.id == row.binding_id).with_for_update())
    if b.connection_id != connection_id:
        raise HTTPException(403, 'Ссылка предназначена для другого бота')
    actor = db.get(Admin, b.staff_id); check(db, actor, connection_id)
    occupied = db.scalar(select(Binding).where(Binding.connection_id == connection_id, Binding.telegram_id == telegram_id, Binding.id != b.id))
    if occupied:
        raise HTTPException(409, 'Этот Telegram уже связан с другой учётной записью. Отключите прежнюю связь в CRM')
    b.telegram_id = telegram_id; b.active = True; b.work_mode = True; b.context = {}; row.used_at = now()
    allowed = projects(db, actor, connection_id)
    if b.project_id not in allowed:
        b.project_id = allowed[0] if len(allowed) == 1 else None
    audit(db, actor, 'capture.link_confirmed', connection_id=connection_id, binding_id=b.id)
    return b
