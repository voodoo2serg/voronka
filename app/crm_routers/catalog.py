"""Owner catalogue editor and signed site/SIGNAL contracts."""
from datetime import datetime, timezone
import csv, hashlib, io, json, os
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import Field
from sqlalchemy import select
from app import catalog, crm_deps as deps
from app.catalog_models import CatalogRevision, CatalogPublication, CatalogPaymentLink, CatalogAcceptance, CatalogAction
from app.crm_models import Profile, Order, Product, Payment
from app.crm_service import project_access, audit, uid, balance
from app.db import now

router=APIRouter()

@router.get('/m2m/projects/{pid}/catalog')
async def signal_catalog(pid:str,request:Request):
    from app.m2m_signal import require_signal_m2m,assert_project_allowed
    await require_signal_m2m(request,'catalog:read');assert_project_allowed(pid);catalog.check_enabled()
    with deps.Session() as db:
        p=db.scalar(select(CatalogPublication).where(CatalogPublication.project_id==pid,CatalogPublication.state=='active'))
        return {'publication':{**p.payload,'sha256':p.sha256} if p else None}

@router.get('/catalog/orders/{oid}')
def financial_order(oid:str,admin=Depends(deps.crm_actor)):
    deps.staff_owner(admin)
    with deps.Session() as db:
        o=deps.must(db.get(Order,oid));project_access(db,admin,o.project_id)
        return {'order':deps.encode(o),'financial':balance(db,o),
            'payments':[deps.encode(p) for p in db.scalars(select(Payment).where(Payment.order_id==oid))],
            'acceptances':[deps.encode(a) for a in db.scalars(select(CatalogAcceptance).where(CatalogAcceptance.order_id==oid))],
            'actions':[deps.encode(a) for a in db.scalars(select(CatalogAction).where(CatalogAction.order_id==oid))]}

@router.post('/projects/{pid}/catalog/import-offer')
def import_offer(pid:str,admin=Depends(deps.crm_actor)):
    from pathlib import Path
    deps.staff_owner(admin)
    seeds=json.loads((Path(__file__).parents[1]/'catalog_offer_seed.json').read_text(encoding='utf-8'))
    with deps.Session.begin() as db:
        project_access(db,admin,pid)
        made=[]
        for seed in seeds['items']:
            old=db.scalar(select(Product).where(Product.project_id==pid,Product.name==seed['source_name']))
            if old and db.scalar(select(CatalogRevision).where(CatalogRevision.product_id==old.id)):continue
            r=catalog.save_revision(db,pid,admin.telegram_id,catalog.ServiceSpec(**seed['draft']),old.id if old else None)
            made.append(r.id)
        audit(db,admin,'catalog.imported_drafts',project_id=pid,revision_ids=made,source=seeds['source'])
        return {'created':len(made),'source':seeds['source'],'published':False}

class Draft(deps.Body):
    product_id: str | None = None
    service: catalog.ServiceSpec

class Publish(deps.Body):
    revision_ids: list[str] = Field(min_length=1,max_length=200)
    seller: catalog.Seller
    expected_version:int=Field(default=0,ge=0,strict=True)

class Link(deps.Body):
    revision_id: str
    publication_id: str
    days: int = Field(default=7,ge=1,le=90)
    profile_id: str = ''
    order_id: str = ''
    campaign_id: str = Field(default='',max_length=100)

@router.post('/m2m/projects/{pid}/catalog/links')
async def signal_link(pid:str,request:Request,body:Link):
    from app.m2m_signal import require_signal_m2m,assert_project_allowed,_rate_limit
    await require_signal_m2m(request,'catalog:link');assert_project_allowed(pid);_rate_limit('signal','catalog_link')
    if body.profile_id or body.order_id:raise HTTPException(422,'Для персональных ссылок используйте карточку клиента CRM')
    with deps.Session.begin() as db:
        row,token=catalog.make_link(db,pid,body.revision_id,body.publication_id,body.days,campaign_id=body.campaign_id)
        from app.db import Event
        db.add(Event(id=uid(),actor_id=-900001,kind='catalog.signal_link_created',payload={'project_id':pid,'link_id':row.id,'campaign_id':body.campaign_id}))
        return {'id':row.id,'url':'https://solo-pr.ru/pay/'+token,'expires_at':row.expires_at.isoformat()}


class FinancialAction(deps.Body):
    kind: Literal['fulfill','refund']
    request_key: str = Field(min_length=8,max_length=100)
    reason: str = Field(min_length=10,max_length=2000)
    payment_id: str = ''
    amount_minor: int = Field(default=0,ge=0,le=10**12,strict=True)

