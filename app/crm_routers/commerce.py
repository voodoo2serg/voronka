"""CRM catalog, orders, payments, Robokassa and access grants."""
import hashlib
import hmac
import os
import secrets
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import Field
from sqlalchemy import select

from app.crm_deps import Body, Session, crm_actor, encode, must, staff_owner, robokassa_ready
from app.crm_models import Product, Promo, Order, Payment, Invoice, AccessGrant, Profile, ProviderEvent, EntitlementJob
from app.crm_service import (
    uid, KINDS, project_access, get_profile, audit, balance, money_minor, manager_scope, project_ids,
)
from app.db import now as db_now
from app.entitlement import queue_for_payment, redact_robokassa_params
from app.projects_domain import (
    course_projects_payload,
    ensure_project_course,
    release_project_course_if_unused,
)
from app import integrations
from app import ledger
from app import person_graph
from app import robokassa_receipt

router = APIRouter()


class ProductBody(Body):
    name: str = Field(min_length=1, max_length=200)
    kind: str = Field(max_length=40)
    description: str = Field(default="", max_length=10000)
    price_minor: int = Field(default=0, ge=0, le=10**12)
    active: bool = True
    config: dict = Field(default_factory=dict)


def _normalize_product_config(config: dict) -> dict:
    """Keep product.config additive; normalize optional LMS course bind (VR-405 / T2)."""
    out = dict(config or {})
    if "course_id" not in out:
        return out
    raw = out.get("course_id")
    if raw is None or raw == "":
        out.pop("course_id", None)
        return out
    if not isinstance(raw, str):
        raise HTTPException(422, "config.course_id должен быть строкой (LMS externalId)")
    course_id = raw.strip()
    if len(course_id) > 200:
        raise HTTPException(422, "config.course_id слишком длинный")
    if course_id:
        out["course_id"] = course_id
    else:
        out.pop("course_id", None)
    return out


def _encode_product(db, row, accessible_ids: set[str] | None = None) -> dict:
    """Product payload + CRM-R11 course→projects (Project name visible on product UI)."""
    out = encode(row)
    cfg = row.config if isinstance(row.config, dict) else {}
    cid = cfg.get("course_id")
    if isinstance(cid, str) and cid.strip():
        out["course_id"] = cid.strip()
        out["course_projects"] = course_projects_payload(db, cid.strip(), accessible_ids=accessible_ids)
    else:
        out["course_id"] = None
        out["course_projects"] = []
    return out


def _course_id_from_config(config) -> str | None:
    if not isinstance(config, dict):
        return None
    raw = config.get("course_id")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


def _sync_product_course_bind(
    db,
    project_id: str,
    config: dict,
    *,
    product_name: str = "",
    previous_course_id: str | None = None,
) -> None:
    """Ensure M2M for current course_id; drop obsolete product-auto bind when course changes/clears."""
    new_cid = _course_id_from_config(config)
    name = (product_name or "").strip()
    if new_cid:
        # Product sync never overwrites a staff-entered label.
        ensure_project_course(
            db,
            project_id,
            new_cid,
            label=name,
            fill_label_if_empty=True,
        )
    old_cid = (previous_course_id or "").strip() or None
    if old_cid and old_cid != new_cid:
        auto_labels = {name} if name else set()
        release_project_course_if_unused(
            db,
            project_id,
            old_cid,
            auto_labels=auto_labels,
        )


@router.get("/projects/{pid}/products")
def products(pid: str, admin=Depends(crm_actor)):
    with Session() as db:
        project_access(db, admin, pid)
        access_ids = set(project_ids(db, admin))
        return [
            _encode_product(db, x, accessible_ids=access_ids)
            for x in db.scalars(select(Product).where(Product.project_id == pid))
        ]


