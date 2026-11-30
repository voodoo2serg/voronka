"""Server-only hosted checkout. Browser redirects never confirm money."""
from datetime import timedelta, timezone
import os
import secrets
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from sqlalchemy import select

from app import payment_vault, person_graph, ledger
from app.crm_models import Invoice, Order, PaymentCheckout, Profile
from app.crm_service import balance, uid
from app.db import now
from app.yookassa_verification import amount_minor as verified_amount_minor

API = "https://api.yookassa.ru/v3"


def credentials():
    payment_vault.ensure_runtime(force=True)
    shop = os.getenv("YOOKASSA_SHOP_ID", "").strip()
    key = os.getenv("YOOKASSA_SECRET_KEY", "").strip()
    if not shop or not key:
        raise HTTPException(503, "Введите Shop ID и секретный ключ ЮKassa в разделе «Платежи»")
    return shop, key


async def provider_request(method, path, *, auth, payload=None, request_key=None):
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
            response = await client.request(method, API + path, auth=auth, json=payload,
                                            headers={"Idempotence-Key": request_key} if request_key else {})
        if response.status_code in (401, 403):
            raise HTTPException(503, "ЮKassa не приняла Shop ID или секретный ключ")
        response.raise_for_status()
        result = response.json()
        if not isinstance(result, dict):
            raise ValueError("Invalid provider response")
        return result
    except (httpx.HTTPError, ValueError) as exc:
        # Provider errors may include customer/credential data: never forward raw bodies.
        raise HTTPException(503, "ЮKassa недоступна или отклонила запрос; повторите проверку") from exc


async def shop_settings(auth=None):
    auth = auth or credentials()
    data = await provider_request("GET", "/me", auth=auth)
    if str(data.get("account_id", "")) != auth[0] or not isinstance(data.get("test"), bool):
        raise HTTPException(502, "ЮKassa вернула неожиданные настройки магазина")
    return {"account_id": auth[0], "test": data["test"], "payments_enabled": data.get("status") == "enabled"}


async def payment_acceptance_probe():
    """A gateway /me response alone does not prove access to payment acceptance."""
    data=await provider_request('GET','/payments?limit=1',auth=credentials())
    if not isinstance(data.get('items'),list):
        raise HTTPException(502,'ЮKassa не подтвердила доступ к API приёма платежей')
    return True


def fiscal_settings():
    mode = os.getenv("YOOKASSA_RECEIPT_MODE", "").strip()
    vat = os.getenv("YOOKASSA_VAT_CODE", "").strip()
    if mode not in {"provider", "external", "not_required"}:
        raise HTTPException(503, "Выберите способ формирования чеков в настройках ЮKassa")
    if mode == "provider" and vat not in {str(i) for i in range(1, 13)}:
        raise HTTPException(503, "Выберите ставку НДС для чеков ЮKassa")
    return mode, vat


def return_url():
    value = os.getenv("YOOKASSA_RETURN_URL", "https://solo-pr.ru/account").strip()
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise HTTPException(503, "Нужен HTTPS-адрес возврата после оплаты")
    return value


def confirmed_url(value):
    if not isinstance(value, str):
        raise HTTPException(502, "ЮKassa не вернула ссылку для оплаты")
    parsed = urlsplit(value)
    host = parsed.hostname or ""
    if (parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in (None, 443)
            or not any(host == domain or host.endswith("." + domain) for domain in ("yoomoney.ru", "yookassa.ru"))):
        raise HTTPException(502, "ЮKassa вернула неожиданный адрес оплаты")
    return value