class ManualReceipt(deps.Body):
    document_ref: str = Field(min_length=5,max_length=300)
    evidence: str = Field(min_length=20,max_length=2000)

class Proposal(deps.Body):
    revision_id: str
    publication_id: str
    profile_id: str
    agreed: catalog.ServiceSpec
    reason: str = Field(min_length=10,max_length=2000)
    request_key: str = Field(min_length=8,max_length=100)

@router.post('/projects/{pid}/catalog/proposals')
def proposal(pid:str,body:Proposal,admin=Depends(deps.crm_actor)):
    deps.staff_owner(admin)
    with deps.Session.begin() as db:
        project_access(db,admin,pid)
        rev,pub=catalog.active_revision(db,body.revision_id,body.publication_id)
        if rev.project_id!=pid:raise HTTPException(404,'Услуга не найдена')
        order=catalog.negotiated_order(db,pid,rev,pub,body.profile_id,body.agreed,body.reason,body.request_key)
        audit(db,admin,'catalog.individual_offer_created',order_id=order.id,reason=body.reason,project_id=pid)
        return {'order_id':order.id,'amount_minor':order.total_minor,'revision_hash':order.snapshot['catalog']['revision_hash']}

@router.post('/catalog/orders/{oid}/actions')
def prepare_action(oid:str,body:FinancialAction,admin=Depends(deps.crm_actor)):
    deps.staff_owner(admin)
    from app.catalog_finance import prepare
    with deps.Session.begin() as db:
        order=deps.must(db.get(Order,oid));project_access(db,admin,order.project_id)
        row=prepare(db,order,body.kind,body.request_key,admin.telegram_id,body.reason,body.payment_id,body.amount_minor)
        audit(db,admin,'catalog.action_prepared',order_id=oid,action_id=row.id,action_kind=row.kind)
        return deps.encode(row)

@router.post('/catalog/actions/{aid}/{operation}')
async def action_command(aid:str,operation:Literal['execute','refresh','manual-confirm'],request:Request,admin=Depends(deps.crm_actor)):
    deps.staff_owner(admin)
    with deps.Session() as db:
        a=deps.must(db.get(CatalogAction,aid));o=deps.must(db.get(Order,a.order_id));project_access(db,admin,o.project_id)
    if operation=='manual-confirm':
        body=ManualReceipt.model_validate(await request.json())
        with deps.Session.begin() as db:
            a=deps.must(db.scalar(select(CatalogAction).where(CatalogAction.id==aid).with_for_update()));o=db.get(Order,a.order_id)
            if a.state!='needs_manual' or o.snapshot['catalog']['service']['receipt_mode'] not in ('external','not_required'):
                raise HTTPException(409,'Это действие требует проверки провайдером, а не ручного подтверждения')
            a.state='manual_confirmed';a.evidence={'source':'operator','document_ref':body.document_ref,'evidence':body.evidence,'actor_id':admin.telegram_id,'confirmed_at':now().isoformat()}
            audit(db,admin,'catalog.manual_document_confirmed',action_id=aid)
    else:
        from app.catalog_finance import execute,refresh
        if operation=='execute':await execute(deps.Session,aid)
        else:await refresh(deps.Session,aid)
    with deps.Session() as db:return deps.encode(db.get(CatalogAction,aid))

@router.get('/projects/{pid}/catalog')
def listing(pid:str,admin=Depends(deps.crm_actor)):
    with deps.Session() as db:
        project_access(db,admin,pid)
        revs=list(db.scalars(select(CatalogRevision).where(CatalogRevision.project_id==pid).order_by(CatalogRevision.created_at.desc(),CatalogRevision.version.desc())))
        pubs=list(db.scalars(select(CatalogPublication).where(CatalogPublication.project_id==pid).order_by(CatalogPublication.version.desc())))
        links=list(db.scalars(select(CatalogPaymentLink).where(CatalogPaymentLink.project_id==pid).order_by(CatalogPaymentLink.created_at.desc()).limit(100)))
        actions=list(db.scalars(select(CatalogAction).join(Order,Order.id==CatalogAction.order_id).where(Order.project_id==pid).order_by(CatalogAction.created_at.desc()).limit(100)))
        latest={}
        for r in revs:latest.setdefault(r.product_id,catalog.revision_payload(r))
        return {'enabled':catalog.enabled(),'items':list(latest.values()),'revisions':[catalog.revision_payload(r) for r in revs],
            'publications':[{'id':p.id,'version':p.version,'sha256':p.sha256,'state':p.state,'payload':p.payload,'created_at':p.created_at} for p in pubs],
            'links':[{'id':l.id,'order_id':l.order_id,'revision_id':l.revision_id,'expires_at':l.expires_at,'revoked':bool(l.revoked_at),'campaign_id':l.campaign_id} for l in links],
            'actions':[deps.encode(a) for a in actions] if admin.role=='owner' else []}

