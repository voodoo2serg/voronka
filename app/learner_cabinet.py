"""Site BFF access to the signed-in learner's orders and web correspondence.

No email search on ordinary reads. Guest orders are attached only by a separate
explicit claim using the site's verified session email; Persons are never merged.
"""
import hashlib
import hmac
import json
import base64
import os
from datetime import datetime
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import or_, select, and_, func

from app import inbox_service, person_graph
from app.crm_models import AccessGrant, IntegrationInbox, OidcLink, Order, Person, Profile
from app.crm_service import balance, normalize_email, uid
from app.db import now
from app.inbox_models import TicketMessage, WorkTicket
from app.workspace_models import LearnerRead


def identity(body):
    value = body.get("identity")
    issuer = (os.getenv("ACCESS_ADMIN_ISSUER") or os.getenv("OIDC_ISSUER") or "").rstrip("/")
    if not isinstance(value, dict) or set(value) != {"issuer", "subject", "email", "email_verified", "name"}:
        raise HTTPException(422, "Неверная личность пользователя")
    if not issuer or value["issuer"] != issuer or value["email_verified"] is not True:
        raise HTTPException(403, "Подтвердите email в своём аккаунте")
    try:
        UUID(value["subject"])
        value = {**value, "email": normalize_email(value["email"])}
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(422, "Неверная личность пользователя") from None
    if not isinstance(value["name"], str) or len(value["name"]) > 200:
        raise HTTPException(422, "Неверное имя")
    return value


def person_for(db, value, *, create=False):
    from app.privacy_guard import assert_allowed
    assert_allowed(db, email=value["email"], subject=value["subject"])
    link = db.scalar(select(OidcLink).where(OidcLink.issuer == value["issuer"], OidcLink.subject == value["subject"]))
    if link and link.provisioning_status != "linked":
        raise HTTPException(403, "Связь аккаунта приостановлена")
    person = person_graph.resolve_merged_person(db, db.get(Person, link.person_id)) if link and link.person_id else None
    if create and person is None:
        _, person, _ = person_graph.ensure_oidc_person(db, issuer=value["issuer"], subject=value["subject"], display_name=value["name"], email_hint=value["email"])
    return person


def owned_order_query(value, person):
    claimed=select(IntegrationInbox.payload['order_id'].as_string()).where(IntegrationInbox.source=='solo_pr_cabinet',IntegrationInbox.kind=='cabinet.order_claim',IntegrationInbox.payload['issuer'].as_string()==value['issuer'],IntegrationInbox.payload['subject'].as_string()==value['subject'])
    condition = Order.id.in_(claimed)
    if person:
        profiles = select(Profile.id).where(Profile.person_id == person.id)
        condition = or_(condition, Order.person_id == person.id, Order.profile_id.in_(profiles))
    return select(Order).where(condition)


def owned_orders(db, value, person, *, limit=200, before=None, order_id=None):
    query=owned_order_query(value,person)
    if order_id:query=query.where(Order.id==order_id)
    if before:query=query.where(or_(Order.created_at<before[0],and_(Order.created_at==before[0],Order.id<before[1])))
    return list(db.scalars(query.order_by(Order.created_at.desc(),Order.id.desc()).limit(limit)))


def order_payloads(db, orders):
    result = []
    for order in orders:
        money = balance(db, order)
        config = (order.snapshot or {}).get("config") or {}
        catalog = (order.snapshot or {}).get("catalog") or {}
        service = catalog.get("service") or {}
        course = service.get("site_course_id") or config.get("site_course_id") or config.get("course_id") or ""
        grants = list(db.scalars(select(AccessGrant).where(AccessGrant.order_id == order.id)))
        granted = order.state != "cancelled" and any(g.capability in {"course.view", "course.enter", "video.play"} and (not g.expires_at or inbox_service.aware(g.expires_at) > now()) and money["paid_minor"] * 100 >= order.total_minor * g.min_paid_percent for g in grants)
        result.append({"id": order.id, "title": str((order.snapshot or {}).get("name") or "Заказ"), "created_at": order.created_at.isoformat(), "state": order.state, "currency": str((order.snapshot or {}).get("currency") or "RUB"), "total_minor": order.total_minor, **money, "course_id": course, "access_granted": granted, "can_pay": order.state == "open" and money["balance_minor"] > 0})
    return result