async def checkout(Session, order_id, request_key, *, amount_minor=None, part_index=None):
    auth = credentials()
    if os.getenv("YOOKASSA_ENABLED", "0") != "1":
        raise HTTPException(503, "Создание платежей ЮKassa выключено в разделе «Платежи»")
    # This read-only request validates both credentials and actual provider mode before any POST.
    shop = await shop_settings(auth)
    if not shop["payments_enabled"]:
        raise HTTPException(503, "Магазин ЮKassa ещё не разрешает принимать платежи")
    fiscal, vat = fiscal_settings()
    with Session.begin() as db:
        order = db.scalar(select(Order).where(Order.id == order_id).with_for_update())
        if not order or order.state != "open":
            raise HTTPException(409, "Заказ закрыт или не найден")
        outstanding = balance(db, order)["balance_minor"]
        if outstanding <= 0:
            raise HTTPException(409, "Заказ уже оплачен")
        amount = outstanding if amount_minor is None else amount_minor
        if isinstance(amount,bool) or not isinstance(amount,int) or amount<=0 or amount>outstanding:
            raise HTTPException(422,'Неверная сумма платежа')
        contract=(order.snapshot or {}).get('catalog')
        if contract:
            from app.catalog import next_part
            index,due=next_part(db,order)
            if amount_minor is None:
                amount=due;part_index=index
            if amount!=due or part_index!=index:raise HTTPException(409,'Платёж не совпадает с текущей частью графика')
            fiscal=contract['service']['receipt_mode'];vat=str(contract['service']['vat_code'])
        profile = db.get(Profile, order.profile_id)
        if not order.person_id:
            order.person_id = person_graph.ensure_person_for_profile(db, profile).id
        ledger.ensure_order_ledger(db, order)
        attempt = db.scalar(select(PaymentCheckout).where(
            PaymentCheckout.order_id == order_id, PaymentCheckout.request_key == request_key))
        if not attempt:
            attempt = db.scalar(select(PaymentCheckout).where(
                PaymentCheckout.order_id == order_id,
                PaymentCheckout.state.in_(["creating", "pending", "waiting_for_capture"])
            ).order_by(PaymentCheckout.created_at.desc()))
        if attempt:
            invoice = db.get(Invoice, attempt.invoice_id)
            if attempt.shop_id != auth[0] or invoice.test is not shop["test"] or invoice.amount_minor != amount:
                raise HTTPException(409, "У заказа уже есть платёж с другими параметрами; проверьте его перед повтором")
            if attempt.state not in {"creating", "pending", "waiting_for_capture"}:
                raise HTTPException(409, "Попытка оплаты завершена; создайте новую ссылку")
            if attempt.confirmation_url:
                return {"url": confirmed_url(attempt.confirmation_url), "invoice_id": invoice.id, "test": invoice.test}
            if attempt.created_at.replace(tzinfo=timezone.utc) < now() - timedelta(hours=23):
                raise HTTPException(409, "Неизвестен результат старого запроса; сначала сверьте платёж с ЮKassa")
        else:
            if (order.snapshot or {}).get("currency", "RUB") != "RUB":
                raise HTTPException(422, "ЮKassa подключена только для оплаты в рублях")
            invoice = Invoice(id=uid(), order_id=order_id, number="yk" + secrets.token_hex(7),
                              amount_minor=amount, test=shop["test"])
            db.add(invoice)
            db.flush()
            value = f"{amount // 100}.{amount % 100:02d}"
            description = str((order.snapshot or {}).get("name") or "Оплата заказа")[:128]
            payload = {"amount": {"value": value, "currency": "RUB"}, "capture": True,
                       "confirmation": {"type": "redirect", "return_url": return_url()},
                       "description": description, "metadata": {"invoice_id": invoice.id, "order_id": order_id}}
            if fiscal == "provider":
                if not profile.email:
                    raise HTTPException(422, "Для чека укажите email покупателя в карточке клиента")
                payload["receipt"] = {"customer": {"email": profile.email}, "items": [{
                    "description": description, "quantity": "1.000", "amount": payload["amount"],
                    "vat_code": int(vat), "payment_mode": "full_prepayment" if amount==order.total_minor else "partial_prepayment", "payment_subject": "service"}]}
            from app.yookassa_connections import capture_current
            saved_connection = capture_current(db, order.project_id)
            attempt = PaymentCheckout(connection_id=saved_connection.id if saved_connection else None, id=uid(), order_id=order_id, invoice_id=invoice.id,
                                      request_key=request_key, shop_id=auth[0], request_payload=payload)
            db.add(attempt)
            db.flush()
        attempt_id, invoice_id, test = attempt.id, invoice.id, invoice.test
        payload = attempt.request_payload
    # The immutable payload and idempotence key survive timeouts, retries and restarts.
    payment = await provider_request("POST", "/payments", auth=auth, payload=payload, request_key=attempt_id)
    if (payment.get("recipient", {}).get("account_id") != auth[0] or payment.get("test") is not test
            or verified_amount_minor(payment) != amount or payment.get("metadata", {}).get("invoice_id") != invoice_id
            or not isinstance(payment.get("id"), str) or not payment["id"]):
        raise HTTPException(502, "Параметры платежа ЮKassa не совпадают с заказом")
    url = confirmed_url((payment.get("confirmation") or {}).get("confirmation_url"))
    with Session.begin() as db:
        attempt = db.scalar(select(PaymentCheckout).where(PaymentCheckout.id == attempt_id).with_for_update())
        if attempt.external_id and attempt.external_id != payment["id"]:
            raise HTTPException(409, "Идентификатор платежа изменился")
        attempt.external_id = payment["id"]
        attempt.confirmation_url = url
        if attempt.state == "creating":
            attempt.state = payment.get("status", "pending")
    return {"url": url, "invoice_id": invoice_id, "test": test}
