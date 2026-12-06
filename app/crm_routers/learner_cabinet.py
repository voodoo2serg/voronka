"""Narrow site-only cabinet BFF; no staff or public email lookup."""
import json
import os

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy.exc import IntegrityError

from app import learner_cabinet as service
from app.crm_deps import Session
from app.integrations import verify_signed_request

router = APIRouter()


@router.post("/integrations/solo_pr/cabinet")
async def cabinet(request: Request):
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > 16384:
            raise HTTPException(413, "Запрос слишком большой")
    secret = os.getenv("SOLO_PR_WEBHOOK_SECRET", "")
    if len(secret) < 32 or not verify_signed_request(secret, bytes(raw), request.headers.get("x-solo-timestamp", ""), request.headers.get("x-solo-signature", ""), max_skew_seconds=60):
        raise HTTPException(401, "Неверная подпись сайта")
    try:
        body = json.loads(raw)
        if not isinstance(body, dict) or set(body) - {"identity", "operation", "text", "request_id", "order_id", "kind", "cursor", "message_id"}:
            raise ValueError()
    except (ValueError, TypeError):
        raise HTTPException(422, "Неверный запрос") from None
    value = service.identity(body)
    try:
        with Session.begin() as db:
            operation = body.get("operation")
            if operation == "snapshot":
                return service.snapshot(db, value)
            if operation == "claim_orders":
                return service.claim_orders(db, value)
            if operation == "message":
                return service.message(db, value, body)
            if operation == 'history':
                return service.history(db,value,body)
            if operation == 'read':
                return service.mark_read(db,value,body.get('message_id'))
            if operation != "pay":
                raise HTTPException(422, "Неизвестное действие")
            person = service.person_for(db, value)
            owned = service.owned_orders(db, value, person, order_id=body.get('order_id'))
            if not any(o.id == body.get("order_id") for o in owned):
                raise HTTPException(404, "Заказ не найден")
            request_id = str(body.get("request_id") or "")
            if not 8 <= len(request_id) <= 80:
                raise HTTPException(422, "Неверный номер запроса")
        from app.yookassa import checkout
        return await checkout(Session, body["order_id"], "cabinet:" + request_id)
    except IntegrityError:
        raise HTTPException(409, "Повторите тот же запрос: запись уже обрабатывается") from None
