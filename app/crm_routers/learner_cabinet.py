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
        if not isinstance(body, dict) or set(body) - {"identity", "operation", "text", "request_id", "order_id", "kind", "cursor", "message_id","course_id","workspace_id","publication_id","lesson_id","asset_id","range","certificate_id","position","duration"}:
            raise ValueError()
    except (ValueError, TypeError):
        raise HTTPException(422, "Неверный запрос") from None
    value = service.identity(body)
    try:
        with Session.begin() as db:
            operation = body.get("operation")
            if operation=='redeem_code':
                from app.course_codes import redeem
                return redeem(db,value,body.get('text'))
            if operation=='lesson_bookmark':
                from app.lesson_bookmarks import save
                return save(db,value,body)
            if operation == "snapshot":
                return service.snapshot(db, value)
            if operation in {'certificates','certificate'}:
                from app.course_certificates import learner_certificates
                certificate_id=body.get('certificate_id') if operation=='certificate' else None
                if operation=='certificate' and (not isinstance(certificate_id,str) or len(certificate_id)!=36):raise HTTPException(422,'Выберите сертификат')
                return learner_certificates(db,value,certificate_id)
            if operation=='course_materials':
                from app.course_workspace import learner_materials
                course_id=body.get('course_id')
                if not isinstance(course_id,str) or not 1<=len(course_id)<=200:raise HTTPException(422,'Выберите курс')
                return learner_materials(db,value,course_id)
            if operation=='course_material':
                from app.course_workspace import learner_resource,fetch_original
                from app.private_material_response import private_file
                for field in ['workspace_id','publication_id','lesson_id','asset_id']:
                    if not isinstance(body.get(field),str) or not 1<=len(body[field])<=64:raise HTTPException(422,'Проверьте ссылку на материал')
                byte_range=body.get('range')
                if byte_range is not None and (not isinstance(byte_range,str) or len(byte_range)>100):raise HTTPException(422,'Неверный диапазон')
                pid,reference=learner_resource(db,value,body['workspace_id'],body['publication_id'],body['lesson_id'],body['asset_id'])
                if reference['content_type'].startswith(('video/','audio/')):
                    from app.private_material_stream import stream_original
                    from starlette.concurrency import run_in_threadpool
                    return await run_in_threadpool(stream_original,pid,reference,byte_range)
                data,mime=fetch_original(pid,reference)
                return private_file(data,mime,byte_range)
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
