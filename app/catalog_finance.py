"""Explicit owner financial commands. No POST happens during prepare or automatic polling."""
from datetime import timedelta,timezone
import os
from urllib.parse import quote
from sqlalchemy import select
from fastapi import HTTPException
from app.catalog_models import CatalogAction
from app.crm_models import Order,Payment,Profile,AccessGrant
from app.crm_service import uid,balance
from app.db import now
from app import ledger
from app.entitlement import queue_for_payment
from app.yookassa import credentials,provider_request
from app.yookassa_verification import verified_payment,amount_minor

def prepare(db,order,kind,key,actor,reason,payment_id='',amount=0):
    db.scalar(select(Order).where(Order.id==order.id).with_for_update())
    prior=db.scalar(select(CatalogAction).where(CatalogAction.order_id==order.id,CatalogAction.request_key==key))
    if prior:
        if prior.kind!=kind:raise HTTPException(409,'Ключ использован для другого действия')
        return prior
    contract=order.snapshot.get('catalog')
    if not contract:raise HTTPException(422,'У заказа нет зафиксированных условий нового каталога')
    payments=list(db.scalars(select(Payment).where(Payment.order_id==order.id,Payment.provider=='yookassa',Payment.kind=='payment').order_by(Payment.created_at)))
    if kind=='fulfill':
        if balance(db,order)['paid_minor']!=order.total_minor:raise HTTPException(409,'Перед закрытием нужна полная оплата ровно по сумме заказа')
        if db.scalar(select(CatalogAction).where(CatalogAction.order_id==order.id,CatalogAction.kind=='fulfill',CatalogAction.state.notin_(['failed']))):
            raise HTTPException(409,'Закрытие уже подготовлено; повторите или сверьте прежнее действие')
        if not payments and order.total_minor:raise HTTPException(422,'Для этих оплат требуется ручное закрытие с подтверждением внешних документов')
        payload={'reason':reason,'payment_id':payments[-1].external_id if payments else '', 'amount_minor':order.total_minor}
    else:
        payment=db.get(Payment,payment_id)
        if not payment or payment.order_id!=order.id or payment.provider!='yookassa' or payment.kind!='payment':raise HTTPException(422,'Выберите рабочую оплату ЮKassa этого заказа')
        pending=list(db.scalars(select(CatalogAction).where(CatalogAction.order_id==order.id,CatalogAction.kind=='refund',CatalogAction.state.in_(['prepared','creating','pending']))))
        if amount<=0 or amount>balance(db,order)['paid_minor']-sum(p.payload['amount_minor'] for p in pending):raise HTTPException(422,'Возврат превышает доступную сумму с учётом подготовленных операций')
        earlier=list(db.scalars(select(CatalogAction).where(CatalogAction.order_id==order.id,CatalogAction.kind=='refund',CatalogAction.state.notin_(['failed','canceled']))))
        available=payment.amount_minor-sum(p.payload['amount_minor'] for p in earlier if p.payload.get('payment_id')==payment.external_id)
        if amount>available:raise HTTPException(422,'Возврат превышает остаток выбранного платежа')
        payload={'reason':reason,'payment_id':payment.external_id,'amount_minor':amount}
    row=CatalogAction(id=uid(),order_id=order.id,kind=kind,request_key=key,payload=payload,actor_id=actor)
    from app.crm_models import PaymentCheckout
    attempt = db.scalar(select(PaymentCheckout).where(PaymentCheckout.external_id == payload.get('payment_id')))
    row.connection_id = attempt.connection_id if attempt else None
    db.add(row);db.flush();return row

def receipt(order,profile,amount,mode):
    spec=order.snapshot['catalog']['service']
    return {'customer':{'email':profile.email},'items':[{'description':spec['name'][:128],'quantity':'1.000',
        'amount':{'value':f'{amount//100}.{amount%100:02d}','currency':'RUB'},'vat_code':spec['vat_code'],'payment_mode':mode,'payment_subject':'service'}]}

