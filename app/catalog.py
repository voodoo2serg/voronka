"""Versioned catalogue and contract snapshots; never infer price or marketing consent."""
from datetime import datetime,timedelta, timezone
from decimal import Decimal
import hashlib
import json
import os
import secrets
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select, func
from fastapi import HTTPException
from app.db import Project, now
from app.crm_models import Product, Order, Profile, Consent, Person
from app.catalog_models import CatalogRevision, CatalogPublication, CatalogPaymentLink, CatalogAcceptance
from app.crm_service import uid, balance, normalize_email, create_profile
from app import ledger, person_graph, integrations


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Part(Strict):
    percent: int = Field(ge=1, le=100)
    due_days: int = Field(ge=0, le=730)
    label: str = Field(min_length=2, max_length=150)


class ServiceSpec(Strict):
    name: str = Field(min_length=2, max_length=200)
    kind: Literal['audit','mentoring','consultation','strategy','course','course_creation','session','seminar','club','archive']
    description: str = Field(default='', max_length=4000)
    result: str = Field(default='', max_length=2000)
    duration: str = Field(default='', max_length=500)
    unit: str = Field(default='услуга', max_length=80)
    price_type: Literal['fixed','free','from','range','quote']
    price_minor: int = Field(default=0, ge=0, le=10**12,strict=True)
    max_price_minor: int | None = Field(default=None, ge=0, le=10**12)
    audience: Literal['consumer','business','both'] = 'consumer'
    public: bool = False
    conditions: str = Field(default='', max_length=2000)
    site_course_id: str = Field(default='', max_length=100)
    lms_course_id: str = Field(default='', max_length=200)
    source_url: str = Field(default='', max_length=500)
    source_sha256: str = Field(default='', max_length=64)
    source_date: str = Field(default='', max_length=40)
    document_resource: str = Field(default='', max_length=200)
    starts_at: str = Field(default='', max_length=80)
    onboarding_text: str = Field(default='', max_length=2000)
    vat_code: int | None = Field(default=None, ge=1, le=12)
    receipt_mode: Literal['provider','external','not_required'] | None = None
    payment_plan: list[Part] = Field(default_factory=lambda:[Part(percent=100,due_days=0,label='До начала оказания услуги')],max_length=12,min_length=1)

    @model_validator(mode='after')
    def valid(self):
        if self.starts_at:
            try:
                start=datetime.fromisoformat(self.starts_at.replace('Z','+00:00'))
                if start.tzinfo is None:raise ValueError()
            except ValueError:raise ValueError('Начало курса: ISO-дата с часовым поясом, например 2026-12-01T19:00:00+03:00')
        if self.price_type in ('fixed','from','range') and self.price_minor <= 0:
            raise ValueError('Цена должна быть больше нуля; бесплатная услуга задаётся отдельно')
        if self.price_type in ('free','quote') and self.price_minor:
            raise ValueError('Для бесплатной/несогласованной цены сумма должна быть нулевой')
        if self.price_type == 'range' and (self.max_price_minor is None or self.max_price_minor < self.price_minor):
            raise ValueError('Укажите корректную верхнюю границу цены')
        if sum(p.percent for p in self.payment_plan) != 100:
            raise ValueError('Сумма процентов графика должна быть 100')
        if [p.due_days for p in self.payment_plan] != sorted(p.due_days for p in self.payment_plan):
            raise ValueError('Платежи должны идти в порядке сроков')
        if self.lms_course_id and not self.site_course_id:
            raise ValueError('Для LMS задайте также отдельный ID курса на сайте')
        return self


class Seller(Strict):
    name: str = Field(min_length=3,max_length=300)
    inn: str = Field(pattern=r'^\d{10}(\d{2})?$')
    registration: str = Field(min_length=10,max_length=100)
    address: str = Field(min_length=10,max_length=500)
    email: str = Field(min_length=5,max_length=250,pattern=r'^[^\s<>@]+@[^\s<>@]+\.[^\s<>@]+$')
    terms: str = Field(min_length=100,max_length=30000)
    terms_version: str = Field(min_length=1,max_length=80)
    effective_at: str = Field(min_length=10,max_length=40)
    legal_reviewed: Literal[True]


def canonical(value):return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
def digest(value):return hashlib.sha256(canonical(value).encode()).hexdigest()
def major(minor):return f'{minor//100:,}'.replace(',',' ') + (f',{minor%100:02d}' if minor%100 else '') + ' ₽'
def enabled():return os.getenv('SERVICE_CATALOG_ENABLED','0') == '1'
def check_enabled():
    if not enabled():raise HTTPException(503,'Новый каталог пока выключен; черновики доступны владельцу')