def cursor(value,kind,at,record_id):
    body=base64.urlsafe_b64encode(json.dumps([at.isoformat(),record_id],separators=(',',':')).encode()).decode().rstrip('=')
    signature=hmac.new(os.environ['SOLO_PR_WEBHOOK_SECRET'].encode(),('\0'.join([value['issuer'],value['subject'],kind,body])).encode(),hashlib.sha256).hexdigest()
    return body+'.'+signature


def read_cursor(value,kind,token):
    try:
        if not isinstance(token,str) or len(token)>1000:raise ValueError()
        body,signature=token.split('.')
        at,record_id=json.loads(base64.urlsafe_b64decode(body+'='*((-len(body))%4)))
        stamp=datetime.fromisoformat(at)
        if stamp.tzinfo is None:raise ValueError()
        UUID(record_id)
        expected=cursor(value,kind,stamp,record_id).split('.')[1]
        if not hmac.compare_digest(signature,expected):raise ValueError()
        return stamp,record_id
    except (ValueError,TypeError,KeyError,AttributeError):
        raise HTTPException(422,'Обновите историю: ссылка страницы устарела') from None


def message_query(value,person):
    return select(TicketMessage).join(WorkTicket,WorkTicket.id==TicketMessage.ticket_id).where(WorkTicket.person_id==person.id,WorkTicket.topic=='cabinet:'+value['subject'],TicketMessage.channel=='web',TicketMessage.direction.in_(['inbound','outbound']))


def message_payloads(rows):
    return [{'id':m.id,'text':m.body,'direction':m.direction,'created_at':inbox_service.aware(m.occurred_at).isoformat(),'ticket_id':m.ticket_id} for m in reversed(rows)]


def unread_count(db,value,person):
    if not person:return 0
    query=message_query(value,person).where(TicketMessage.direction=='outbound')
    seen=db.get(LearnerRead,(value['issuer'],value['subject']))
    if seen:query=query.where(or_(TicketMessage.occurred_at>seen.occurred_at,and_(TicketMessage.occurred_at==seen.occurred_at,TicketMessage.id>seen.message_id)))
    return db.scalar(select(func.count()).select_from(query.subquery())) or 0


def snapshot(db,value):
    person=person_for(db,value)
    orders=owned_orders(db,value,person,limit=201)
    rows=list(db.scalars(message_query(value,person).order_by(TicketMessage.occurred_at.desc(),TicketMessage.id.desc()).limit(101))) if person else []
    # Course discovery is independent of the first page of purchase history.
    course_orders=list(db.scalars(owned_order_query(value,person).where(Order.state!='cancelled',Order.id.in_(select(AccessGrant.order_id).where(AccessGrant.capability.in_(['course.view','course.enter','video.play']),or_(AccessGrant.expires_at.is_(None),AccessGrant.expires_at>now()))))))
    courses=[]
    for order,data in zip(course_orders,order_payloads(db,course_orders)):
        if not data['access_granted'] or not data['course_id']:continue
        native_ids=set(db.scalars(select(AccessGrant.resource).where(AccessGrant.order_id==order.id,AccessGrant.capability.in_(['course.view','course.enter']),or_(AccessGrant.expires_at.is_(None),AccessGrant.expires_at>now()))))
        courses.append({'id':data['course_id'],'title':data['title'],'lms_course_id':next(iter(native_ids)) if len(native_ids)==1 else None})
    return {'courses':courses,'orders':order_payloads(db,orders[:200]),'messages':message_payloads(rows[:100]),'orders_cursor':cursor(value,'orders',inbox_service.aware(orders[199].created_at),orders[199].id) if len(orders)>200 else None,'messages_cursor':cursor(value,'messages',inbox_service.aware(rows[99].occurred_at),rows[99].id) if len(rows)>100 else None,'unread_count':unread_count(db,value,person),'can_claim_orders':True}


def history(db,value,body):
    kind=body.get('kind')
    if kind not in ['orders','messages']:raise HTTPException(422,'Выберите историю')
    before=read_cursor(value,kind,body.get('cursor'))
    person=person_for(db,value)
    if kind=='orders':
        rows=owned_orders(db,value,person,limit=51,before=before)
        return {'kind':kind,'items':order_payloads(db,rows[:50]),'next_cursor':cursor(value,kind,inbox_service.aware(rows[49].created_at),rows[49].id) if len(rows)>50 else None}
    query=message_query(value,person) if person else select(TicketMessage).where(False)
    query=query.where(or_(TicketMessage.occurred_at<before[0],and_(TicketMessage.occurred_at==before[0],TicketMessage.id<before[1])))
    rows=list(db.scalars(query.order_by(TicketMessage.occurred_at.desc(),TicketMessage.id.desc()).limit(51)))
    return {'kind':kind,'items':message_payloads(rows[:50]),'next_cursor':cursor(value,kind,inbox_service.aware(rows[49].occurred_at),rows[49].id) if len(rows)>50 else None}