@router.post("/projects/{pid}/products")
def add_product(pid: str, body: ProductBody, admin=Depends(crm_actor)):
    staff_owner(admin)
    if body.kind not in KINDS:
        raise HTTPException(422, "Неизвестный вид продукта")
    data = body.model_dump()
    data["config"] = _normalize_product_config(data.get("config") or {})
    with Session.begin() as db:
        project_access(db, admin, pid)
        row = Product(id=uid(), project_id=pid, **data)
        db.add(row)
        db.flush()
        _sync_product_course_bind(db, pid, row.config or {}, product_name=row.name)
        audit(db, admin, "product.created", product_id=row.id)
        access_ids = set(project_ids(db, admin))
        return _encode_product(db, row, accessible_ids=access_ids)


@router.put("/products/{product_id}")
def update_product(product_id: str, body: ProductBody, admin=Depends(crm_actor)):
    staff_owner(admin)
    if body.kind not in KINDS:
        raise HTTPException(422, "Неизвестный вид продукта")
    data = body.model_dump()
    data["config"] = _normalize_product_config(data.get("config") or {})
    with Session.begin() as db:
        row = must(db.get(Product, product_id)); project_access(db, admin, row.project_id)
        if (row.config or {}).get('catalog_revision_id'):
            raise HTTPException(409,'Опубликованную услугу изменяйте новой версией в разделе «Услуги и цены»')
        previous_course_id = _course_id_from_config(row.config)
        for key, value in data.items(): setattr(row, key, value)
        _sync_product_course_bind(
            db,
            row.project_id,
            row.config or {},
            product_name=row.name,
            previous_course_id=previous_course_id,
        )
        audit(db, admin, "product.updated", product_id=row.id)
        access_ids = set(project_ids(db, admin))
        return _encode_product(db, row, accessible_ids=access_ids)


@router.post("/projects/{pid}/catalog-template")
def catalog_template(pid: str, admin=Depends(crm_actor)):
    staff_owner(admin)
    with Session.begin() as db:
        project_access(db, admin, pid)
        for kind, title in KINDS.items():
            if not db.scalar(select(Product).where(Product.project_id == pid, Product.kind == kind)):
                db.add(Product(id=uid(), project_id=pid, kind=kind, name=title, price_minor=0, active=False,
                               description="Стоимость и условия согласуются перед началом работы"))
        audit(db, admin, "catalog.template", project_id=pid)
    return {"ok": True}


class PromoBody(Body):
    code: str = Field(default="", max_length=60)
    percent: int = Field(ge=1, le=100)
    max_uses: int = Field(default=1, ge=1, le=100000)


@router.post("/projects/{pid}/promos")
def add_promo(pid: str, body: PromoBody, admin=Depends(crm_actor)):
    staff_owner(admin)
    with Session.begin() as db:
        project_access(db, admin, pid)
        code = body.code.strip().upper() or secrets.token_hex(5).upper()
        if db.scalar(select(Promo).where(Promo.project_id == pid, Promo.code == code)):
            raise HTTPException(409, "Код уже существует")
        row = Promo(id=uid(), project_id=pid, code=code, percent=body.percent, max_uses=body.max_uses)
        db.add(row); db.flush()
        audit(db, admin, "promo.created", promo_id=row.id)
        return encode(row)


@router.get("/projects/{pid}/promos")
def promos(pid: str, admin=Depends(crm_actor)):
    with Session() as db:
        project_access(db, admin, pid)
        return [encode(x) for x in db.scalars(select(Promo).where(Promo.project_id == pid))]


class Installment(Body):
    due_at: datetime
    amount_minor: int = Field(gt=0, le=10**12)


class OrderBody(Body):
    profile_id: str
    product_id: str
    request_key: str = Field(min_length=8, max_length=100)
    promo_code: str = Field(default="", max_length=60)
    installments: list[Installment] = Field(default_factory=list, max_length=36)
    agreed_price_minor: int | None = Field(default=None, ge=0, le=10**12)
    price_reason: str = Field(default="", max_length=1000)