def amounts(spec):
    total=spec['price_minor'];result=[];remaining=total
    for i,p in enumerate(spec['payment_plan']):
        amount=remaining if i==len(spec['payment_plan'])-1 else total*p['percent']//100
        remaining-=amount
        if total and amount<=0:raise HTTPException(422,'Часть платежа меньше копейки')
        result.append({**p,'index':i,'amount_minor':amount})
    return result


def price_text(spec):
    kind=spec['price_type'];price=spec['price_minor']
    return {'free':'Бесплатно','quote':'По согласованному предложению'}.get(kind) or (
        'От '+major(price) if kind=='from' else major(price)+' — '+major(spec['max_price_minor']) if kind=='range' else major(price))


def offer_line(spec):
    text=f"{spec['name']}. Объём: {spec['description']}. Результат: {spec['result']}. Сроки: {spec['duration']}. Единица: {spec['unit']}. Стоимость: {price_text(spec)}."
    if spec['price_type']=='fixed':
        text+=' График: '+'; '.join(f"{p['label']} — {p['percent']}%, {major(p['amount_minor'])}, в течение {p['due_days']} дн. с оформления заказа" for p in amounts(spec))+'.'
    if spec['price_type'] in ('from','range','quote'):text+=' Точный состав, полная цена и график определяются отдельным предложением до оплаты.'
    rates={2:'0%',3:'10%',4:'20%',5:'10/110',6:'20/120',7:'5%',8:'7%',9:'5/105',10:'7/107',11:'22%',12:'22/122'}
    text+=' '+('Без НДС.' if spec.get('vat_code')==1 else 'НДС по ставке '+rates[spec['vat_code']]+' включён в стоимость.' if spec.get('vat_code') else 'Налоговые условия требуют заполнения.')
    if spec.get('conditions'):text+=' '+spec['conditions']
    return text


def save_revision(db,pid,actor,spec,product_id=None):
    # Serialize both initial creation and version allocation within project.
    project=db.scalar(select(Project).where(Project.id==pid).with_for_update())
    if not project:raise HTTPException(404,'Проект не найден')
    data=spec.model_dump()
    if product_id:
        product=db.scalar(select(Product).where(Product.id==product_id,Product.project_id==pid).with_for_update())
        if not product:raise HTTPException(404,'Услуга не найдена')
    else:
        product=Product(id=uid(),project_id=pid,name=data['name'],kind=data['kind'],description=data['description'],price_minor=data['price_minor'],active=False,config={})
        db.add(product);db.flush()
    version=(db.scalar(select(func.max(CatalogRevision.version)).where(CatalogRevision.product_id==product.id)) or 0)+1
    row=CatalogRevision(id=uid(),product_id=product.id,project_id=pid,version=version,payload=data,sha256=digest(data),actor_id=actor)
    db.add(row);db.flush()
    return row


def revision_payload(row):
    return {'id':row.id,'product_id':row.product_id,'project_id':row.project_id,'version':row.version,'sha256':row.sha256,'service':row.payload,'offer_text':offer_line(row.payload)}


def publish(db,pid,actor,ids,seller,expected_version=0):
    check_enabled()
    db.scalar(select(Project).where(Project.id==pid).with_for_update())
    rows=list(db.scalars(select(CatalogRevision).where(CatalogRevision.id.in_(ids),CatalogRevision.project_id==pid)))
    if len(rows)!=len(set(ids)) or not rows:raise HTTPException(422,'Проверьте выбранные версии своего проекта')
    if len({r.product_id for r in rows})!=len(rows):raise HTTPException(422,'Две версии одной услуги в публикации')
    for r in rows:
        if any(len(r.payload.get(field,'').strip())<2 for field in ('description','result','duration','unit')):
            raise HTTPException(422,'Заполните состав услуги, результат, единицу и сроки')
        if 'документ' in r.payload['name'].lower() and not r.payload.get('document_resource'):
            raise HTTPException(422,'Выберите конкретную папку документов')
        if not r.payload['public'] or not r.payload.get('vat_code') or not r.payload.get('receipt_mode'):
            raise HTTPException(422,'Перед публикацией заполните видимость и налоговые/кассовые настройки')
    from datetime import datetime
    try:
        date=datetime.fromisoformat(seller.effective_at.replace('Z','+00:00'))
        if date.tzinfo is None or date>now():raise ValueError()
    except ValueError:raise HTTPException(422,'Дата вступления должна быть с часовым поясом, не в будущем')
    current=db.scalar(select(func.max(CatalogPublication.version)).where(CatalogPublication.project_id==pid)) or 0
    if current!=expected_version:raise HTTPException(409,'Прайс уже изменён. Обновите редакцию и проверьте состав услуг перед публикацией.')
    version=current+1
    publication_id=uid()
    payload={'schema':'solo-catalog/1','publication_id':publication_id,'project_id':pid,'version':version,
             'seller':seller.model_dump(),'items':[revision_payload(r) for r in sorted(rows,key=lambda r:r.product_id)]}
    row=CatalogPublication(id=publication_id,project_id=pid,version=version,payload=payload,sha256=digest(payload),actor_id=actor)
    db.add(row);db.flush()
    integrations.enqueue_event(db,destination=integrations.DEST_SOLO,kind='catalog.published',event_id='catalog:'+row.id,payload={**payload,'sha256':row.sha256})
    return row


