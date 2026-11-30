"""Resolve historic merchant credentials without changing global runtime configuration."""
from contextlib import contextmanager
from contextvars import ContextVar
from fastapi import HTTPException
from sqlalchemy import select
from app.crm_models import ConnectionVault, PaymentCheckout
from app.yookassa_connections import pair, runtime_pair

verification_auth = ContextVar("yookassa_verification_auth", default=None)

@contextmanager
def using_merchant(auth):
    token = verification_auth.set(auth)
    try:
        yield
    finally:
        verification_auth.reset(token)

def checkout_auth(db, attempt):
    if attempt.connection_id:
        row = db.get(ConnectionVault, attempt.connection_id)
        auth = pair(row) if row else ("", "")
        if auth[0] != attempt.shop_id or not auth[1]:
            raise HTTPException(409, "Восстановите подключение магазина исходной оплаты")
        return auth
    current = runtime_pair()
    if current[0] == attempt.shop_id and current[1]:
        return current
    choices = {pair(row) for row in db.scalars(select(ConnectionVault).where(
        ConnectionVault.type == "yookassa")) if (row.meta or {}).get("shop_id") == attempt.shop_id
        and (row.meta or {}).get("purpose", "acceptance") == "acceptance"}
    choices = {value for value in choices if value[1]}
    if len(choices) != 1:
        raise HTTPException(409, "Нужно однозначно восстановить магазин исходной оплаты")
    return choices.pop()

def payment_auth(db, external_id, fallback):
    attempt = db.scalar(select(PaymentCheckout).where(PaymentCheckout.provider == "yookassa",
        PaymentCheckout.external_id == external_id))
    return checkout_auth(db, attempt) if attempt else fallback()

def notification_auth(db, external_id, invoice_id=""):
    attempt = db.scalar(select(PaymentCheckout).where(PaymentCheckout.provider == "yookassa",
        PaymentCheckout.external_id == external_id))
    if not attempt and invoice_id:
        attempt = db.scalar(select(PaymentCheckout).where(PaymentCheckout.invoice_id == invoice_id))
    return checkout_auth(db, attempt) if attempt else runtime_pair()
