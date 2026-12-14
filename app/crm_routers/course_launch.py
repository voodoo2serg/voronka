"""Signed certificate requests and explicit staff payment invitation resend."""
import os
from typing import Literal
from fastapi import APIRouter,Depends,HTTPException,Request
from pydantic import Field,ValidationError
from sqlalchemy import select
from app import crm_deps as deps,course_launch as service
from app.integrations import verify_signed_request
from app.crm_models import Order,Profile,Payment,IntegrationInbox
from app.crm_service import project_access,audit,balance
router=APIRouter()

class CertificateBackground(deps.Body):
    certificate_id:str=Field(min_length=36,max_length=36)
    email:str=Field(default='',max_length=250)
    certificate_sha256:str=Field(pattern=r'^[a-f0-9]{64}$')


@router.post('/integrations/certificates/background')
async def certificate_background(req:Request):
    raw=bytearray()
    async for chunk in req.stream():
        raw.extend(chunk)
        if len(raw)>4096:raise HTTPException(413,'Слишком большой запрос')
    secret=os.getenv('SOLO_PR_WEBHOOK_SECRET','')
    if len(secret)<32 or not verify_signed_request(secret,bytes(raw),req.headers.get('x-solo-timestamp',''),req.headers.get('x-solo-signature',''),max_skew_seconds=60):
        raise HTTPException(401,'Неверная подпись сайта')
    try:b=CertificateBackground.model_validate_json(raw)
    except ValidationError:raise HTTPException(422,'Проверьте параметры запроса') from None
    from app.course_workspace import digest,fetch_original
    from app.private_material_response import private_file
    with deps.Session() as db:
        row=db.get(IntegrationInbox,b.certificate_id)
        if not row or row.source!='certificates' or row.state!='issued' or row.payload.get('email','').lower()!=b.email.strip().lower():raise HTTPException(404,'Сертификат не найден')
        from app.privacy_guard import assert_allowed
        assert_allowed(db,email=row.payload['email'])
        if digest(service.certificate_public(row))!=b.certificate_sha256:raise HTTPException(409,'Редакция сертификата не совпадает')
        background=((row.payload.get('template_snapshot') or {}).get('definition') or {}).get('background')
        if not background:raise HTTPException(404,'Фон не задан')
        data,mime=fetch_original(row.payload['project_id'],background)
        if mime not in {'image/png','image/jpeg','image/webp'}:raise HTTPException(409,'Фон недоступен')
        return private_file(data,mime)

class Certificate(deps.Body):
    operation:Literal['list','issue','get','delivery']='list'
    email:str=Field(min_length=3,max_length=250)
    proof:Literal['site_email_code','site_delivery_worker']
    course_id:str=Field(default='',max_length=200)
    full_name:str=Field(default='',max_length=150)
    certificate_id:str=Field(default='',max_length=36)
    delivery_key:str=Field(default='',max_length=100)
    delivery_status:Literal['queued','accepted','failed','unknown']='queued'
    certificate_sha256:str=Field(default='',max_length=64)