def acknowledge(db,pub_id,sha,status='active'):
    row=db.get(CatalogPublication,pub_id)
    if not row or row.sha256!=sha:raise HTTPException(409,'Редакция не совпадает с подтверждением сайта')
    if status=='superseded':row.state='superseded';return
    db.scalar(select(Project).where(Project.id==row.project_id).with_for_update())
    newer=db.scalar(select(CatalogPublication).where(CatalogPublication.project_id==row.project_id,CatalogPublication.version>row.version,CatalogPublication.state=='active'))
    if newer:row.state='superseded';return
    for old in db.scalars(select(CatalogPublication).where(CatalogPublication.project_id==row.project_id,CatalogPublication.state=='active',CatalogPublication.id!=row.id)):
        old.state='superseded'
    row.state='active';row.activated_at=now()
    # Keep the legacy mutable catalogue in sync only after the public site acknowledges.
    for item in row.payload['items']:
        spec=item['service'];product=db.get(Product,item['product_id'])
        product.name=spec['name'];product.description=spec['description'];product.kind=spec['kind'];product.price_minor=spec['price_minor']
        product.active=spec['price_type'] in ('fixed','free')
        product.config={**(product.config or {}),'catalog_revision_id':item['id'],'course_id':spec['lms_course_id'],'site_course_id':spec['site_course_id']}


def active_revision(db,revision_id,publication_id,allow_archived=False):
    row=db.get(CatalogRevision,revision_id);pub=db.get(CatalogPublication,publication_id)
    if not row or not pub or row.project_id!=pub.project_id or pub.state not in (('active','superseded') if allow_archived else ('active',)):
        raise HTTPException(409,'Предложение не опубликовано или уже заменено; обновите условия')
    if not any(i['id']==row.id and i['sha256']==row.sha256 for i in pub.payload['items']):raise HTTPException(409,'Услуга отсутствует в этой публикации')
    return row,pub


def next_part(db,order):
    paid=balance(db,order)['paid_minor'];parts=((order.snapshot or {}).get('catalog') or {}).get('parts',[])
    for part in parts:
        if paid < part['amount_minor']:return part['index'],part['amount_minor']-max(0,paid)
        paid-=part['amount_minor']
    return len(parts),0


def make_link(db,pid,revision_id,publication_id,days,profile_id='',order_id='',campaign_id=''):
    check_enabled();rev,pub=active_revision(db,revision_id,publication_id,allow_archived=bool(order_id))
    if rev.project_id!=pid or (rev.payload['price_type'] not in ('fixed','free') and not order_id):raise HTTPException(422,'Для ссылки нужна фиксированная цена или согласованный заказ своего проекта')
    token=secrets.token_urlsafe(32);email='';part_index=0
    if order_id:
        order=db.get(Order,order_id)
        if not order or order.project_id!=pid or order.snapshot.get('catalog',{}).get('revision_id')!=rev.id or order.snapshot.get('catalog',{}).get('publication_id')!=pub.id:raise HTTPException(404,'Заказ не найден')
        email=db.get(Profile,order.profile_id).email
        part_index,_=next_part(db,order)
    elif profile_id:
        profile=db.get(Profile,profile_id)
        if not profile or profile.project_id!=pid:raise HTTPException(404,'Клиент не найден')
        email=normalize_email(profile.email)
    row=CatalogPaymentLink(id=uid(),token_hash=hashlib.sha256(token.encode()).hexdigest(),project_id=pid,revision_id=rev.id,publication_id=pub.id,
        order_id=order_id or None,recipient_email=email,part_index=part_index,campaign_id=campaign_id,expires_at=now()+timedelta(days=days))
    db.add(row);db.flush()
    return row,token


