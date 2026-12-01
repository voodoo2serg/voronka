"""CRM portal surfaces: payment providers UX, mail status, period analytics, chrome links."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select, func, and_

from app.crm_deps import Session, crm_actor
from app.crm_models import Profile, Payment, Order, Campaign, OutreachBatch, ProviderEvent
from app.crm_service import project_access, assigned_profile_filter, manager_scope
from app.db import Outbox, Connection
from app import portals

router = APIRouter()


def _parse_dt(value: str | None, *, end: bool = False) -> datetime | None:
    if not value:
        return None
    raw = value.strip()
    try:
        if len(raw) == 10 and raw[4] == "-" and raw[7] == "-":
            # date-only
            dt = datetime.fromisoformat(raw).replace(tzinfo=timezone.utc)
            if end:
                return dt.replace(hour=23, minute=59, second=59, microsecond=999999)
            return dt
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError as exc:
        raise HTTPException(422, "Некорректная дата периода") from exc


@router.get("/portals")
def portals_chrome(admin=Depends(crm_actor)):
    return {
        "host_aware": True,
        "crm_host": portals.PORTAL_HOSTS["crm"],
        "links": portals.portal_chrome(admin.role),
        "mailu_webmail": portals.MAILU_WEBMAIL_URL,
        "voronka_ops": portals.voronka_public_base() + "/ops/",
        "role": admin.role,
    }


@router.get("/sales-runbook")
def sales_runbook(admin=Depends(crm_actor)):
    """FUNC-L2: honest sandbox vs live gates for CRM «Работа сегодня» / ops."""
    return portals.sales_runbook()


@router.get("/projects/{pid}/work-today")
def work_today(pid: str, limit: int = 40, admin=Depends(crm_actor)):
    """FUNC-L1: one sales contour for CRM HQ «Работа сегодня»."""
    from app.work_today import work_today_for_project

    with Session() as db:
        project_access(db, admin, pid)
        return work_today_for_project(db, admin, pid, limit=limit)


@router.get("/projects/{pid}/payment-providers")
def payment_providers(pid: str, request: Request, admin=Depends(crm_actor)):
    with Session() as db:
        project_access(db, admin, pid)
        if manager_scope(admin):
            orders = list(
                db.scalars(
                    select(Order)
                    .join(Profile, Profile.id == Order.profile_id)
                    .where(Order.project_id == pid, Profile.owner_id == admin.telegram_id)
                )
            )
        else:
            orders = list(db.scalars(select(Order).where(Order.project_id == pid)))
        order_ids = [o.id for o in orders]
        payments = []
        if order_ids:
            payments = list(db.scalars(select(Payment).where(Payment.order_id.in_(order_ids))))
        received = sum(p.amount_minor for p in payments if p.kind == "payment")
        refunded = sum(p.amount_minor for p in payments if p.kind == "refund")
        last = db.scalar(
            select(ProviderEvent)
            .where(ProviderEvent.provider == "robokassa")
            .order_by(ProviderEvent.created_at.desc())
            .limit(1)
        )
        robokassa = portals.robokassa_status()
        yookassa = portals.yookassa_skeleton()
        # Prefer request host when already on crm.* so ResultURL/FailURL/webhook match the live vhost.
        host = portals.normalize_host(request.headers.get("host"))
        if portals.is_crm_host(host):
            scheme = request.headers.get("x-forwarded-proto") or request.url.scheme or "https"
            base = f"{scheme}://{host}"
            robokassa["result_url"] = f"{base}/api/crm/robokassa/result"
            robokassa["fail_url"] = f"{base}/api/crm/robokassa/fail"
            yookassa["webhook_url"] = f"{base}/api/crm/yookassa/webhook"
        robokassa["last_result"] = (
            {
                "id": last.id,
                "state": last.state,
                "created_at": last.created_at.isoformat() if last.created_at else None,
                "order_id": last.order_id,
                "invoice_id": last.invoice_id,
            }
            if last
            else None
        )
        return {
            "robokassa": robokassa,
            "yookassa": yookassa,
            "stats": {
                "orders_count": len(orders),
                "payments_count": sum(1 for p in payments if p.kind == "payment"),
                "refunds_count": sum(1 for p in payments if p.kind == "refund"),
                "received_minor": received,
                "refunded_minor": refunded,
                "source": "Payment/Order",
            },
        }


@router.get("/projects/{pid}/mail-status")
def mail_status(pid: str, admin=Depends(crm_actor)):
    with Session() as db:
        project_access(db, admin, pid)
        row = db.scalar(select(Connection).where(Connection.project_id == pid, Connection.platform == "email"))
        status = portals.mail_status()
        status["email_connection"] = (
            {"id": row.id, "name": row.name, "active": row.active, "platform": row.platform} if row else None
        )
        status["messenger_blasts_url"] = portals.voronka_public_base() + "/ops/"
        status["messenger_note"] = "Мессенджер-рассылки — voronka.solo-pr.ru/ops/ (Рассылки). Не дублируем bot ops в CRM."
        return status


@router.get("/projects/{pid}/analytics")
def period_analytics(pid: str, from_date: str | None = None, to_date: str | None = None, admin=Depends(crm_actor)):
    start = _parse_dt(from_date) or datetime(1970, 1, 1, tzinfo=timezone.utc)
    end = _parse_dt(to_date, end=True) or datetime.now(timezone.utc)
    if start > end:
        raise HTTPException(422, "Дата начала позже даты конца")
    with Session() as db:
        project_access(db, admin, pid)
        profile_filter = assigned_profile_filter(admin)

        contacts_q = select(Profile).where(
            Profile.project_id == pid,
            profile_filter,
            Profile.created_at >= start,
            Profile.created_at <= end,
        )
        contacts = list(db.scalars(contacts_q))
        by_source: dict[str, int] = {}
        for c in contacts:
            key = c.source or "manual"
            by_source[key] = by_source.get(key, 0) + 1

        if manager_scope(admin):
            orders = list(
                db.scalars(
                    select(Order)
                    .join(Profile, Profile.id == Order.profile_id)
                    .where(
                        Order.project_id == pid,
                        Profile.owner_id == admin.telegram_id,
                        Order.created_at >= start,
                        Order.created_at <= end,
                    )
                )
            )
            order_ids_all = [
                o.id
                for o in db.scalars(
                    select(Order)
                    .join(Profile, Profile.id == Order.profile_id)
                    .where(Order.project_id == pid, Profile.owner_id == admin.telegram_id)
                )
            ]
        else:
            orders = list(
                db.scalars(
                    select(Order).where(
                        Order.project_id == pid,
                        Order.created_at >= start,
                        Order.created_at <= end,
                    )
                )
            )
            order_ids_all = list(db.scalars(select(Order.id).where(Order.project_id == pid)))

        payments = []
        if order_ids_all:
            payments = list(
                db.scalars(
                    select(Payment).where(
                        Payment.order_id.in_(order_ids_all),
                        Payment.created_at >= start,
                        Payment.created_at <= end,
                    )
                )
            )
        received = sum(p.amount_minor for p in payments if p.kind == "payment")
        refunded = sum(p.amount_minor for p in payments if p.kind == "refund")

        all_profiles = list(db.scalars(select(Profile).where(Profile.project_id == pid, profile_filter)))
        all_ids = [p.id for p in all_profiles]
        purchasers_total = 0
        if all_ids:
            purchasers_total = db.scalar(
                select(func.count(func.distinct(Order.profile_id)))
                .select_from(Order)
                .join(Payment, and_(Payment.order_id == Order.id, Payment.kind == "payment"))
                .where(Order.project_id == pid, Order.profile_id.in_(all_ids))
            ) or 0

        campaigns = list(db.scalars(select(Campaign).where(Campaign.project_id == pid)))
        conn_ids = list(db.scalars(select(Connection.id).where(Connection.project_id == pid)))
        outbox_sent = outbox_failed = outbox_unknown = 0
        if conn_ids:
            rows = db.execute(
                select(Outbox.status, func.count())
                .where(
                    Outbox.connection_id.in_(conn_ids),
                    Outbox.created_at >= start,
                    Outbox.created_at <= end,
                )
                .group_by(Outbox.status)
            ).all()
            for status, count in rows:
                if status == "sent":
                    outbox_sent = count
                elif status == "failed":
                    outbox_failed = count
                elif status == "unknown":
                    outbox_unknown = count

        outreach_in_period = list(
            db.scalars(
                select(OutreachBatch).where(
                    OutreachBatch.project_id == pid,
                    OutreachBatch.created_at >= start,
                    OutreachBatch.created_at <= end,
                )
            )
        )

        import os

        lms_configured = bool(
            os.getenv("LMS_END_ENROLLMENT_URL")
            and (os.getenv("LMS_END_WEBHOOK_SECRET") or os.getenv("LMS_M2M_TOKEN"))
        )

        return {
            "from": start.isoformat(),
            "to": end.isoformat(),
            "money": {
                "orders_in_period": len(orders),
                "payments_count": sum(1 for p in payments if p.kind == "payment"),
                "refunds_count": sum(1 for p in payments if p.kind == "refund"),
                "received_minor": received,
                "refunded_minor": refunded,
                "net_minor": received - refunded,
            },
            "contacts": {
                "new": len(contacts),
                "by_source": by_source,
                "purchasers_total": purchasers_total,
            },
            "learning": {
                "available": False,
                "lms_events": lms_configured,
                "attendance": [],
                "sparks": [],
                "note": "Посещаемость/«огоньки» появятся когда LMS-21/22 начнут слать signed events. CRM только читает — BBB не хостит.",
                "lms_portal": portals.PORTAL_URLS["lms"],
            },
            "comms": {
                "campaigns_total": len(campaigns),
                "campaigns_by_state": _count_by(campaigns, "state"),
                "outbox_sent": outbox_sent,
                "outbox_failed": outbox_failed,
                "outbox_unknown": outbox_unknown,
                "outreach_batches_in_period": len(outreach_in_period),
            },
        }


def _count_by(rows, attr: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for row in rows:
        key = getattr(row, attr, None) or "unknown"
        out[key] = out.get(key, 0) + 1
    return out


@router.get("/staff/cms-matrix")
def staff_cms_matrix(admin=Depends(crm_actor)):
    """Manual sync checklist with CMS zone matrix (SPO-23). No second learner matrix."""
    return {
        "source_of_truth": "cms.solo-pr.ru · Администраторы и роли (SPO-23)",
        "cms_url": portals.PORTAL_URLS["cms"] + "/admin",
        "crm_roles": [
            {"id": "owner", "label": "Владелец", "maps_to_cms_zone": "crm=owner"},
            {"id": "editor", "label": "Партнёр", "maps_to_cms_zone": "crm=partner"},
            {"id": "manager", "label": "Менеджер", "maps_to_cms_zone": "crm=manager"},
        ],
        "checklist": [
            {"id": "cms_matrix", "label": "Матрица зон назначена в CMS", "auto": False},
            {"id": "crm_staff", "label": "Сотрудник создан в CRM (login/роль)", "auto": True},
            {"id": "no_learner_matrix", "label": "Нет второй матрицы ученика в CRM", "auto": True, "done": True},
            {"id": "keycloak", "label": "Синхронизация Keycloak groups — позже", "auto": False, "done": False},
        ],
        "sync": "manual_v1",
        "actor_role": admin.role,
    }


@router.post("/yookassa/webhook")
async def yookassa_webhook(request: Request):
    """Verify provider state, bind the checkout and settle only actual live payments."""
    import hashlib
    import json
    import os

    from app.crm_models import Invoice, Order, Payment, ProviderEvent, PaymentCheckout
    from app.crm_service import uid, balance
    from app.db import now as db_now
    from app.entitlement import queue_for_payment
    from app import ledger
    from app import payment_vault
    from app import staff_alerts

    payment_vault.ensure_runtime(force=True)

    raw = await request.body()
    if len(raw) > 65536:
        raise HTTPException(413, "Notification too large")
    try:
        payload = json.loads(raw.decode("utf-8") or "{}")
    except json.JSONDecodeError as exc:
        raise HTTPException(400, "Неверный JSON") from exc

    from app.yookassa_verification import verified_payment, amount_minor as verified_amount_minor

    if not isinstance(payload, dict):
        raise HTTPException(400, "Invalid notification")
    event_type = str(payload.get("event") or "")
    if event_type=='refund.succeeded':
        from app.catalog_finance import receive_refund
        obj=payload.get('object') if isinstance(payload.get('object'),dict) else {}
        return await receive_refund(Session,str(obj.get('id') or ''),str(obj.get('payment_id') or ''))
    if event_type not in {"payment.succeeded", "payment.canceled", "payment.waiting_for_capture"}:
        return {"ok": True, "ignored": "unsupported_event"}
    obj = payload.get("object") if isinstance(payload.get("object"), dict) else {}
    external_id = str(obj.get("id") or payload.get("id") or "")
    from app.merchant_auth import notification_auth, using_merchant
    raw_metadata = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
    hint = str(raw_metadata.get("invoice_id") or "")
    with Session() as lookup:
        merchant = notification_auth(lookup, external_id, hint)
    with using_merchant(merchant):
        obj = await verified_payment(external_id)
    status = str(obj.get("status") or "")
    if event_type != f"payment.{status}":
        return {"ok": True, "ignored": "stale_notification"}
    metadata = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
    invoice_id = str(metadata.get("invoice_id") or metadata.get("InvId") or "")
    amount_minor = verified_amount_minor(obj)
    event_key = f"yookassa:{external_id}:{event_type}:{status}"
    paid = status == "succeeded" and obj.get("paid") is True
    if status == "succeeded" and not paid:
        raise HTTPException(409, "Succeeded payment is not marked paid")

    with Session.begin() as db:
        # All paths lock order -> invoice -> checkout, including concurrent retries.
        binding = db.scalar(select(PaymentCheckout).where(PaymentCheckout.invoice_id == invoice_id))
        if not binding:
            raise HTTPException(409, "Payment is not bound to a YooKassa checkout")
        order_row = db.scalar(select(Order).where(Order.id == binding.order_id).with_for_update())
        prior = db.scalar(
            select(ProviderEvent).where(ProviderEvent.provider == "yookassa", ProviderEvent.event_key == event_key)
        )
        if prior:
            return {"ok": True, "duplicate": True}
        order_id = None
        invoice = db.scalar(select(Invoice).where(Invoice.id == invoice_id).with_for_update()) if invoice_id else None
        attempt = db.scalar(select(PaymentCheckout).where(PaymentCheckout.invoice_id == invoice_id).with_for_update())
        if (not attempt or attempt.provider != "yookassa" or attempt.shop_id != merchant[0]
                or (attempt.external_id and attempt.external_id != external_id)):
            raise HTTPException(409, "Payment is not bound to a YooKassa checkout")
        if not invoice or invoice.amount_minor != amount_minor:
            raise HTTPException(409, "Invoice or amount mismatch")
        if obj.get("test") is not invoice.test:
            raise HTTPException(409, "Payment mode mismatch")
        if paid and (not order_row or order_row.state != "open"):
            raise HTTPException(409, "Order is not open; reconcile payment manually")
        if paid and not invoice.test and invoice.state != "paid" and balance(db, order_row)["balance_minor"] < amount_minor:
            raise HTTPException(409, "Payment exceeds outstanding balance; reconcile manually")
        attempt.external_id = external_id
        attempt.state = status
        order_id = invoice.order_id
        row = ProviderEvent(
            id=uid(),
            provider="yookassa",
            event_key=event_key,
            order_id=order_id,
            invoice_id=invoice.id if invoice else None,
            payload_redacted={
                "event": event_type,
                "status": status,
                "id": external_id,
                "amount_minor": amount_minor,
            },
            payload_hash=hashlib.sha256(raw).hexdigest(),
            state="received",
            verified_at=db_now(),
            created_at=db_now(),
        )
        db.add(row)
        db.flush()
        if invoice.test:
            row.state = "processed"
            row.processed_at = db_now()
            return {"ok": True, "sandbox": True}
        project_id = None
        order_row = db.get(Order, order_id) if order_id else None
        if order_row:
            project_id = order_row.project_id
        if paid and invoice and invoice.state != "paid" and amount_minor > 0:
            # Disabling NEW checkouts must not discard money already accepted by the provider.
            live_intent = not invoice.test
            if live_intent:
                payment = Payment(
                    id=uid(),
                    order_id=invoice.order_id,
                    provider="yookassa",
                    external_id=external_id or event_key,
                    amount_minor=amount_minor,
                    evidence="verified yookassa webhook",
                )
                db.add(payment)
                db.flush()
                if order_row:
                    ledger.allocate_payment(db, payment, order_row)
                    contract=(order_row.snapshot or {}).get('catalog')
                    if contract:
                        from app.catalog_models import CatalogAction
                        mode=contract['service']['receipt_mode']
                        registration=obj.get('receipt_registration')
                        db.add(CatalogAction(id=uid(),order_id=order_row.id,kind='payment_receipt',request_key='payment-receipt:'+external_id,
                            external_id=external_id,payload={'payment_id':external_id,'amount_minor':amount_minor},actor_id=0,
                            state=({'succeeded':'succeeded','canceled':'failed'}.get(registration,'pending') if mode=='provider' else 'needs_manual'),
                            evidence={'source':'provider' if mode=='provider' else 'operator_required','receipt_registration':registration or 'unknown'}))
                    # A course right is created only AFTER verified live payment, never at checkout.
                    from app.crm_models import AccessGrant
                    snapshot = order_row.snapshot or {}
                    course_id = (snapshot.get("config") or {}).get("course_id")
                    if (snapshot.get("source") in {"solo_pr_checkout","service_catalog"} and isinstance(course_id, str)
                            and course_id.strip() and balance(db, order_row)["fully_paid"]):
                        if not db.scalar(select(AccessGrant).where(AccessGrant.order_id == order_row.id,
                                AccessGrant.resource == course_id, AccessGrant.capability == "course.view")):
                            db.add(AccessGrant(id=uid(), order_id=order_row.id, resource=course_id,
                                               capability="course.view", min_paid_percent=100))
                queue_for_payment(db, payment)
            invoice.state = "paid"
            staff_alerts.fire_payment_alerts(
                db,
                kind="paid",
                project_id=project_id,
                order_id=invoice.order_id,
                amount_minor=amount_minor,
                paid=True,
                provider="yookassa",
            )
            if amount_minor:
                staff_alerts.fire_payment_alerts(
                    db,
                    kind="amount_threshold",
                    project_id=project_id,
                    order_id=invoice.order_id,
                    amount_minor=amount_minor,
                    paid=True,
                    provider="yookassa",
                )
        elif status == "canceled" and order_id:
            staff_alerts.fire_payment_alerts(
                db,
                kind="not_paid",
                project_id=project_id,
                order_id=order_id,
                amount_minor=amount_minor,
                paid=False,
                provider="yookassa",
            )
        row.state = "processed"
        row.processed_at = db_now()
    return {"ok": True}
