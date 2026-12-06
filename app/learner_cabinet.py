"""Site BFF access to the signed-in learner's orders and web correspondence.

No email search on ordinary reads. Guest orders are attached only by a separate
explicit claim using the site's verified session email; Persons are never merged.
"""
import hashlib
import os
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import or_, select

from app import inbox_service, person_graph
from app.crm_models import AccessGrant, IntegrationInbox, OidcLink, Order, Person, Profile
from app.crm_service import balance, normalize_email, uid
from app.db import now
from app.inbox_models import TicketMessage, WorkTicket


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


def owned_orders(db, value, person):
    claimed = []
    for row in db.scalars(select(IntegrationInbox).where(IntegrationInbox.source == "solo_pr_cabinet", IntegrationInbox.kind == "cabinet.order_claim")):
        data = row.payload or {}
        if data.get("issuer") == value["issuer"] and data.get("subject") == value["subject"]:
            claimed.append(data.get("order_id"))
    condition = Order.id.in_(claimed)
    if person:
        profiles = select(Profile.id).where(Profile.person_id == person.id)
        condition = or_(condition, Order.person_id == person.id, Order.profile_id.in_(profiles))
    return list(db.scalars(select(Order).where(condition).order_by(Order.created_at.desc()).limit(200)))


def snapshot(db, value):
    person = person_for(db, value)
    orders = owned_orders(db, value, person)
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
    messages = []
    if person:
        rows = db.execute(select(TicketMessage, WorkTicket).join(WorkTicket, WorkTicket.id == TicketMessage.ticket_id).where(WorkTicket.person_id == person.id, WorkTicket.topic == "cabinet:" + value["subject"], TicketMessage.channel == "web", TicketMessage.direction.in_(["inbound", "outbound"])).order_by(TicketMessage.occurred_at.desc()).limit(100)).all()
        messages = [{"id": message.id, "text": message.body, "direction": message.direction, "created_at": message.occurred_at.isoformat(), "ticket_id": ticket.id} for message, ticket in reversed(rows)]
    return {"orders": result, "messages": messages, "can_claim_orders": True}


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