def link_by_token(db,token):
    if not token or len(token)>100:raise HTTPException(404,'Ссылка не найдена')
    row=db.scalar(select(CatalogPaymentLink).where(CatalogPaymentLink.token_hash==hashlib.sha256(token.encode()).hexdigest()).with_for_update())
    if not row or row.revoked_at or row.expires_at.replace(tzinfo=timezone.utc)<=now():raise HTTPException(410,'Ссылка отозвана или срок истёк')
    return row


def order_from_offer(db,rev,pub,email,name,key,acceptance,link=None):
    check_enabled()
    try:email=normalize_email(email)
    except ValueError as e:raise HTTPException(422,'Проверьте email покупателя') from e
    if rev.payload['price_type'] not in ('fixed','free'):raise HTTPException(422,'Сначала согласуйте точную цену и объём услуги')
    if link and link.recipient_email and link.recipient_email!=email:raise HTTPException(403,'Ссылка предназначена другому покупателю')
    # Serialize idempotency and prevent a bearer link from being silently reassigned.
    db.scalar(select(Project).where(Project.id==rev.project_id).with_for_update())
    order=db.get(Order,link.order_id) if link and link.order_id else db.scalar(select(Order).where(Order.project_id==rev.project_id,Order.request_key==key))
    if order:
        profile=db.get(Profile,order.profile_id)
        if profile.email!=email or order.snapshot.get('catalog',{}).get('revision_id')!=rev.id:raise HTTPException(409,'Ключ или заказ относится к другим условиям')
    else:
        profile=db.scalar(select(Profile).where(Profile.project_id==rev.project_id,Profile.email==email))
        if not profile:profile=create_profile(db,rev.project_id,{'name':name or email,'email':email,'source':'service_catalog'})
        person=person_graph.ensure_person_for_profile(db,profile)
        spec=rev.payload;parts=amounts(spec)
        snapshot={'name':spec['name'],'kind':spec['kind'],'price_minor':spec['price_minor'],'currency':'RUB','source':'service_catalog',
            'config':{'course_id':spec['lms_course_id'],'site_course_id':spec['site_course_id'],'document_resource':spec.get('document_resource','')},
            'catalog':{'revision_id':rev.id,'publication_id':pub.id,'publication_hash':pub.sha256,'revision_hash':rev.sha256,'service':spec,'seller':pub.payload['seller'],'offer_text':offer_line(spec),'parts':parts,
                'source_link_id':link.id if link else '', 'campaign_id':link.campaign_id if link else ''}}
        order=Order(id=uid(),project_id=rev.project_id,profile_id=profile.id,person_id=person.id,product_id=rev.product_id,request_key=key,total_minor=spec['price_minor'],snapshot=snapshot,
            installments=[{'due_at':(now()+timedelta(days=p['due_days'])).isoformat(),'amount_minor':p['amount_minor']} for p in parts])
        db.add(order);db.flush();ledger.ensure_order_ledger(db,order)
    if order.state!='open':raise HTTPException(409,'Заказ закрыт')
    # One order key can have several explicit consent choices; retain each receipt.
    receipt_key=digest({'key':key,**{k:v for k,v in acceptance.items() if k!='accepted_at'}})
    prior=db.scalar(select(CatalogAcceptance).where(CatalogAcceptance.order_id==order.id,CatalogAcceptance.request_key==receipt_key))
    if not prior:
        db.add(CatalogAcceptance(id=uid(),order_id=order.id,request_key=receipt_key,publication_id=pub.id,revision_id=rev.id,evidence=acceptance))
        from app.person_timeline import record_timeline_event
        record_timeline_event(db,person_id=order.person_id,project_id=order.project_id,kind='order.catalog_accepted',external_key='catalog-acceptance:'+receipt_key,
            title='Подтверждены условия услуги',summary=order.snapshot['name'],payload_ref={'order_id':order.id,'publication_id':pub.id,'revision_id':rev.id})
        cp=person_graph.upsert_contact_point(db,db.get(Person,order.person_id),channel='email',value=email,verified=True)
        person_graph.set_consent(db,cp.id,purpose='service',status='granted',lawful_basis='contract',evidence='Заказ '+order.id+'; условия '+pub.sha256)
        previous=db.scalar(select(Consent).where(Consent.contact_point_id==cp.id,Consent.purpose=='marketing'))
        if acceptance['marketing'] or not previous:
            person_graph.set_consent(db,cp.id,purpose='marketing',status='granted' if acceptance['marketing'] else 'denied',
                evidence='catalog:'+order.id+':'+acceptance['marketing_hash'])
    if link and link.recipient_email:link.order_id=order.id
    db.flush()
    document_resource=rev.payload.get('document_resource','').strip()
    if document_resource:
        from app.crm_models import AccessGrant
        document_grant=db.scalar(select(AccessGrant).where(AccessGrant.order_id==order.id,
            AccessGrant.resource==document_resource,AccessGrant.capability=='document.view'))
        if not document_grant:
            document_grant=AccessGrant(id=uid(),order_id=order.id,resource=document_resource,
                capability='document.view',min_paid_percent=100)
            db.add(document_grant);db.flush()
        financial=balance(db,order)
        if financial['fully_paid']:
            integrations.enqueue_access_event(db,kind='access.granted',grant=document_grant,order=order,profile=profile,financial=financial)
    if rev.payload['lms_course_id']:
        from app.crm_models import AccessGrant
        grant=db.scalar(select(AccessGrant).where(AccessGrant.order_id==order.id,AccessGrant.capability=='course.view'))
        if not grant:
            grant=AccessGrant(id=uid(),order_id=order.id,resource=rev.payload['lms_course_id'],capability='course.view',min_paid_percent=100)
            db.add(grant);db.flush()
        if rev.payload['kind']=='course':
            cert=db.scalar(select(AccessGrant).where(AccessGrant.order_id==order.id,AccessGrant.resource==rev.payload['lms_course_id'],AccessGrant.capability=='certificate.issue'))
            if not cert:db.add(AccessGrant(id=uid(),order_id=order.id,resource=rev.payload['lms_course_id'],capability='certificate.issue',min_paid_percent=100))
        financial=balance(db,order)
        if financial['fully_paid']:
            integrations.enqueue_access_event(db,kind='access.granted',grant=grant,order=order,profile=profile,financial=financial)
            integrations.enqueue_enrollment(db,grant=grant,order=order,profile=profile,revision=1)
    return order