def mark_read(db,value,message_id):
    try:UUID(message_id)
    except (ValueError,TypeError,AttributeError):raise HTTPException(422,'Выберите сообщение') from None
    person=person_for(db,value)
    if not person:raise HTTPException(404,'Сообщение не найдено')
    db.scalar(select(Person).where(Person.id==person.id).with_for_update())
    message=db.scalar(message_query(value,person).where(TicketMessage.id==message_id,TicketMessage.direction=='outbound'))
    if not message:raise HTTPException(404,'Сообщение не найдено')
    seen=db.get(LearnerRead,(value['issuer'],value['subject']))
    stamp=inbox_service.aware(message.occurred_at)
    if not seen:db.add(LearnerRead(issuer=value['issuer'],subject=value['subject'],occurred_at=stamp,message_id=message.id))
    elif (stamp,message.id)>(inbox_service.aware(seen.occurred_at),seen.message_id):seen.occurred_at=stamp;seen.message_id=message.id
    return {'saved':True}


def claim_orders(db, value):
    person_for(db, value)  # A revoked/conflicting identity must never recover through email.
    rows = list(db.scalars(select(Order).join(Profile, Order.profile_id == Profile.id).where(Profile.email == value["email"]).limit(201)))
    if len(rows) > 200:
        raise HTTPException(409, "Обратитесь к организатору для проверки покупок")
    claimed = 0
    for order in rows:
        key = "order:" + order.id
        prior = db.scalar(select(IntegrationInbox).where(IntegrationInbox.source == "solo_pr_cabinet", IntegrationInbox.event_key == key))
        if prior:
            if (prior.payload or {}).get("issuer") != value["issuer"] or (prior.payload or {}).get("subject") != value["subject"]:
                raise HTTPException(409, "Покупка уже связана с другим аккаунтом; напишите организатору")
            continue
        if order.person_id:
            other = db.scalar(select(OidcLink.id).where(OidcLink.person_id == order.person_id, OidcLink.provisioning_status == "linked", or_(OidcLink.issuer != value["issuer"], OidcLink.subject != value["subject"])).limit(1))
            if other:
                raise HTTPException(409, "Покупка уже связана с другим аккаунтом; напишите организатору")
        db.add(IntegrationInbox(id=uid(), source="solo_pr_cabinet", event_key=key, kind="cabinet.order_claim", payload={"issuer": value["issuer"], "subject": value["subject"], "order_id": order.id, "verified_email": value["email"], "method": "explicit_verified_site_session"}, state="applied", profile_id=order.profile_id))
        claimed += 1
    db.flush()
    return {"claimed": claimed}


def message(db, value, body):
    text = body.get("text")
    try:
        event_id = str(UUID(body.get("request_id", "")))
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(422, "Неверный номер сообщения") from None
    if not isinstance(text, str) or not text.strip() or len(text) > 4000:
        raise HTTPException(422, "Введите сообщение до 4000 символов")
    text = text.strip()
    person = person_for(db, value, create=True)
    key = "cabinet:" + hashlib.sha256((value["issuer"] + "\0" + value["subject"]).encode()).hexdigest()[:32] + ":" + event_id
    old = db.scalar(select(TicketMessage).where(TicketMessage.source_key == key))
    if old:
        ticket = db.get(WorkTicket, old.ticket_id)
        if ticket.person_id != person.id or old.body != text:
            raise HTTPException(409, "Сообщение с этим номером уже сохранено")
        return {"saved": True, "id": old.id, "duplicate": True}
    owned = owned_orders(db, value, person)
    project = owned[0].project_id if owned else None
    ticket = inbox_service.append(db, person_id=person.id, project_id=project, category="communication", topic="cabinet:" + value["subject"], subject="Сообщение из кабинета · " + (value["name"] or "Слушатель"), source_key=key, source_type="learner_cabinet", source_id=event_id, direction="inbound", channel="web", body=text)
    person_graph.record_interaction(db, person_id=person.id, kind="message.received", direction="inbound", channel="web", project_id=project, source_service="solo_pr_cabinet", external_event_key=event_id, payload={"text": text, "ticket_id": ticket.id})
    return {"saved": True, "ticket_id": ticket.id}
