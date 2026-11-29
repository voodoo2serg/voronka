"""Named YooKassa credentials. Saving an account never switches the live merchant."""
import hashlib
import hmac
import os
import re
from datetime import datetime,timezone
from fastapi import HTTPException
from sqlalchemy import select
from app import connection_vault as vault,payment_vault
from app.crm_models import ConnectionVault,PaymentCheckout
from app.db import now,Project
from app.crm_service import uid

def validate(shop,key):
    if not re.fullmatch(r'[0-9]{1,30}',shop):
        raise HTTPException(422,'Shop ID / AgentID: только цифры')
    if not key or len(key)>500 or not key.isascii() or any(c.isspace() for c in key) or chr(92) in key:
        raise HTTPException(422,'Вставьте оригинальный API-ключ без пробелов, кириллицы и обратных слешей')

def runtime_pair():
    payment_vault.ensure_runtime(force=True)
    return os.getenv('YOOKASSA_SHOP_ID','').strip(),os.getenv('YOOKASSA_SECRET_KEY','').strip()

def pair(row):
    return str((row.meta or {}).get('shop_id') or ''),vault.reveal_secrets(row).get('secret_key','')

def stamp(row):
    return hashlib.sha256((row.secrets_blob or '').encode()).hexdigest()

def same(a,b):
    return a[0]==b[0] and bool(a[1]) and bool(b[1]) and hmac.compare_digest(a[1],b[1])

def current(row):
    return (row.meta or {}).get('purpose','acceptance')!='payouts' and same(pair(row),runtime_pair())

def public(row):
    meta=row.meta or {};check=meta.get('connection_check') or {}
    fresh=(check.get('stamp')==stamp(row) and check.get('shop_id')==meta.get('shop_id')
           and check.get('purpose')==meta.get('purpose','acceptance'))
    return {'id':row.id,'project_id':row.project_id,'label':row.label,
        'shop_id':meta.get('shop_id',''),'purpose':meta.get('purpose','unclassified'),
        'active':row.active,'current':current(row),'has_secret':row.has_secret,
        'key_mask':('••••'+pair(row)[1][-4:]) if len(pair(row)[1])>=8 else ('••••' if row.has_secret else ''),
        'check':{k:v for k,v in check.items() if k in ('state','checked_at','test','payments_enabled','note')} if fresh else {'state':'unchecked'},
        'created_at':row.created_at,'updated_at':row.updated_at}

def create(db,project_id,label,shop,key,purpose,actor):
    validate(shop,key)
    if purpose not in ('acceptance','payouts'):raise HTTPException(422,'Выберите назначение')
    rows=list(db.scalars(select(ConnectionVault).where(ConnectionVault.type=='yookassa')))
    if any((r.meta or {}).get('purpose','acceptance')==purpose and same(pair(r),(shop,key)) for r in rows):
        raise HTTPException(409,'Это подключение уже сохранено. Используйте существующую карточку')
    blob,masks,has=vault.seal_secrets({'secret_key':key})
    row=ConnectionVault(id=uid(),project_id=project_id,type='yookassa',label=label.strip(),
        meta={'shop_id':shop,'purpose':purpose},secrets_blob=blob,secret_masks=masks,has_secret=has,
        active=True,created_by=actor,created_at=now(),updated_at=now(),legacy_source='payment_directory')
    db.add(row);db.flush();return row

def capture_current(db,project_id=None,actor=None):
    """Archive the runtime pair before any replacement; never infer a successful check."""
    auth=runtime_pair()
    if not all(auth):return None
    for r in db.scalars(select(ConnectionVault).where(ConnectionVault.type=='yookassa').order_by(ConnectionVault.created_at,ConnectionVault.id)):
        if same(pair(r),auth) and (r.meta or {}).get('purpose','acceptance')!='payouts':
            if 'purpose' not in (r.meta or {}):r.meta={**(r.meta or {}),'purpose':'acceptance'}
            return r
    pid=project_id or db.scalar(select(Project.id).order_by(Project.id).limit(1))
    if not pid:raise HTTPException(409,'Выберите проект перед заменой сохранённого подключения')
    # Preserve even malformed historical credentials so the owner can repair them.
    blob,masks,has=vault.seal_secrets({'secret_key':auth[1]})
    row=ConnectionVault(id=uid(),project_id=pid,type='yookassa',label=('Текущий магазин · '+auth[0])[:200],
        meta={'shop_id':auth[0],'purpose':'acceptance'},secrets_blob=blob,secret_masks=masks,has_secret=has,
        active=True,created_by=actor,created_at=now(),updated_at=now(),legacy_source='payment_directory')
    db.add(row);db.flush();return row

def mark(row,state,note,settings=None):
    check={'state':state,'note':note,'checked_at':now().isoformat(),'stamp':stamp(row),
           'shop_id':(row.meta or {}).get('shop_id'),'purpose':(row.meta or {}).get('purpose','acceptance')}
    if settings:check.update({k:settings[k] for k in ('test','payments_enabled') if k in settings})
    row.meta={**(row.meta or {}),'connection_check':check}

async def probe(auth,purpose):
    from app.yookassa import provider_request
    validate(*auth)
    data=await provider_request('GET','/me',auth=auth)
    if str(data.get('account_id',''))!=auth[0] or not isinstance(data.get('test'),bool):
        raise HTTPException(502,'ЮKassa вернула неожиданный ответ для выбранного подключения')
    if purpose=='acceptance':
        payments=await provider_request('GET','/payments?limit=1',auth=auth)
        if not isinstance(payments.get('items'),list):
            raise HTTPException(502,'Доступ к API приёма платежей не подтверждён')
        return {'state':'ready' if data.get('status')=='enabled' else 'disabled',
            'test':data['test'],'payments_enabled':data.get('status')=='enabled',
            'note':'Приём платежей подтверждён' if data.get('status')=='enabled' else 'Ключ принят; ЮKassa ещё не разрешает приём'}
    # /me authenticates a gateway, but does not prove a payout would succeed.
    return {'state':'authenticated','test':data['test'],'payments_enabled':False,
        'note':'Ключ принят. Проведение выплат не проверялось и из этой формы не запускается'}

def assert_switchable(db,target):
    old=runtime_pair()
    if old[0] and old[0]!=pair(target)[0]:
        pending=db.scalar(select(PaymentCheckout.id).where(PaymentCheckout.shop_id==old[0],
            PaymentCheckout.state.in_(['creating','pending','waiting_for_capture'])).limit(1))
        if pending:raise HTTPException(409,'У текущего магазина есть незавершённые платежи. Сначала сверьте их')
        from app.catalog_models import CatalogAction
        if db.scalar(select(CatalogAction.id).where(CatalogAction.state.in_(['creating','pending'])).limit(1)):
            raise HTTPException(409,'Есть незавершённые кассовые действия. Сначала завершите сверку')
