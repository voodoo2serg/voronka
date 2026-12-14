"""Read models over native orders/payments; never infer payment from a redirect."""
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select, func, case, or_

from app import crm_deps as deps
from app.crm_models import Order, Profile, Payment, PaymentCheckout, AccessGrant, IntegrationOutbox, OidcLink
from app.catalog_models import CatalogAction
from app.crm_service import project_access, assigned_profile_filter, get_profile, balance
from app.access_policy import access_reasons

router = APIRouter()


def visible(db, admin, oid):
    order = db.get(Order, oid)
    if not order:
        raise HTTPException(404, 'Заказ не найден')
    get_profile(db, admin, order.profile_id)
    project_access(db, admin, order.project_id)
    return order


def payment_state(order, paid):
    if order.state in {'canceled','cancelled'}:
        return 'canceled'
    if order.total_minor==0:return 'free'
    if paid >= order.total_minor:
        return 'paid'
    return 'partial' if paid > 0 else 'unpaid'


@router.get('/projects/{pid}/sales')
def orders(pid: str, q: str = Query(default='', max_length=200),
           payment: Literal['all', 'paid', 'partial', 'unpaid', 'canceled', 'free'] = 'all',
           since: datetime | None = None, until: datetime | None = None,
           offset: int = Query(default=0, ge=0), limit: int = Query(default=50, ge=1, le=100),
           admin=Depends(deps.crm_actor)):
    for value in [since, until]:
        if value and value.tzinfo is None:
            raise HTTPException(422, 'Укажите дату с часовым поясом')
    if since and until and since > until:
        raise HTTPException(422, 'Начало периода позже окончания')
    with deps.Session() as db:
        project_access(db, admin, pid)
        sums = select(Payment.order_id.label('oid'), func.sum(case(
            (Payment.kind == 'payment', Payment.amount_minor), else_=-Payment.amount_minor
        )).label('paid')).group_by(Payment.order_id).subquery()
        paid = func.coalesce(sums.c.paid, 0)
        query = select(Order, Profile, paid).join(Profile, Order.profile_id == Profile.id).outerjoin(
            sums, sums.c.oid == Order.id).where(Order.project_id == pid, Profile.project_id == pid,
                                               assigned_profile_filter(admin))
        if q:
            escaped = q.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
            pattern = '%' + escaped + '%'
            query = query.where(or_(Profile.name.ilike(pattern, escape='\\'),
                Profile.email.ilike(pattern, escape='\\'), Order.id.ilike(pattern, escape='\\'),
                Order.snapshot['name'].as_string().ilike(pattern, escape='\\')))
        if since:
            query = query.where(Order.created_at >= since)
        if until:
            query = query.where(Order.created_at <= until)
        if payment == 'canceled':
            query = query.where(Order.state.in_(['canceled','cancelled']))
        elif payment != 'all':
            query = query.where(Order.state.notin_(['canceled','cancelled']))
            if payment == 'paid':
                query = query.where(paid >= Order.total_minor,Order.total_minor>0)
            elif payment == 'free':
                query = query.where(Order.total_minor==0)
            elif payment == 'partial':
                query = query.where(paid > 0, paid < Order.total_minor)
            else:
                query = query.where(paid <= 0, Order.total_minor > 0)
        total = db.scalar(select(func.count()).select_from(query.subquery()))
        rows = db.execute(query.order_by(Order.created_at.desc(), Order.id.desc()).offset(offset).limit(limit)).all()
        items = [{'id': o.id, 'profile_id': p.id, 'name': p.name, 'email': p.email,
            'title': o.snapshot.get('name', 'Услуга'), 'created_at': o.created_at.isoformat(),
            'total_minor': o.total_minor, 'paid_minor': int(amount),
            'balance_minor': max(0, o.total_minor - int(amount)), 'currency': o.snapshot.get('currency', 'RUB'),
            'state': o.state, 'payment_state': payment_state(o, int(amount))} for o, p, amount in rows]
        return {'total': total, 'items': items, 'offset': offset, 'limit': limit}


@router.get('/sales/{oid}')
def order_detail(oid: str, admin=Depends(deps.crm_actor)):
    with deps.Session() as db:
        order = visible(db, admin, oid)
        financial = balance(db, order)
        profile = db.get(Profile, order.profile_id)
        payments = list(db.scalars(select(Payment).where(Payment.order_id == oid).order_by(Payment.created_at.desc())))
        attempts = list(db.scalars(select(PaymentCheckout).where(PaymentCheckout.order_id == oid).order_by(PaymentCheckout.created_at.desc())))
        actions = list(db.scalars(select(CatalogAction).where(CatalogAction.order_id == oid).order_by(CatalogAction.created_at.desc())))
        grants = list(db.scalars(select(AccessGrant).where(AccessGrant.order_id == oid)))
        # A paid order, receipt, invite, account and enrollment are independent facts.
        events = list(db.scalars(select(IntegrationOutbox).where(
            IntegrationOutbox.payload['order_id'].as_string() == oid).order_by(IntegrationOutbox.created_at.desc()).limit(100)))
        contract = order.snapshot.get('catalog') or {}
        return {'order': {'id': order.id, 'project_id': order.project_id, 'profile_id': profile.id,
                'name': profile.name, 'email': profile.email, 'title': order.snapshot.get('name', 'Услуга'),
                'created_at': order.created_at.isoformat(), 'state': order.state, 'total_minor': order.total_minor,
                'academic_complete': order.academic_complete, 'snapshot': order.snapshot, 'catalog': contract, 'installments': order.installments},
            'financial': financial,
            'payments': [{'id': p.id, 'provider': p.provider, 'kind': p.kind, 'amount_minor': p.amount_minor,
                'created_at': p.created_at.isoformat()} for p in payments],
            'attempts': [{'id': p.id, 'state': p.state, 'test': p.request_payload.get('test'),
                'created_at': p.created_at.isoformat()} for p in attempts],
            'receipts': [{'id': a.id, 'kind': a.kind, 'state': a.state} for a in actions],
            'access': [{'resource': g.resource, 'capability': g.capability,
                'available': not access_reasons(order, g, financial),
                'reasons': access_reasons(order, g, financial)} for g in grants],
            'delivery': [{'kind': e.kind, 'destination': e.destination, 'state': e.state,
                'attempts': e.attempts} for e in events],
            'account': {'linked': bool(order.person_id and db.scalar(select(OidcLink.id).where(
                OidcLink.person_id == order.person_id, OidcLink.provisioning_status == 'linked').limit(1)))},
            'can_manage': admin.role == 'owner'}