def negotiated_order(db,pid,rev,pub,profile_id,agreed:ServiceSpec,reason,key):
    """Private owner-approved offer; never changes the public product or publication."""
    db.scalar(select(Project).where(Project.id==pid).with_for_update())
    profile=db.get(Profile,profile_id)
    if not profile or profile.project_id!=pid or not profile.email:raise HTTPException(422,'Выберите клиента своего проекта с email')
    if agreed.price_type!='fixed' or agreed.public:raise HTTPException(422,'Персональное предложение должно иметь фиксированную частную цену')
    if not agreed.description or not agreed.result or not agreed.duration or not agreed.vat_code or not agreed.receipt_mode:raise HTTPException(422,'Сначала заполните состав, результат, сроки и налоговые условия')
    prior=db.scalar(select(Order).where(Order.project_id==pid,Order.request_key==key))
    if prior:raise HTTPException(409,'Предложение с таким ключом уже создано; используйте сохранённый заказ')
    person=person_graph.ensure_person_for_profile(db,profile);spec=agreed.model_dump();parts=amounts(spec)
    snapshot={'name':spec['name'],'kind':spec['kind'],'price_minor':spec['price_minor'],'currency':'RUB','source':'service_catalog',
      'config':{'course_id':spec['lms_course_id'],'site_course_id':spec['site_course_id']},
      'catalog':{'revision_id':rev.id,'publication_id':pub.id,'publication_hash':pub.sha256,'revision_hash':digest(spec),'source_revision_hash':rev.sha256,'service':spec,'seller':pub.payload['seller'],'offer_text':offer_line(spec),'parts':parts,'individual':True,'agreement_reason':reason}}
    row=Order(id=uid(),project_id=pid,profile_id=profile.id,person_id=person.id,product_id=rev.product_id,request_key=key,total_minor=spec['price_minor'],snapshot=snapshot,
      installments=[{'due_at':(now()+timedelta(days=p['due_days'])).isoformat(),'amount_minor':p['amount_minor']} for p in parts])
    db.add(row);db.flush();ledger.ensure_order_ledger(db,row)
    return row
