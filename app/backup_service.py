"""Validated backup settings; the web process never receives Docker or root access."""
from __future__ import annotations
import copy,ipaddress,json,os,re,secrets,uuid
from datetime import datetime,timedelta
from pathlib import PurePosixPath
from zoneinfo import ZoneInfo,ZoneInfoNotFoundError
from sqlalchemy import select,update
from fastapi import HTTPException
from app.backup_models import BackupPlan,BackupRun
from app.db import now
from app import secret_box

PLAN_ID='platform'
SCOPES={'crm','site','signal','lms','identity','media'}
SECRET_FIELDS={'access_token','refresh_token','client_id','client_secret','repo_password','ssh_private_key'}
DEFAULTS={'enabled':False,'daily_time':'03:00','timezone':'Europe/Moscow','mode':'incremental','keep_days':0,'scopes':sorted(SCOPES),'destination':{'kind':'yandex_disk','folder':'Solo-PR/backups'}}

def normalized_settings(raw):
    if not isinstance(raw,dict):raise HTTPException(422,'Проверьте настройки копирования')
    if set(raw)-set(DEFAULTS):raise HTTPException(422,'Неизвестная настройка копирования')
    s={**copy.deepcopy(DEFAULTS),**raw}
    if not isinstance(s['enabled'],bool):raise HTTPException(422,'Проверьте расписание')
    if not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]',str(s['daily_time'])):raise HTTPException(422,'Укажите время в формате ЧЧ:ММ')
    try:ZoneInfo(str(s['timezone']))
    except (ZoneInfoNotFoundError,ValueError):raise HTTPException(422,'Выберите часовой пояс') from None
    if s['mode'] not in {'full','incremental'}:raise HTTPException(422,'Выберите способ копирования')
    days=s['keep_days']
    if isinstance(days,bool) or not isinstance(days,int) or days not in [0,*range(7,3651)]:raise HTTPException(422,'Хранение: без ограничения или от 7 до 3650 дней')
    scopes=s['scopes']
    if not isinstance(scopes,list) or not scopes or any(x not in SCOPES for x in scopes) or len(set(scopes))!=len(scopes):raise HTTPException(422,'Выберите состав копии')
    d=s['destination']
    if not isinstance(d,dict) or set(d)-{'kind','folder','host','port','user','host_key'}:raise HTTPException(422,'Проверьте место хранения')
    if d.get('kind') not in {'yandex_disk','sftp'}:raise HTTPException(422,'Выберите Яндекс.Диск или другой сервер')
    folder=d.get('folder','')
    if not isinstance(folder,str) or not folder or len(folder)>200 or any(ord(c)<32 for c in folder) or '..' in PurePosixPath(folder).parts or ':' in folder or folder.startswith(('/etc/','/proc/','/dev/','/sys/')) or folder in {'/','.'}:raise HTTPException(422,'Укажите отдельную папку резервных копий')
    if d['kind']=='sftp':
        host=d.get('host','');user=d.get('user','');port=d.get('port',22);fingerprint=d.get('host_key','')
        if not isinstance(host,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.:-]{0,252}',host):raise HTTPException(422,'Укажите адрес сервера без протокола')
        if host in {'localhost','127.0.0.1','::1','213.171.9.30'}:raise HTTPException(422,'Для внешней копии нужен другой сервер')
        try:
            ip=ipaddress.ip_address(host)
            if ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_link_local:raise HTTPException(422,'Нужен адрес отдельного сервера')
        except ValueError:pass
        if not isinstance(user,str) or not re.fullmatch(r'[a-z_][a-z0-9_-]{0,31}',user) or user=='root':raise HTTPException(422,'Используйте отдельного пользователя копирования, не root')
        if isinstance(port,bool) or not isinstance(port,int) or not 1<=port<=65535:raise HTTPException(422,'Проверьте SSH-порт')
        if not re.fullmatch(r'SHA256:[A-Za-z0-9+/]{43}=?',str(fingerprint)):raise HTTPException(422,'Укажите подтверждённый отпечаток SSH-ключа сервера')
        d={**d,'port':port}
    s['destination']=d;s['scopes']=sorted(scopes)
    return s

def plan(db):
    row=db.get(BackupPlan,PLAN_ID)
    if row is None:
        row=BackupPlan(id=PLAN_ID,revision=1,settings=copy.deepcopy(DEFAULTS));db.add(row);db.flush()
    return row

def credentials_for(row):return secret_box.decrypt_mapping(row.secrets_blob)

def readiness(settings,credentials):
    missing=[]
    if not credentials.get('repo_password'):missing.append('Установите пароль шифрования копий')
    if settings['destination']['kind']=='yandex_disk':
        if not credentials.get('access_token'):missing.append('Подключите Яндекс.Диск')
    elif not credentials.get('ssh_private_key'):missing.append('Добавьте ключ пользователя копирования')
    return missing

def public_run(r):
    return {k:getattr(r,k).isoformat() if isinstance(getattr(r,k),datetime) else getattr(r,k) for k in ['id','kind','state','plan_revision','created_at','started_at','finished_at','summary','error_code']}

def public_plan(db):
    row=plan(db);c=credentials_for(row)
    latest=db.scalar(select(BackupRun).order_by(BackupRun.created_at.desc()).limit(1))
    verified=db.scalar(select(BackupRun).where(BackupRun.plan_revision==row.revision,BackupRun.state=='succeeded',BackupRun.kind.in_(['backup','restore_test'])).order_by(BackupRun.created_at.desc()).limit(1))
    marker=agent_status()
    return {**row.settings,'revision':row.revision,'has_credentials':{k:bool(c.get(k)) for k in SECRET_FIELDS},'oauth_configured':bool(c.get('client_id') and c.get('client_secret')),'missing':readiness(row.settings,c),'worker':marker,'last_run':public_run(latest) if latest else None,'last_successful':public_run(verified) if verified else None,'external_verified':bool(verified),'oauth_callback':os.getenv('BACKUP_YANDEX_CALLBACK','https://crm.solo-pr.ru/api/crm/backup/yandex/callback')}