@router.post("/projects/{pid}/orders")
def add_order(pid: str, body: OrderBody, admin=Depends(crm_actor)):
    with Session.begin() as db:
        project_access(db, admin, pid)
        prior = db.scalar(select(Order).where(Order.project_id == pid, Order.request_key == body.request_key))
        if prior:
            if prior.profile_id != body.profile_id or prior.product_id != body.product_id:
                raise HTTPException(409, "Ключ уже использован для другого заказа")
            get_profile(db, admin, prior.profile_id)
            return {**encode(prior), **balance(db, prior)}
        profile = get_profile(db, admin, body.profile_id)
        if profile.project_id != pid:
            raise HTTPException(404, "Клиент недоступен")
        product = must(db.get(Product, body.product_id))
        if product.project_id != pid or not product.active:
            raise HTTPException(422, "Продукт не продаётся")
        total, discount = product.price_minor, 0
        if body.agreed_price_minor is not None:
            staff_owner(admin)
            if len(body.price_reason.strip()) < 5:
                raise HTTPException(422, "Укажите основание индивидуальной цены")
            total = body.agreed_price_minor
        base_price = total
        if body.promo_code:
            promo = db.scalar(select(Promo).where(Promo.project_id == pid, Promo.code == body.promo_code.strip().upper()).with_for_update())
            if not promo or not promo.active or promo.reserved >= promo.max_uses:
                raise HTTPException(409, "Промокод недоступен")
            discount = total * promo.percent // 100
            promo.reserved += 1
        total -= discount
        if body.installments and sum(x.amount_minor for x in body.installments) != total:
            raise HTTPException(422, "Сумма взносов должна совпадать с итогом заказа")
        if any(x.due_at.tzinfo is None for x in body.installments):
            raise HTTPException(422, "Укажите часовой пояс взноса")
        person_id = profile.person_id
        if not person_id:
            person_id = person_graph.ensure_person_for_profile(db, profile).id
        row = Order(id=uid(), project_id=pid, profile_id=body.profile_id, product_id=product.id, request_key=body.request_key,
                    person_id=person_id,
                    total_minor=total, installments=[x.model_dump(mode="json") for x in sorted(body.installments, key=lambda x:x.due_at)],
                    snapshot={"name": product.name, "kind": product.kind, "price_minor": base_price, "catalog_price_minor": product.price_minor, "price_reason": body.price_reason, "currency": product.currency,
                              "discount_minor": discount, "promo": body.promo_code.strip().upper(), "config": product.config})
        db.add(row); db.flush()
        ledger.ensure_order_ledger(db, row)
        audit(db, admin, "order.created", order_id=row.id)
        return {**encode(row), **balance(db, row)}


@router.get("/projects/{pid}/orders")
def orders(pid: str, admin=Depends(crm_actor)):
    with Session() as db:
        project_access(db, admin, pid)
        query = select(Order).where(Order.project_id == pid)
        if manager_scope(admin):
            query = query.join(Profile, Profile.id == Order.profile_id).where(Profile.owner_id == admin.telegram_id)
        return [{**encode(o), **balance(db, o)} for o in db.scalars(query.order_by(Order.created_at.desc()))]


@router.post("/orders/{oid}/cancel")
def cancel_order(oid: str, admin=Depends(crm_actor)):
    with Session.begin() as db:
        row = must(db.scalar(select(Order).where(Order.id == oid).with_for_update()))
        project_access(db, admin, row.project_id)
        get_profile(db, admin, row.profile_id)
        if row.state == "cancelled": return {"ok": True}
        if balance(db, row)["paid_minor"]:
            raise HTTPException(409, "У оплаченного заказа сначала оформите возврат")
        row.state = "cancelled"
        if row.snapshot.get("promo"):
            promo = db.scalar(select(Promo).where(Promo.project_id == row.project_id, Promo.code == row.snapshot["promo"]).with_for_update())
            if promo: promo.reserved = max(promo.reserved - 1, 0)
        audit(db, admin, "order.cancelled", order_id=oid)
        return {"ok": True}