async def execute(Session,action_id):
    with Session.begin() as db:
        a=db.scalar(select(CatalogAction).where(CatalogAction.id==action_id).with_for_update())
        if not a:raise HTTPException(404,'Действие не найдено')
        if a.state in ('pending','succeeded','manual_confirmed'):return {'id':a.id,'state':a.state}
        if a.state not in ('prepared','creating'):raise HTTPException(409,'Проверьте состояние действия')
        if a.created_at.replace(tzinfo=timezone.utc)<now()-timedelta(hours=23):raise HTTPException(409,'Старую неопределённую операцию сначала сверьте с провайдером')
        order=db.get(Order,a.order_id);profile=db.get(Profile,order.profile_id);spec=order.snapshot['catalog']['service']
        if spec['receipt_mode'] in ('external','not_required') and a.kind=='fulfill':
            a.state='needs_manual';return {'id':a.id,'state':a.state,'note':'Нужно отдельное подтверждение внешнего документа или применимого основания'}
        if os.getenv('YOOKASSA_ENABLED','0')!='1':raise HTTPException(503,'ЮKassa выключена для новых финансовых действий')
        from app.merchant_auth import payment_auth
        auth=payment_auth(db,a.payload['payment_id'],credentials)
        amount=a.payload['amount_minor'];payment_id=a.payload['payment_id'];kind=a.kind
        if kind=='fulfill':
            if balance(db,order)['paid_minor']!=order.total_minor:raise HTTPException(409,'Оплата изменилась; пересчитайте закрытие')
            payload={**receipt(order,profile,amount,'full_payment'),'type':'payment','send':True,'payment_id':payment_id,
                'settlements':[{'type':'prepayment','amount':{'value':f'{amount//100}.{amount%100:02d}','currency':'RUB'}}]}
        else:
            payload={'payment_id':payment_id,'amount':{'value':f'{amount//100}.{amount%100:02d}','currency':'RUB'},'description':a.payload['reason'][:200]}
            if spec['receipt_mode']=='provider':
                fulfilled=db.scalar(select(CatalogAction).where(CatalogAction.order_id==order.id,CatalogAction.kind=='fulfill',CatalogAction.state.in_(['succeeded','manual_confirmed'])))
                payload['receipt']=receipt(order,profile,amount,'full_payment' if fulfilled else 'full_prepayment' if amount==order.total_minor else 'partial_prepayment')
        a.state='creating'
    from app.merchant_auth import using_merchant
    with using_merchant(auth):
        original=await verified_payment(payment_id)
    if original.get('test') is not False or original.get('paid') is not True or original.get('status')!='succeeded':raise HTTPException(409,'Действие допускается только для подтверждённого рабочего платежа')
    data=await provider_request('POST','/receipts' if kind=='fulfill' else '/refunds',auth=auth,payload=payload,request_key=action_id)
    if data.get('payment_id')!=payment_id or not isinstance(data.get('id'),str):raise HTTPException(502,'Ответ не соответствует финансовому действию')
    with Session.begin() as db:
        a=db.scalar(select(CatalogAction).where(CatalogAction.id==action_id).with_for_update())
        if a.external_id and a.external_id!=data['id']:raise HTTPException(409,'Идентификатор операции изменился')
        a.external_id=data['id'];a.state='pending';a.evidence={'source':'provider','last_status':data.get('status'),'checked_at':now().isoformat()}
    await refresh(Session,action_id)
    with Session() as db:
        a=db.get(CatalogAction,action_id);return {'id':a.id,'state':a.state}

async def receive_refund(Session,refund_id,payment_id_hint=''):
    from app.merchant_auth import payment_auth
    with Session() as lookup:
        action=lookup.scalar(select(CatalogAction).where(CatalogAction.external_id==refund_id,
            CatalogAction.kind=='refund'))
        auth=payment_auth(lookup,action.payload.get('payment_id','') if action else payment_id_hint,credentials)
    if not refund_id or len(refund_id)>100:raise HTTPException(422,'Неверный возврат')
    data=await provider_request('GET','/refunds/'+quote(refund_id,safe=''),auth=auth)
    if data.get('id')!=refund_id or data.get('status')!='succeeded':return {'ok':True,'pending':True}
    from app.merchant_auth import payment_auth, using_merchant
    with Session() as lookup:
        auth=payment_auth(lookup,str(data.get('payment_id') or ''),credentials)
    with using_merchant(auth):
        original=await verified_payment(str(data.get('payment_id') or ''))
    if original.get('test') is not False or original.get('paid') is not True or original.get('status')!='succeeded':raise HTTPException(409,'Только подтверждённый рабочий платёж может менять деньги')
    amount=amount_minor(data)
    with Session.begin() as db:
        payment=db.scalar(select(Payment).where(Payment.external_id==data['payment_id'],Payment.provider=='yookassa',Payment.kind=='payment'))
        if not payment:raise HTTPException(409,'Исходная оплата не найдена; нужна ручная сверка')
        order=db.scalar(select(Order).where(Order.id==payment.order_id).with_for_update())
        prior=db.scalar(select(Payment).where(Payment.provider=='yookassa',Payment.external_id==refund_id))
        if prior:return {'ok':True,'duplicate':True}
        if amount>payment.amount_minor or amount>balance(db,order)['paid_minor']:raise HTTPException(409,'Возврат требует сверки: сумма превышает текущий остаток')
        refund=Payment(id=uid(),order_id=order.id,provider='yookassa',external_id=refund_id,amount_minor=amount,kind='refund',evidence='Verified YooKassa refund of '+payment.external_id)
        db.add(refund);db.flush();ledger.record_refund_ledger(db,refund,order,reason=refund.evidence);queue_for_payment(db,refund)
        action=db.scalar(select(CatalogAction).where(CatalogAction.external_id==refund_id,CatalogAction.kind=='refund'))
        if not action:
            action=CatalogAction(id=uid(),order_id=order.id,kind='refund',request_key='provider-refund:'+refund_id,payload={'payment_id':payment.external_id,'amount_minor':amount,'reason':'Возврат в кабинете провайдера'},actor_id=0)
            db.add(action)
        action.state='succeeded';action.external_id=refund_id;action.evidence={'source':'provider','verified_at':now().isoformat(),'receipt_registration':data.get('receipt_registration','unknown')}
        if order.snapshot.get('catalog'):
            mode=order.snapshot['catalog']['service']['receipt_mode']
            registration=data.get('receipt_registration')
            state=({'succeeded':'succeeded','canceled':'failed'}.get(registration,'pending') if mode=='provider' else 'needs_manual')
            db.add(CatalogAction(id=uid(),order_id=order.id,kind='refund_receipt',request_key='refund-receipt:'+refund_id,
                external_id=refund_id,payload={'refund_id':refund_id,'payment_id':payment.external_id,'amount_minor':amount},actor_id=0,state=state,
                evidence={'source':'provider' if mode=='provider' else 'operator_required','status':registration or 'unknown'}))
    return {'ok':True,'verified_refund':True}

