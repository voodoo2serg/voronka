"""Versioned code batches on the native catalogue, order, entitlement and delivery paths.

No payment is invented: complimentary access has a zero-price order and no Payment.
Codes are encrypted at rest; API listings and audit contain identifiers only.
"""
from datetime import datetime,timedelta,timezone
import hashlib,secrets
from fastapi import HTTPException
from sqlalchemy import select
from app.db import Project,now,Outbox,Connection,Identity,Admin
from app.crm_models import IntegrationInbox,Profile,Order,AccessGrant,Promo,OidcLink
from app import catalog,secret_box,integrations,ledger,learner_cabinet
from app.crm_service import uid,get_profile,project_access,create_profile,balance,available_identity,audit


def code_hash(code):return hashlib.sha256(code.strip().upper().encode()).hexdigest()


def batch_for(db,pid,bid):
    row=db.get(IntegrationInbox,bid)
    if not row or row.source!='course-code-batch' or row.payload['project_id']!=pid:raise HTTPException(404,'Партия кодов недоступна')
    return row


def codes_for(db,bid):return list(db.scalars(select(IntegrationInbox).where(IntegrationInbox.source=='course-code',IntegrationInbox.correlation_id==bid).order_by(IntegrationInbox.id)))


def create(db,admin,pid,body):
    catalog.check_enabled()
    project_access(db,admin,pid);db.scalar(select(Project).where(Project.id==pid).with_for_update())
    data=body.model_dump(mode='json');digest=catalog.digest(data);key=pid+':'+body.request_id
    old=db.scalar(select(IntegrationInbox).where(IntegrationInbox.source=='course-code-batch',IntegrationInbox.event_key==key))
    if old:
        if old.payload['digest']!=digest:raise HTTPException(409,'Номер запроса уже использован для другой партии')
        return old
    rev,pub=catalog.active_revision(db,body.revision_id,body.publication_id)
    if rev.project_id!=pid:raise HTTPException(404,'Услуга недоступна')
    if body.expires_at<=now():raise HTTPException(422,'Срок кода должен быть в будущем')
    if body.mode=='course_access' and not rev.payload['lms_course_id']:raise HTTPException(422,'Услуга не связана с учебным курсом')
    if body.mode=='discount' and rev.payload['price_type']!='fixed':raise HTTPException(422,'Скидка доступна для фиксированной цены')
    ids=list(dict.fromkeys(body.profile_ids));profiles=[]
    for profile_id in ids:
        profile=get_profile(db,admin,profile_id)
        if profile.project_id!=pid or not profile.email:raise HTTPException(422,'Для персонального кода нужен клиент проекта с email')
        profiles.append(profile)
    row=IntegrationInbox(id=uid(),source='course-code-batch',event_key=key,kind='codes.created',state='active',payload={
        'project_id':pid,'digest':digest,'name':body.name,'mode':body.mode,'revision_id':rev.id,'publication_id':pub.id,'product_id':rev.product_id,
        'count':len(ids) or body.count,'expires_at':body.expires_at.isoformat(),'access_days':body.access_days,'actor_id':admin.telegram_id})
    db.add(row);db.flush()
    for profile in profiles or [None]*body.count:
        token='SPR-'+secrets.token_hex(12).upper();identity=uid();promo=None
        if body.mode=='discount':
            promo=Promo(id=uid(),project_id=pid,code=token,percent=body.percent,max_uses=1 if profile else body.max_uses)
            db.add(promo)
        db.add(IntegrationInbox(id=identity,source='course-code',event_key=code_hash(token),correlation_id=row.id,kind=body.mode,state='active',profile_id=profile.id if profile else None,
            payload={'project_id':pid,'batch_id':row.id,'secret':secret_box.encrypt_mapping({'code':token}),'email':profile.email if profile else '',
                'max_uses':1 if profile else body.max_uses,'used':0,'promo_id':promo.id if promo else None,'product_id':rev.product_id}))
    audit(db,admin,'course_codes.created',project_id=pid,batch_id=row.id,count=row.payload['count'],mode=body.mode)
    db.flush();return row


def validate(db,code,profile=None):
    batch=db.get(IntegrationInbox,code.correlation_id)
    if code.state!='active' or not batch or batch.state!='active' or datetime.fromisoformat(batch.payload['expires_at'])<=now():raise HTTPException(409,'Код недоступен или срок истёк')
    if profile and code.payload['email'] and code.payload['email']!=profile.email:raise HTTPException(403,'Код предназначен другому получателю')
    return batch


def check_native_promo(db,promo,profile,product):
    code=db.scalar(select(IntegrationInbox).where(IntegrationInbox.source=='course-code',IntegrationInbox.payload['promo_id'].as_string()==promo.id))
    if not code:return
    catalog.check_enabled()
    validate(db,code,profile)
    if code.payload['product_id']!=product.id:raise HTTPException(409,'Промокод предназначен для другой услуги')