class MoneyBody(Body):
    amount_minor: int = Field(gt=0, le=10**12)
    external_id: str = Field(min_length=8, max_length=160)
    kind: Literal["payment", "refund"] = "payment"
    evidence: str = Field(min_length=5, max_length=2000)


@router.post("/orders/{oid}/payments")
def record_money(oid: str, body: MoneyBody, admin=Depends(crm_actor)):
    staff_owner(admin)
    with Session.begin() as db:
        order = must(db.scalar(select(Order).where(Order.id == oid).with_for_update()))
        project_access(db, admin, order.project_id)
        prior = db.scalar(select(Payment).where(Payment.provider == "manual", Payment.external_id == body.external_id))
        if prior:
            if prior.order_id != oid or prior.amount_minor != body.amount_minor or prior.kind != body.kind:
                raise HTTPException(409, "Ключ операции уже использован")
        else:
            if body.kind == "refund" and body.amount_minor > balance(db, order)["paid_minor"]:
                raise HTTPException(422, "Возврат больше подтверждённой оплаты")
            payment = Payment(id=uid(), order_id=oid, provider="manual", **body.model_dump())
            db.add(payment)
            db.flush()
            if body.kind == "payment":
                ledger.allocate_payment(db, payment, order)
                queue_for_payment(db, payment)
                # FUNC-M2: History shows sandbox pay immediately (not only after worker/outbox).
                profile = db.get(Profile, order.profile_id)
                if profile is not None:
                    integrations.record_payment_interaction(
                        db,
                        payment_id=payment.id,
                        order=order,
                        profile=profile,
                        financial=balance(db, order),
                        provider="manual",
                        evidence=body.evidence,
                    )
            else:
                ledger.record_refund_ledger(db, payment, order, reason=body.evidence)
                queue_for_payment(db, payment)
            audit(db, admin, "money.recorded", order_id=oid, amount_minor=body.amount_minor, payment_kind=body.kind)
        return balance(db, order)


class GrantBody(Body):
    resource: str = Field(min_length=1, max_length=200)
    # course.view is canonical for LMS enrollment; course.enter kept as alias.
    capability: Literal["course.view", "course.enter", "video.play", "document.view", "document.download", "archive.view", "live.join", "certificate.issue"]
    min_paid_percent: int = Field(default=100, ge=0, le=100)
    expires_at: datetime | None = None


@router.post("/orders/{oid}/grants")
def grant_access(oid: str, body: GrantBody, admin=Depends(crm_actor)):
    staff_owner(admin)
    with Session.begin() as db:
        order = must(db.scalar(select(Order).where(Order.id == oid).with_for_update())); project_access(db, admin, order.project_id)
        prior = db.scalar(select(AccessGrant).where(AccessGrant.order_id == oid, AccessGrant.resource == body.resource, AccessGrant.capability == body.capability))
        if prior:
            raise HTTPException(409, "Такое назначение уже существует")
        if body.expires_at and body.expires_at.tzinfo is None:
            raise HTTPException(422, "Укажите часовой пояс")
        row = AccessGrant(id=uid(), order_id=oid, **body.model_dump())
        db.add(row); db.flush(); audit(db, admin, "grant.created", grant_id=row.id)
        profile = db.get(Profile, order.profile_id)
        financial = balance(db, order)
        threshold_ok = financial["paid_minor"] * 100 >= order.total_minor * row.min_paid_percent
        if threshold_ok:
            integrations.enqueue_access_event(
                db, kind="access.granted", grant=row, order=order, profile=profile, financial=financial
            )
            if row.capability in {"course.view", "course.enter"}:
                integrations.enqueue_enrollment(db, grant=row, order=order, profile=profile, revision=1, revoke=False)
        # Unlock entitlement jobs waiting for a late grant after payment.
        for job in db.scalars(select(EntitlementJob).where(EntitlementJob.order_id == oid, EntitlementJob.state.in_(["waiting_grant", "applied", "pending"]))):
            if job.state in {"waiting_grant", "applied"}:
                job.state = "pending"
            job.updated_at = db_now()
        return encode(row)