async def refresh(Session,action_id):
    with Session() as db:
        a=db.get(CatalogAction,action_id)
        if not a or a.state not in {'pending','needs_review'} or not a.external_id:return
        kind,external,order_id=a.kind,a.external_id,a.order_id
        payment_id=a.payload.get('payment_id')
        from app.merchant_auth import payment_auth
        auth=payment_auth(db,payment_id or external,credentials)
    if kind=='payment_receipt':
        from app.merchant_auth import using_merchant
        with using_merchant(auth):
            data=await verified_payment(external)
        if data.get('test') is not False or data.get('paid') is not True:raise HTTPException(409,'Нельзя подтвердить рабочий чек по тестовому или неоплаченному платежу')
        with Session.begin() as db:
            a=db.scalar(select(CatalogAction).where(CatalogAction.id==action_id).with_for_update())
            a.state={'succeeded':'succeeded','canceled':'failed'}.get(data.get('receipt_registration'),'pending')
            a.evidence={'source':'provider','receipt_registration':data.get('receipt_registration','unknown'),'verified_at':now().isoformat()}
        return
    if kind in ('refund','refund_receipt'):
        data=await provider_request('GET','/refunds/'+quote(external,safe=''),auth=auth)
        if data.get('id')!=external or data.get('payment_id')!=payment_id:raise HTTPException(409,'Возврат не совпадает с заказом')
        if kind=='refund' and data.get('status')=='succeeded':return await receive_refund(Session,external)
        state=({'succeeded':'succeeded','canceled':'failed'}.get(data.get('receipt_registration'),'pending') if kind=='refund_receipt'
               else 'failed' if data.get('status')=='canceled' else 'pending')
        with Session.begin() as db:
            a=db.scalar(select(CatalogAction).where(CatalogAction.id==action_id).with_for_update());a.state=state
            a.evidence={'source':'provider','status':data.get('status'),'receipt_registration':data.get('receipt_registration'),'verified_at':now().isoformat()}
        return
    data=await provider_request('GET','/receipts/'+quote(external,safe=''),auth=auth)
    if data.get('id')!=external or data.get('payment_id')!=payment_id or data.get('type')!='payment':raise HTTPException(409,'Чек не совпадает с закрываемой услугой')
    with Session.begin() as db:
        a=db.scalar(select(CatalogAction).where(CatalogAction.id==action_id).with_for_update())
        a.state={'succeeded':'succeeded','canceled':'failed'}.get(data.get('status'),'pending')
        a.evidence={'source':'provider','status':data.get('status'),'verified_at':now().isoformat(),'receipt_id':external}

async def poll(Session):
    from app.catalog import enabled
    if not enabled():
        return 0
    from sqlalchemy import or_
    with Session() as db:
        ids=list(db.scalars(select(CatalogAction.id).where(CatalogAction.state=='pending',
            or_(CatalogAction.next_poll_at.is_(None),CatalogAction.next_poll_at<=now()))
            .order_by(CatalogAction.next_poll_at.asc().nullsfirst(),CatalogAction.created_at,CatalogAction.id).limit(10)))
    for ident in ids:
        with Session.begin() as db:
            action=db.scalar(select(CatalogAction).where(CatalogAction.id==ident,
                CatalogAction.state=='pending').with_for_update(skip_locked=True))
            if not action:
                continue
            action.poll_attempts+=1
            action.next_poll_at=now()+timedelta(seconds=min(3600,30*2**min(action.poll_attempts,7)))
        error=''
        try:
            await refresh(Session,ident)
        except HTTPException as exc:
            error='provider_'+str(exc.status_code)
        except Exception as exc:
            error=type(exc).__name__[:120]
        with Session.begin() as db:
            action=db.get(CatalogAction,ident)
            action.poll_error=error
            if error and action.poll_attempts>=12:
                action.state='needs_review'
    return len(ids)