def redeem(db,value,token):
    catalog.check_enabled()
    if not isinstance(token,str) or not 1<=len(token)<=60:raise HTTPException(422,'Введите код')
    learner_cabinet.person_for(db,value)  # Check revoked identities and erasure before looking up any bearer code.
    code=db.scalar(select(IntegrationInbox).where(IntegrationInbox.source=='course-code',IntegrationInbox.event_key==code_hash(token)))
    if not code:raise HTTPException(404,'Код не найден')
    pid=code.payload['project_id'];db.scalar(select(Project).where(Project.id==pid).with_for_update())
    db.refresh(code)
    key=code.id+':'+hashlib.sha256((value['issuer']+'\0'+value['subject']).encode()).hexdigest()
    previous=db.scalar(select(IntegrationInbox).where(IntegrationInbox.source=='course-code-redemption',IntegrationInbox.event_key==key))
    if previous:
        result=previous.payload['result'];order=db.get(Order,result['order_id'])
        if not order or order.state!='open':raise HTTPException(409,'Заказ по этому коду отменён. Обратитесь к организатору.')
        if result.get('kind')=='discount':
            token=result['url'].rsplit('/',1)[-1]
            catalog.link_by_token(db,token)
        return {**result,'duplicate':True}
    batch=validate(db,code)
    if code.payload['email'] and code.payload['email']!=value['email']:raise HTTPException(403,'Код предназначен другому получателю')
    if code.payload['used']>=code.payload['max_uses']:raise HTTPException(409,'Лимит использований кода исчерпан')
    rev,pub=catalog.active_revision(db,batch.payload['revision_id'],batch.payload['publication_id'])
    profiles=list(db.scalars(select(Profile).where(Profile.project_id==pid,Profile.email==value['email'])))
    if len(profiles)>1:raise HTTPException(409,'Нужна проверка дублирующихся контактов организатором')
    profile=profiles[0] if profiles else create_profile(db,pid,{'name':value['name'] or value['email'],'email':value['email'],'source':'course_code'})
    if profile.person_id:
        other=db.scalar(select(OidcLink.id).where(OidcLink.person_id==profile.person_id,OidcLink.provisioning_status=='linked',
            (OidcLink.issuer!=value['issuer'])|(OidcLink.subject!=value['subject'])))
        if other:raise HTTPException(409,'Контакт связан с другим учебным аккаунтом; обратитесь к организатору')
    if code.kind=='discount':
        promo=db.scalar(select(Promo).where(Promo.id==code.payload['promo_id']).with_for_update())
        if not promo or not promo.active or promo.reserved>=promo.max_uses:raise HTTPException(409,'Промокод больше недоступен')
        check_native_promo(db,promo,profile,db.get(catalog.Product,rev.product_id))
        amount=rev.payload['price_minor']-rev.payload['price_minor']*promo.percent//100
        spec=catalog.ServiceSpec(**{**rev.payload,'price_minor':amount,'public':False})
        order=catalog.negotiated_order(db,pid,rev,pub,profile.id,spec,'Скидка по коду партии '+batch.id,'code:'+code.id+':'+profile.id)
        order.snapshot={**order.snapshot,'discount_minor':rev.payload['price_minor']-amount,'promo':promo.code,'catalog_price_minor':rev.payload['price_minor']}
        promo.reserved+=1
        link,raw=catalog.make_link(db,pid,rev.id,pub.id,7,order_id=order.id)
        result={'kind':'discount','order_id':order.id,'url':'https://solo-pr.ru/pay/'+raw,'amount_minor':amount}
    else:
        order=Order(id=uid(),project_id=pid,profile_id=profile.id,person_id=profile.person_id,product_id=rev.product_id,request_key='code:'+code.id+':'+profile.id,total_minor=0,
            snapshot={'name':rev.payload['name'],'kind':'course','price_minor':0,'currency':'RUB','source':'course_access_code','code_batch_id':batch.id,'catalog_price_minor':rev.payload['price_minor'],
                'config':{'course_id':rev.payload['lms_course_id'],'site_course_id':rev.payload['site_course_id']},'basis':'complimentary_access'})
        db.add(order);db.flush();ledger.ensure_order_ledger(db,order)
        expiry=now()+timedelta(days=batch.payload['access_days']) if batch.payload['access_days'] else None
        grant=AccessGrant(id=uid(),order_id=order.id,resource=rev.payload['lms_course_id'],capability='course.view',min_paid_percent=100,expires_at=expiry)
        db.add(grant);db.flush()
        db.add(AccessGrant(id=uid(),order_id=order.id,resource=grant.resource,capability='certificate.issue',min_paid_percent=100,expires_at=expiry))
        integrations.enqueue_access_event(db,kind='access.granted',grant=grant,order=order,profile=profile,financial=balance(db,order))
        integrations.enqueue_enrollment(db,grant=grant,order=order,profile=profile,revision=1)
        result={'kind':'course_access','order_id':order.id,'enrollment':'queued','course_id':rev.payload['site_course_id'] or rev.payload['lms_course_id']}
    db.add(IntegrationInbox(id=uid(),source='solo_pr_cabinet',event_key='order:'+order.id,kind='cabinet.order_claim',profile_id=profile.id,
        payload={'issuer':value['issuer'],'subject':value['subject'],'order_id':order.id,'method':'explicit_code_redemption'}))
    code.payload={**code.payload,'used':code.payload['used']+1}
    db.add(IntegrationInbox(id=uid(),source='course-code-redemption',event_key=key,kind='code.redeemed',profile_id=profile.id,correlation_id=code.id,
        payload={'result':result,'project_id':pid,'issuer':value['issuer'],'subject':value['subject']}))
    return result