@router.post('/projects/{pid}/catalog/drafts')
def draft(pid:str,body:Draft,admin=Depends(deps.crm_actor)):
    deps.staff_owner(admin)
    with deps.Session.begin() as db:
        project_access(db,admin,pid)
        row=catalog.save_revision(db,pid,admin.telegram_id,body.service,body.product_id)
        audit(db,admin,'catalog.draft_created',revision_id=row.id,project_id=pid)
        return catalog.revision_payload(row)

@router.post('/projects/{pid}/catalog/publications')
def publish(pid:str,body:Publish,admin=Depends(deps.crm_actor)):
    deps.staff_owner(admin)
    with deps.Session.begin() as db:
        project_access(db,admin,pid)
        row=catalog.publish(db,pid,admin.telegram_id,body.revision_ids,body.seller,body.expected_version)
        audit(db,admin,'catalog.publication_requested',publication_id=row.id,sha256=row.sha256,project_id=pid)
        return {'id':row.id,'sha256':row.sha256,'state':row.state}

@router.post('/projects/{pid}/catalog/links')
def make_link(pid:str,body:Link,admin=Depends(deps.crm_actor)):
    with deps.Session.begin() as db:
        project_access(db,admin,pid)
        if body.profile_id:
            from app.crm_service import get_profile
            get_profile(db,admin,body.profile_id)
        if body.order_id:
            order=deps.must(db.get(Order,body.order_id))
            from app.crm_service import get_profile
            get_profile(db,admin,order.profile_id)
        row,token=catalog.make_link(db,pid,body.revision_id,body.publication_id,body.days,body.profile_id,body.order_id,body.campaign_id)
        audit(db,admin,'catalog.link_created',link_id=row.id,project_id=pid)
        return {'id':row.id,'url':'https://solo-pr.ru/pay/'+token,'expires_at':row.expires_at,'note':'Скопируйте ссылку сейчас: токен не возвращается повторно'}

@router.post('/catalog/links/{link_id}/revoke')
def revoke(link_id:str,admin=Depends(deps.crm_actor)):
    deps.staff_owner(admin)
    with deps.Session.begin() as db:
        row=deps.must(db.get(CatalogPaymentLink,link_id));project_access(db,admin,row.project_id)
        row.revoked_at=now();audit(db,admin,'catalog.link_revoked',link_id=row.id)
        return {'ok':True,'note':'Отозван запрос на сайте; уже выданная ссылка провайдера сама по себе не отменена'}

@router.get('/projects/{pid}/catalog/export')
def export(pid:str,admin=Depends(deps.crm_actor)):
    deps.staff_owner(admin)
    with deps.Session() as db:
        project_access(db,admin,pid)
        out=io.StringIO();writer=csv.writer(out);writer.writerow(['order_id','service','total_minor','received_minor','refunded_minor','net_paid_minor','balance_minor','publication','revision','campaign','payment_plan','fiscal_state'])
        for o in db.scalars(select(Order).where(Order.project_id==pid)):
            snap=o.snapshot.get('catalog')
            if not snap:continue
            name=o.snapshot['name']
            payments=list(db.scalars(select(Payment).where(Payment.order_id==o.id)))
            actions=list(db.scalars(select(CatalogAction).where(CatalogAction.order_id==o.id)))
            fin=balance(db,o)
            cells=[o.id,name,o.total_minor,sum(p.amount_minor for p in payments if p.kind=='payment'),sum(p.amount_minor for p in payments if p.kind=='refund'),fin['paid_minor'],fin['balance_minor'],snap['publication_id'],snap['revision_id'],snap.get('campaign_id',''),json.dumps(snap['parts'],ensure_ascii=False),','.join(a.kind+':'+a.state for a in actions)]
            writer.writerow(["'"+v if isinstance(v,str) and v[:1] in '=+-@\t\r' else v for v in cells])
        return Response('\ufeff'+out.getvalue(),media_type='text/csv',headers={'Content-Disposition':'attachment; filename=service-orders.csv','Cache-Control':'no-store'})

async def integration_auth(request):
    from app.integrations import verify_bearer_or_hmac
    raw=await request.body()
    if len(raw)>150000:raise HTTPException(413,'Слишком большой запрос')
    if not verify_bearer_or_hmac(dict(request.headers),raw):raise HTTPException(401,'Неверная подпись сервиса')