@router.get("/orders/{oid}/grants")
def list_grants(oid: str, admin=Depends(crm_actor)):
    """List CRM AccessGrant rows for an order (policy only — LMS enforcement is separate)."""
    with Session() as db:
        order = must(db.get(Order, oid)); project_access(db, admin, order.project_id)
        get_profile(db, admin, order.profile_id)
        return [encode(g) for g in db.scalars(select(AccessGrant).where(AccessGrant.order_id == oid))]


class AcademicBody(Body):
    complete: bool
    evidence: str = Field(min_length=5, max_length=2000)


@router.post("/orders/{oid}/academic")
def academic(oid: str, body: AcademicBody, admin=Depends(crm_actor)):
    staff_owner(admin)
    with Session.begin() as db:
        order = must(db.get(Order, oid)); project_access(db, admin, order.project_id)
        order.academic_complete = body.complete
        if body.complete:
            from app.course_launch import ensure_certificate_grant
            ensure_certificate_grant(db,order)
        audit(db, admin, "academic.confirmed", order_id=oid, evidence=body.evidence, complete=body.complete)
    return {"ok": True}


@router.get("/orders/{oid}/access")
def access(oid: str, resource: str, capability: str, admin=Depends(crm_actor)):
    with Session() as db:
        order = must(db.get(Order, oid)); project_access(db, admin, order.project_id)
        get_profile(db, admin, order.profile_id)
        grant = db.scalar(select(AccessGrant).where(AccessGrant.order_id == oid, AccessGrant.resource == resource, AccessGrant.capability == capability))
        financial = balance(db, order)
        reasons = []
        if not grant: reasons.append("no_grant")
        if order.state != "open": reasons.append("order_inactive")
        if grant and grant.expires_at and grant.expires_at.replace(tzinfo=timezone.utc) <= db_now():
            reasons.append("expired")
        if grant and financial["paid_minor"] * 100 < order.total_minor * grant.min_paid_percent: reasons.append("payment_required")
        if capability == "certificate.issue":
            if not financial["fully_paid"]: reasons.append("full_payment_required")
            if not order.academic_complete: reasons.append("academic_completion_required")
        return {"allow": not reasons, "reasons": reasons, "grant": encode(grant) if grant else None, **financial}


@router.post("/orders/{oid}/robokassa")
def checkout(oid: str, amount_minor: int | None = None, admin=Depends(crm_actor)):
    from app import payment_vault

    payment_vault.ensure_runtime(force=True)
    test = os.getenv("ROBOKASSA_TEST", "1") == "1"
    merchant = os.getenv("ROBOKASSA_LOGIN")
    password = os.getenv("ROBOKASSA_TEST_PASSWORD1" if test else "ROBOKASSA_PASSWORD1")
    if not merchant or not password:
        raise HTTPException(503, "Robokassa не настроена")
    with Session.begin() as db:
        order = must(db.scalar(select(Order).where(Order.id == oid).with_for_update()))
        project_access(db, admin, order.project_id)
        get_profile(db, admin, order.profile_id)
        if order.state != "open":
            raise HTTPException(409, "Заказ закрыт")
        outstanding = balance(db, order)["balance_minor"]
        amount = outstanding if amount_minor is None else amount_minor
        if amount <= 0 or amount > outstanding:
            raise HTTPException(422, "Сумма должна быть в пределах остатка")
        if not test and os.getenv("ROBOKASSA_LIVE_READY") != "1":
            raise HTTPException(503, "Рабочая оплата отключена до настройки фискализации магазина")
        number = str(secrets.randbelow(10**14 - 1) + 1)
        row = Invoice(id=uid(), order_id=oid, number=number, amount_minor=amount, test=test)
        db.add(row)
        value = robokassa_receipt.money_major(amount)
        algorithm = os.getenv("ROBOKASSA_HASH", "sha256").lower()
        if algorithm not in robokassa_receipt.ALLOWED_HASH:
            raise HTTPException(503, "Неизвестный алгоритм Robokassa")
        try:
            receipt = robokassa_receipt.build_receipt(
                amount_minor=amount,
                order_total_minor=order.total_minor,
                snapshot=order.snapshot if isinstance(order.snapshot, dict) else None,
            )
            paid = robokassa_receipt.payment_query(
                merchant=merchant,
                out_sum=value,
                inv_id=number,
                password1=password,
                description=str((order.snapshot or {}).get("name") or "Оплата"),
                is_test=test,
                receipt=receipt,
                algorithm=algorithm,
            )
        except ValueError as exc:
            raise HTTPException(503, f"Фискальный Receipt не собран: {exc}") from exc
        return {
            "url": paid["url"],
            "invoice_id": row.id,
            "test": test,
            "receipt": paid["receipt"],
            "receipt_in_adapter": True,
        }


