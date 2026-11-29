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
class Certificate(deps.Body):
    operation:Literal['list','issue','delivery']='list'
    email:str=Field(min_length=3,max_length=250)
    proof:Literal['site_email_code']
    course_id:str=Field(default='',max_length=200)
    full_name:str=Field(default='',max_length=150)
    certificate_id:str=Field(default='',max_length=36)
    delivery_key:str=Field(default='',max_length=100)
    delivery_status:Literal['queued','accepted','failed','unknown']='queued'

@router.post('/integrations/certificates')
async def certificates(req:Request):
    raw=await req.body()
    if len(raw)>4096:raise HTTPException(413,'Слишком большой запрос')
    if not verify_signed_request(os.getenv('SOLO_PR_WEBHOOK_SECRET',''),raw,req.headers.get('x-solo-timestamp',''),req.headers.get('x-solo-signature','')):
        raise HTTPException(401,'Неверная подпись сайта')
    try:b=Certificate.model_validate_json(raw)
    except ValidationError:raise HTTPException(422,'Проверьте параметры запроса') from None
    from app.crm_service import normalize_email
    try:email=normalize_email(b.email)
    except ValueError:raise HTTPException(422,'Проверьте email') from None
    with deps.Session.begin() as db:
        if b.operation=='list':
            courses={}
            for profile,order,grant in service.eligible(db,email):
                courses.setdefault(grant.resource,{'course_id':grant.resource,'title':str((order.snapshot or {}).get('name') or 'Курс')})
            return {'items':list(courses.values())}
        if b.operation=='delivery':
            row=db.get(IntegrationInbox,b.certificate_id)
            if not row or row.source!='certificates' or row.payload.get('email')!=email:raise HTTPException(404,'Сертификат не найден')
            if not b.delivery_key:raise HTTPException(422,'Нужен ключ доставки')
            from app.person_graph import record_interaction
            record_interaction(db,person_id=row.payload['person_id'],project_id=row.payload['project_id'],kind='certificate.delivery',
                direction='system',channel='email',source_service='solo_pr',external_event_key='certificate-mail:'+b.delivery_key+':'+b.delivery_status,
                payload={'certificate_id':row.id,'status':b.delivery_status})
            return {'ok':True}
        name=' '.join(b.full_name.split())
        if len(name.split())<2 or not all(ch.isalpha() or ch in " -’'" for ch in name):
            raise HTTPException(422,'Введите фамилию и имя; отчество — по желанию. Без цифр и служебных символов')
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