def agent_status():
    # Set by the dedicated host agent, not inferred from saved form fields.
    try:
        from app import auth
        raw=auth.cache.get('backup-agent:heartbeat')
        age=(now()-datetime.fromisoformat(raw)).total_seconds() if raw else None
        return {'state':'ready' if age is not None and 0<=age<180 else 'not_running'}
    except Exception:return {'state':'unavailable'}

def save_plan(db,body,actor_id):
    row=plan(db);revision=body.get('revision')
    if isinstance(revision,bool) or revision!=row.revision:raise HTTPException(409,'Настройки изменились. Обновите страницу')
    raw={k:v for k,v in body.items() if k not in {'revision','credentials'}};settings=normalized_settings(raw)
    incoming=body.get('credentials') or {}
    if not isinstance(incoming,dict) or set(incoming)-SECRET_FIELDS:raise HTTPException(422,'Неизвестные данные подключения')
    c=credentials_for(row)
    for k,v in incoming.items():
        if not isinstance(v,str) or len(v)>20000:raise HTTPException(422,'Проверьте данные подключения')
        if not v:continue # blank fields preserve existing credentials
        if k!='ssh_private_key' and any(ord(x)<32 for x in v):raise HTTPException(422,'Недопустимый формат данных подключения')
        if k=='repo_password' and len(v)<20:raise HTTPException(422,'Пароль копий должен содержать не менее 20 символов')
        if k=='repo_password' and c.get(k) and c[k]!=v and db.scalar(select(BackupRun.id).where(BackupRun.state=='succeeded').limit(1)):
            raise HTTPException(409,'Смену пароля существующих копий выполните отдельной процедурой, сохранив прежний ключ')
        if k=='ssh_private_key' and 'PRIVATE KEY' not in v:raise HTTPException(422,'Проверьте закрытый SSH-ключ')
        c[k]=v
    if row.settings.get('destination',{}).get('kind')!=settings['destination']['kind']:
        # Different provider is explicit; a stale OAuth token is never repurposed as an SSH key.
        pass
    if settings['enabled'] and readiness(settings,c):raise HTTPException(422,'; '.join(readiness(settings,c)))
    result=db.execute(update(BackupPlan).where(BackupPlan.id==PLAN_ID,BackupPlan.revision==revision).values(settings=settings,secrets_blob=secret_box.encrypt_mapping(c),updated_by=actor_id,updated_at=now(),revision=revision+1).execution_options(synchronize_session=False))
    if result.rowcount!=1:raise HTTPException(409,'Настройки изменились. Обновите страницу')
    db.expire(row);return public_plan(db)

def enqueue(db,kind,request_key,actor_id):
    if kind not in {'backup','check','restore_test'} or not re.fullmatch(r'[A-Za-z0-9:_-]{8,140}',request_key):raise HTTPException(422,'Проверьте действие копирования')
    existing=db.scalar(select(BackupRun).where(BackupRun.request_key==request_key))
    if existing:
        if existing.kind!=kind:raise HTTPException(409,'Ключ уже использован для другого действия')
        return public_run(existing)
    row=plan(db)
    if readiness(row.settings,credentials_for(row)):raise HTTPException(422,'Сначала подключите внешнее хранилище и пароль копий')
    job=BackupRun(id=str(uuid.uuid4()),request_key=request_key,kind=kind,state='queued',plan_revision=row.revision,plan_snapshot=copy.deepcopy(row.settings),created_by=actor_id)
    db.add(job);db.flush();return public_run(job)

def schedule_due(db,current=None):
    current=current or now();row=plan(db)
    if not row.settings['enabled'] or readiness(row.settings,credentials_for(row)):return None
    local=current.astimezone(ZoneInfo(row.settings['timezone']))
    if local.strftime('%H:%M')<row.settings['daily_time']:return None
    key='daily:'+local.date().isoformat()
    if db.scalar(select(BackupRun.id).where(BackupRun.request_key==key)):return None
    return enqueue(db,'backup',key,None)

def claim(db):
    schedule_due(db)
    row=db.scalar(select(BackupRun).where(BackupRun.state=='queued').order_by(BackupRun.created_at).with_for_update(skip_locked=True).limit(1))
    if not row:return None
    config=plan(db)
    if config.revision!=row.plan_revision:
        row.state='cancelled';row.finished_at=now();row.error_code='settings_changed';return None
    row.state='running';row.started_at=now();row.lease_id=secrets.token_urlsafe(24);db.flush()
    return {'run':public_run(row),'lease_id':row.lease_id,'settings':row.plan_snapshot,'credentials':credentials_for(config)}

def finish(db,run_id,lease_id,state,summary,error=None):
    row=db.get(BackupRun,run_id)
    if not row or row.state!='running' or not secrets.compare_digest(row.lease_id or '',lease_id):raise HTTPException(409,'Задание уже завершено или перехвачено')
    if state not in {'succeeded','failed','unknown'}:raise HTTPException(422,'Некорректный результат')
    allowed={'snapshot_id','files','bytes','restore_verified','database_archives','duration_seconds','retained_snapshots','provider'}
    if not isinstance(summary,dict) or set(summary)-allowed:raise HTTPException(422,'Некорректная сводка')
    if error and not re.fullmatch(r'[a-z0-9_]{1,80}',error):raise HTTPException(422,'Некорректный код ошибки')
    row.state=state;row.summary=summary;row.error_code=error;row.finished_at=now();return public_run(row)