class YooKassaCheckoutBody(Body):
    request_key: str = Field(min_length=8, max_length=100)


@router.post("/orders/{oid}/yookassa")
async def yookassa_checkout(oid: str, body: YooKassaCheckoutBody, admin=Depends(crm_actor)):
    with Session() as db:
        order = must(db.get(Order, oid))
        project_access(db, admin, order.project_id)
        get_profile(db, admin, order.profile_id)
    from app.yookassa import checkout as create_checkout
    return await create_checkout(Session, oid, body.request_key)


@router.api_route("/robokassa/result", methods=["GET", "POST"])
async def robokassa_result(request: Request):
    from app import payment_vault
    from app import staff_alerts

    payment_vault.ensure_runtime(force=True)
    params = request.query_params if request.method == "GET" else await request.form()
    if any(len(params.getlist(k)) != 1 for k in ("OutSum", "InvId", "SignatureValue")):
        raise HTTPException(400, "Неоднозначные параметры")
    value, number, signature = (str(params[k]) for k in ("OutSum", "InvId", "SignatureValue"))
    if any(k.lower().startswith("shp_") for k in params):
        raise HTTPException(400, "Пользовательские параметры не поддержаны этим адаптером")
    algorithm = os.getenv("ROBOKASSA_HASH", "sha256").lower()
    if algorithm not in {"md5", "sha256", "sha512"}:
        raise HTTPException(503, "Неизвестный алгоритм Robokassa")
    amount = money_minor(value)
    flat = {k: str(params[k]) for k in params.keys()}
    event_key = f"robokassa:{number}:{value}:{hashlib.sha256(signature.lower().encode()).hexdigest()[:24]}"
    with Session.begin() as db:
        invoice = must(db.scalar(select(Invoice).where(Invoice.number == number).with_for_update()))
        password = os.getenv("ROBOKASSA_TEST_PASSWORD2" if invoice.test else "ROBOKASSA_PASSWORD2")
        if not password:
            raise HTTPException(503, "Robokassa не настроена для режима счёта")
        expected = hashlib.new(algorithm, f"{value}:{number}:{password}".encode()).hexdigest()
        if not hmac.compare_digest(expected.lower(), signature.lower()):
            raise HTTPException(403, "Неверная подпись")
        if invoice.amount_minor != amount:
            raise HTTPException(400, "Сумма не совпадает")
        prior_event = db.scalar(select(ProviderEvent).where(ProviderEvent.provider == "robokassa", ProviderEvent.event_key == event_key))
        if not prior_event:
            prior_event = ProviderEvent(
                id=uid(),
                provider="robokassa",
                event_key=event_key,
                order_id=invoice.order_id,
                invoice_id=invoice.id,
                payload_redacted=redact_robokassa_params(flat),
                payload_hash=hashlib.sha256(repr(sorted(flat.items())).encode()).hexdigest(),
                state="received",
                verified_at=db_now(),
                created_at=db_now(),
            )
            db.add(prior_event)
            db.flush()
        if invoice.state != "paid":
            if not invoice.test:
                payment = Payment(
                    id=uid(),
                    order_id=invoice.order_id,
                    provider="robokassa",
                    external_id=number,
                    amount_minor=amount,
                    evidence="verified ResultURL",
                )
                db.add(payment)
                db.flush()
                order_row = db.get(Order, invoice.order_id)
                if order_row:
                    ledger.allocate_payment(db, payment, order_row)
                # Live money stays even if entitlement/outbox later fails.
                queue_for_payment(db, payment)
            invoice.state = "paid"

            order_row = db.get(Order, invoice.order_id)
            staff_alerts.fire_payment_alerts(
                db,
                kind="paid",
                project_id=order_row.project_id if order_row else None,
                order_id=invoice.order_id,
                amount_minor=amount,
                paid=True,
                provider="robokassa",
            )
            staff_alerts.fire_payment_alerts(
                db,
                kind="amount_threshold",
                project_id=order_row.project_id if order_row else None,
                order_id=invoice.order_id,
                amount_minor=amount,
                paid=True,
                provider="robokassa",
            )
        prior_event.state = "processed"
        prior_event.processed_at = db_now()
    return Response("OK" + number, media_type="text/plain")