class Query(deps.Body):
    operation: Literal['catalog','link','prepare','checkout']
    project_id: str = ''
    publication_id: str = ''
    revision_id: str = ''
    token: str = Field(default='',max_length=100)
    email: str = Field(default='',max_length=250)
    name: str = Field(default='',max_length=200)
    request_key: str = Field(default='',max_length=100)
    acceptance: dict = Field(default_factory=dict)
    expected_amount_minor: int | None = Field(default=None,ge=0,strict=True)
    expected_part_index: int | None = Field(default=None,ge=0,strict=True)

@router.post('/integrations/catalog/query')
async def query(request:Request,body:Query):
    await integration_auth(request)
    catalog.check_enabled()
    with deps.Session.begin() as db:
        if body.operation=='catalog':
            if not body.project_id:raise HTTPException(422,'Проект обязателен')
            p=db.scalar(select(CatalogPublication).where(CatalogPublication.project_id==body.project_id,CatalogPublication.state=='active'))
            return {'publication':{**p.payload,'sha256':p.sha256} if p else None}
        link=catalog.link_by_token(db,body.token) if body.token else None
        rev,pub=catalog.active_revision(db,link.revision_id if link else body.revision_id,link.publication_id if link else body.publication_id,allow_archived=bool(link))
        if link and link.order_id:
            from types import SimpleNamespace
            linked=db.get(Order,link.order_id)
            frozen=linked.snapshot.get('catalog',{}) if linked else {}
            if frozen.get('individual'):
                rev=SimpleNamespace(id=rev.id,product_id=rev.product_id,project_id=rev.project_id,version=rev.version,payload=frozen['service'],sha256=frozen['revision_hash'])
        if body.operation=='link':
            existing=db.get(Order,link.order_id) if link and link.order_id else None
            return {'publication':{**pub.payload,'sha256':pub.sha256},'item':catalog.revision_payload(rev),'personal':bool(link and link.recipient_email),
                'financial':balance(db,existing) if existing else None,'order_id':None,'expires_at':link.expires_at if link else None}
        required={'confirmed','processing','marketing','email_verified','accepted_at','processing_text','marketing_text','processing_hash','marketing_hash','consent_version','publication_hash','revision_hash'}
        a=body.acceptance
        if set(a)!=required or a['confirmed'] is not True or a['processing'] is not True or a['email_verified'] is not True or not isinstance(a['marketing'],bool):raise HTTPException(422,'Нужны отдельные подтверждения условий и проверенного контакта')
        if a['publication_hash']!=pub.sha256 or a['revision_hash']!=rev.sha256:raise HTTPException(409,'Условия изменились; ознакомьтесь с актуальной редакцией')
        for purpose in ['processing','marketing']:
            if not isinstance(a[purpose+'_text'],str) or not 10<=len(a[purpose+'_text'])<=8000 or hashlib.sha256(a[purpose+'_text'].encode()).hexdigest()!=a[purpose+'_hash']:
                raise HTTPException(422,'Не совпадает текст согласия')
        try:
            at=datetime.fromisoformat(a['accepted_at'].replace('Z','+00:00'))
            if at.tzinfo is None or abs((now()-at).total_seconds())>900:raise ValueError()
        except (ValueError,TypeError,AttributeError):raise HTTPException(422,'Неверное время подтверждения')
        if len(body.request_key)<8:raise HTTPException(422,'Нужен ключ повтора')
        order=catalog.order_from_offer(db,rev,pub,body.email,body.name,body.request_key,a,link)
        index,amount=catalog.next_part(db,order);oid=order.id
        if link and link.recipient_email and index>link.part_index:
            return {'order_id':oid,'paid':True,'financial':balance(db,order),'note':'Этот платёж выполнен. Для следующей части нужна отдельная ссылка.'}
        if body.operation=='prepare':return {'order_id':oid,'due_amount_minor':amount,'part_index':index,'financial':balance(db,order),'paid':amount==0}
        if amount<=0:return {'order_id':oid,'paid':True,'financial':balance(db,order)}
        if body.expected_amount_minor!=amount or body.expected_part_index!=index:
            raise HTTPException(409,'Текущая сумма изменилась. Сначала проверьте сумму заказа повторно')
    from app.yookassa import checkout
    result=await checkout(deps.Session,oid,body.request_key[:80]+':part:'+str(index),amount_minor=amount,part_index=index)
    return {'order_id':oid,'checkout':result}
