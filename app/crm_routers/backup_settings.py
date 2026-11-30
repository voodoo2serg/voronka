"""Owner-only backup controls. Credentials are encrypted and never returned."""
import json,secrets,urllib.parse,urllib.request
from fastapi import APIRouter,Depends,HTTPException,Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from app import crm_deps as deps,backup_service as service,auth,secret_box
from app.backup_models import BackupRun
from app.db import now

router=APIRouter(prefix='/backup')
def owner(admin=Depends(deps.crm_actor)):
    deps.staff_owner(admin);return admin

@router.get('/settings')
def settings(admin=Depends(owner)):
    with deps.Session.begin() as db:return service.public_plan(db)

@router.put('/settings')
def save(body:dict,admin=Depends(owner)):
    with deps.Session.begin() as db:return service.save_plan(db,body,admin.telegram_id)

@router.get('/runs')
def runs(admin=Depends(owner)):
    with deps.Session() as db:return {'items':[service.public_run(r) for r in db.scalars(select(BackupRun).order_by(BackupRun.created_at.desc()).limit(100))]}

@router.post('/actions')
def action(body:dict,request:Request,admin=Depends(owner)):
    if set(body)!={'kind','request_key'}:raise HTTPException(422,'Проверьте действие')
    deps.throttle(request,'backup-actions',maximum=6)
    with deps.Session.begin() as db:return service.enqueue(db,body['kind'],body['request_key'],admin.telegram_id)

@router.post('/yandex/authorize')
def yandex_authorize(request:Request,admin=Depends(owner)):
    deps.throttle(request,'backup-yandex',maximum=8)
    with deps.Session.begin() as db:
        row=service.plan(db);credentials=service.credentials_for(row)
        if row.settings['destination']['kind']!='yandex_disk' or not credentials.get('client_id') or not credentials.get('client_secret'):
            raise HTTPException(422,'Сначала добавьте приложение Яндекс ID в настройках подключения')
        callback=service.public_plan(db)['oauth_callback']
        state=secrets.token_urlsafe(32)
        auth.cache.setex('backup-oauth:'+state,600,json.dumps({'admin':admin.telegram_id,'revision':row.revision}))
        query=urllib.parse.urlencode({'response_type':'code','client_id':credentials['client_id'],'redirect_uri':callback,'state':state,'force_confirm':'yes'})
        return {'url':'https://oauth.yandex.ru/authorize?'+query}

@router.get('/yandex/callback')
def yandex_callback(request:Request,code:str='',state:str='',admin=Depends(owner)):
    if not code or not state or len(state)>100:raise HTTPException(400,'Подключение Яндекс.Диска не завершено')
    stored=auth.cache.getdel('backup-oauth:'+state)
    if not stored:raise HTTPException(400,'Ссылка подключения истекла. Начните подключение заново')
    expected=json.loads(stored)
    if expected['admin']!=admin.telegram_id:raise HTTPException(403,'Подключение начато другим администратором')
    with deps.Session.begin() as db:
        row=service.plan(db)
        if expected['revision']!=row.revision:raise HTTPException(409,'Настройки изменились. Начните подключение заново')
        credentials=service.credentials_for(row)
        body=urllib.parse.urlencode({'grant_type':'authorization_code','code':code,'client_id':credentials['client_id'],'client_secret':credentials['client_secret'],'redirect_uri':service.public_plan(db)['oauth_callback']}).encode()
        try:
            req=urllib.request.Request('https://oauth.yandex.ru/token',data=body,headers={'Content-Type':'application/x-www-form-urlencoded'})
            with urllib.request.urlopen(req,timeout=15) as r:token=json.load(r)
            access=token.get('access_token','')
            if not isinstance(access,str) or not 10<=len(access)<=20000 or any(ord(c)<32 for c in access):raise ValueError('Invalid token')
        except Exception:raise HTTPException(502,'Яндекс.Диск не подтвердил подключение. Повторите попытку') from None
        credentials['access_token']=access
        if token.get('refresh_token'):credentials['refresh_token']=token['refresh_token']
        row.secrets_blob=secret_box.encrypt_mapping(credentials);row.revision+=1;row.updated_at=now();row.updated_by=admin.telegram_id
    return RedirectResponse('/crm/#backups',status_code=303,headers={'Cache-Control':'no-store','Referrer-Policy':'no-referrer'})
