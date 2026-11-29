"""Owner-only directory. No endpoint creates a payment or payout."""
from typing import Literal
from fastapi import APIRouter,Depends,HTTPException
from pydantic import Field
from sqlalchemy import select
from app import crm_deps as deps,yookassa_connections as service,payment_vault
from app.crm_models import ConnectionVault
from app.crm_service import audit,project_access
from app.db import Admin
router=APIRouter(prefix='/payment-providers/yookassa/connections')

class ImportCurrent(deps.Body):
    project_id:str
class Create(ImportCurrent):
    label:str=Field(min_length=1,max_length=200)
    shop_id:str=Field(min_length=1,max_length=30)
    secret_key:str=Field(min_length=1,max_length=500)
    purpose:Literal['acceptance','payouts']='acceptance'
class Activate(deps.Body):
    confirmed:bool=False

def get(db,vid):
    row=db.get(ConnectionVault,vid)
    if not row or row.type!='yookassa':raise HTTPException(404,'Подключение не найдено')
    return row

@router.get('')
def listing(admin=Depends(deps.crm_actor)):
    deps.staff_owner(admin)
    with deps.Session() as db:
        rows=db.scalars(select(ConnectionVault).where(ConnectionVault.type=='yookassa').order_by(ConnectionVault.created_at,ConnectionVault.id))
        return {'items':[service.public(r) for r in rows],'scope':'owner_all_projects',
            'note':'Один текущий магазин для новых оплат всей системы. Остальные подключения сохраняются отдельно.'}

@router.post('/import-current')
def import_current(b:ImportCurrent,admin=Depends(deps.crm_actor)):
    deps.staff_owner(admin)
    with deps.Session.begin() as db:
        project_access(db,admin,b.project_id)
        db.scalar(select(Admin).where(Admin.telegram_id==admin.telegram_id).with_for_update())
        row=service.capture_current(db,b.project_id,admin.telegram_id)
        return {'item':service.public(row) if row else None}

@router.post('')
def create(b:Create,admin=Depends(deps.crm_actor)):
    deps.staff_owner(admin)
    with deps.Session.begin() as db:
        project_access(db,admin,b.project_id)
        db.scalar(select(Admin).where(Admin.telegram_id==admin.telegram_id).with_for_update())
        service.capture_current(db,b.project_id,admin.telegram_id)
        row=service.create(db,b.project_id,b.label,b.shop_id.strip(),b.secret_key.strip(),b.purpose,admin.telegram_id)
        audit(db,admin,'payment_connection.created',connection_id=row.id,project_id=b.project_id,purpose=b.purpose,shop_id=b.shop_id)
        return service.public(row)

@router.post('/{vid}/check')
async def check(vid:str,admin=Depends(deps.crm_actor)):
    deps.staff_owner(admin)
    with deps.Session() as db:
        row=get(db,vid);auth=service.pair(row);purpose=(row.meta or {}).get('purpose','acceptance');stamp=service.stamp(row)
        if purpose not in ('acceptance','payouts'):raise HTTPException(422,'Уточните назначение подключения')
    try:
        result=await service.probe(auth,purpose)
    except HTTPException:
        result={'state':'error','note':'ЮKassa не подтвердила подключение. Проверьте назначение, ID и ключ именно этого магазина или шлюза'}
    with deps.Session.begin() as db:
        row=get(db,vid)
        if service.stamp(row)!=stamp or service.pair(row)[0]!=auth[0] or (row.meta or {}).get('purpose','acceptance')!=purpose:raise HTTPException(409,'Данные изменились; повторите проверку')
        service.mark(row,result['state'],result['note'],result)
        audit(db,admin,'payment_connection.directory_checked',connection_id=vid,purpose=purpose,state=result['state'])
        return service.public(row)

@router.post('/{vid}/activate')
async def activate(vid:str,b:Activate,admin=Depends(deps.crm_actor)):
    deps.staff_owner(admin)
    if not b.confirmed:raise HTTPException(422,'Подтвердите выбор магазина для новых платежей')
    with deps.Session() as db:
        row=get(db,vid)
        if not row.active or (row.meta or {}).get('purpose','acceptance')!='acceptance':
            raise HTTPException(422,'Для приёма можно выбрать только активное подключение с назначением «Приём»')
        auth=service.pair(row);stamp=service.stamp(row)
    result=await service.probe(auth,'acceptance')
    if result['state']!='ready':raise HTTPException(409,result['note'])
    with deps.Session.begin() as db:
        db.scalar(select(Admin).where(Admin.telegram_id==admin.telegram_id).with_for_update())
        row=get(db,vid)
        if service.stamp(row)!=stamp or service.pair(row)!=auth or not row.active or (row.meta or {}).get('purpose','acceptance')!='acceptance':raise HTTPException(409,'Данные изменились; повторите выбор')
        service.assert_switchable(db,row);service.capture_current(db,row.project_id,admin.telegram_id)
        if not service.current(row):
            updates={'YOOKASSA_SHOP_ID':auth[0],'YOOKASSA_SECRET_KEY':auth[1],'YOOKASSA_ENABLED':'0'}
            # Never retain another merchant's tax/receipt settings silently.
            for k in ('receipt_mode','vat_code','return_url'):updates['YOOKASSA_'+k.upper()]=(row.meta or {}).get(k)
            payment_vault.apply_updates(updates)
        service.mark(row,result['state'],result['note'],result)
        audit(db,admin,'payment_connection.selected',connection_id=vid,shop_id=auth[0])
        return {'item':service.public(row),'note':'Магазин выбран. После смены проверьте чеки и отдельно разрешите создание платежей в настройках ниже.'}