@router.api_route("/robokassa/fail", methods=["GET", "POST"])
async def robokassa_fail(request: Request):
    """FailURL landing — CRM-R9 not_paid staff alert (no money movement; SuccessURL still not SoR).

    Browser redirect is unsigned — never trust OutSum; use stored invoice.amount_minor.
    """
    from app import payment_vault
    from app import staff_alerts

    payment_vault.ensure_runtime(force=True)
    params = request.query_params if request.method == "GET" else await request.form()
    number = str(params.get("InvId") or params.get("inv_id") or "").strip()
    if not number:
        raise HTTPException(400, "InvId обязателен")
    with Session.begin() as db:
        invoice = db.scalar(select(Invoice).where(Invoice.number == number).with_for_update())
        if not invoice:
            raise HTTPException(404, "Счёт не найден")
        if invoice.state == "paid":
            return {"ok": True, "state": "paid", "ignored": True}
        if invoice.state != "failed":
            invoice.state = "failed"
        amount = int(invoice.amount_minor or 0)
        order_row = db.get(Order, invoice.order_id)
        event_key = f"robokassa-fail:{number}"
        prior = db.scalar(
            select(ProviderEvent).where(ProviderEvent.provider == "robokassa", ProviderEvent.event_key == event_key)
        )
        if not prior:
            prior = ProviderEvent(
                id=uid(),
                provider="robokassa",
                event_key=event_key,
                order_id=invoice.order_id,
                invoice_id=invoice.id,
                payload_redacted={"InvId": number, "amount_minor": amount, "kind": "fail"},
                payload_hash=hashlib.sha256(event_key.encode()).hexdigest(),
                state="processed",
                verified_at=db_now(),
                processed_at=db_now(),
                created_at=db_now(),
            )
            db.add(prior)
        staff_alerts.fire_payment_alerts(
            db,
            kind="not_paid",
            project_id=order_row.project_id if order_row else None,
            order_id=invoice.order_id,
            amount_minor=amount,
            paid=False,
            provider="robokassa",
        )
    return {"ok": True, "state": "failed", "invoice": number}


@router.get("/orders/{oid}/entitlement-jobs")
def entitlement_jobs(oid: str, admin=Depends(crm_actor)):
    with Session() as db:
        order = must(db.get(Order, oid))
        project_access(db, admin, order.project_id)
        get_profile(db, admin, order.profile_id)
        return [encode(j) for j in db.scalars(select(EntitlementJob).where(EntitlementJob.order_id == oid))]


@router.get("/orders/{oid}/provider-events")
def provider_events(oid: str, admin=Depends(crm_actor)):
    with Session() as db:
        order = must(db.get(Order, oid))
        project_access(db, admin, order.project_id)
        get_profile(db, admin, order.profile_id)
        return [encode(e) for e in db.scalars(select(ProviderEvent).where(ProviderEvent.order_id == oid))]