@router.post('/integrations/certificates')
async def certificates(req:Request):
    raw=await req.body()
    if len(raw)>4096:raise HTTPException(413,'Слишком большой запрос')
    if not verify_signed_request(os.getenv('SOLO_PR_WEBHOOK_SECRET',''),raw,req.headers.get('x-solo-timestamp',''),req.headers.get('x-solo-signature','')):
        raise HTTPException(401,'Неверная подпись сайта')
    try:b=Certificate.model_validate_json(raw)
    except ValidationError:raise HTTPException(422,'Проверьте параметры запроса') from None
    if b.proof=='site_delivery_worker' and b.operation!='delivery':raise HTTPException(403,'Этот запрос предназначен только для статуса доставки')
    from app.crm_service import normalize_email
    try:email=normalize_email(b.email)
    except ValueError:raise HTTPException(422,'Проверьте email') from None
    with deps.Session.begin() as db:
        if b.operation=='list':
            courses={}
            for profile,order,grant in service.eligible(db,email):
                courses.setdefault(grant.resource,{'course_id':grant.resource,'title':str((order.snapshot or {}).get('name') or 'Курс')})
            for row in db.scalars(select(IntegrationInbox).where(IntegrationInbox.source=='certificates',IntegrationInbox.state=='issued')):
                if row.payload.get('email','').lower()==email and row.payload.get('completion_basis')=='staff_confirmation':
                    courses.setdefault(row.payload['course_id'],{'course_id':row.payload['course_id'],'title':row.payload['course_title']})
            return {'items':list(courses.values())}
        if b.operation=='get':
            row=db.get(IntegrationInbox,b.certificate_id)
            if not row or row.source!='certificates' or row.state!='issued' or row.payload.get('email','').lower()!=email:raise HTTPException(404,'Сертификат не найден')
            if not service.certificate_available(db,row):raise HTTPException(403,'Право на получение сертификата изменилось; обратитесь к организатору')
            from app.privacy_guard import assert_allowed
            assert_allowed(db,email=email)
            return service.certificate_public(row)
        if b.operation=='delivery':
            row=db.get(IntegrationInbox,b.certificate_id)
            if not row or row.source!='certificates' or row.payload.get('email')!=email:raise HTTPException(404,'Сертификат не найден')
            if row.state!='issued':raise HTTPException(409,'Сертификат отозван')
            if b.proof=='site_delivery_worker':
                from app.course_workspace import digest
                if b.certificate_sha256!=digest(service.certificate_public(row)):raise HTTPException(409,'Редакция сертификата не совпадает')
            if not b.delivery_key:raise HTTPException(422,'Нужен ключ доставки')
            from app.person_graph import record_interaction
            record_interaction(db,person_id=row.payload['person_id'],project_id=row.payload['project_id'],kind='certificate.delivery',
                direction='system',channel='email',source_service='solo_pr',external_event_key='certificate-mail:'+b.delivery_key+':'+b.delivery_status,
                payload={'certificate_id':row.id,'status':b.delivery_status})
            return {'ok':True}
        name=' '.join(b.full_name.split())
        if len(name.split())<2 or not all(ch.isalpha() or ch in " -’'" for ch in name):
            raise HTTPException(422,'Введите фамилию и имя; отчество — по желанию. Без цифр и служебных символов')
        existing=[row for row in db.scalars(select(IntegrationInbox).where(IntegrationInbox.source=='certificates',IntegrationInbox.state=='issued'))
            if row.payload.get('email','').lower()==email and row.payload.get('course_id')==b.course_id and row.payload.get('completion_basis')=='staff_confirmation']
        if existing:
            people={row.payload.get('person_id') for row in existing}
            if None in people or len(people)!=1:raise HTTPException(409,'Связь сертификата неоднозначна; обратитесь к организатору')
            latest=service.latest_certificate(db,next(iter(people)),b.course_id)
            if not latest or not service.certificate_available(db,latest):raise HTTPException(409,'Актуальный сертификат недоступен')
            if latest.payload['full_name']!=name:raise HTTPException(409,'Сертификат уже выдан с другим ФИО; обратитесь к организатору')
            from app.privacy_guard import assert_allowed
            assert_allowed(db,email=email)
            return service.certificate_public(latest)
        return service.certificate_public(service.issue(db,email,b.course_id,name))

class Resend(deps.Body):
    request_key:str=Field(min_length=8,max_length=100)
@router.post('/orders/{oid}/payment-invitation')
def resend(oid:str,b:Resend,admin=Depends(deps.crm_actor)):
    deps.staff_owner(admin)
    with deps.Session.begin() as db:
        order=db.scalar(select(Order).where(Order.id==oid).with_for_update())
        if not order:raise HTTPException(404,'Заказ не найден')
        project_access(db,admin,order.project_id);profile=db.get(Profile,order.profile_id)
        payment=db.scalar(select(Payment).where(Payment.order_id==oid,Payment.kind=='payment',Payment.provider.in_(['yookassa','robokassa'])).order_by(Payment.created_at.desc()).limit(1))
        if not payment:raise HTTPException(409,'Нет подтверждённой рабочей оплаты для приглашения')
        row=service.queue_payment_receipt(db,payment.id,order,profile,balance(db,order),suffix=b.request_key)
        if not row:raise HTTPException(409,'Для этой операции автоматическое приглашение не предусмотрено')
        audit(db,admin,'course_invitation.queued',order_id=oid,event_id=row.event_id)
        return {'status':row.state,'note':'Письмо поставлено в очередь SIGNAL. Проверьте регламент и результат отправки.'}
