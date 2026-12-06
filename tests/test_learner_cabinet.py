import json
import os
from uuid import uuid4
from unittest.mock import AsyncMock, patch

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

import pytest
from sqlalchemy import select
from test_crm import crm, contact, order, product
from test_operational import system

from app.crm_models import OidcLink, Person, Profile, Payment, AccessGrant
from app.inbox_models import TicketMessage, WorkTicket
from app.integrations import sign_payload
from app.db import now

ISSUER = "https://auth.example.invalid/realms/solo-pr"
SUBJECT = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
SECRET = "synthetic-site-cabinet-key-" + "x" * 40
PATH = "/api/crm/integrations/solo_pr/cabinet"


@pytest.fixture
def cabinet(crm, monkeypatch):
    from app.crm_routers import learner_cabinet
    monkeypatch.setattr(learner_cabinet, "Session", crm.db)
    monkeypatch.setenv("SOLO_PR_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("ACCESS_ADMIN_ISSUER", ISSUER)
    monkeypatch.setenv("INBOX_BOARD_ENABLED", "1")
    return crm


def send(cabinet, operation="snapshot", *, subject=SUBJECT, email="learner@example.test", key=SECRET, verified=True, **fields):
    body = {"operation": operation, "identity": {"issuer": ISSUER, "subject": subject, "email": email, "email_verified": verified, "name": "Тестовый слушатель"}, **fields}
    raw = json.dumps(body, separators=(",", ":")).encode()
    stamp = str(int(now().timestamp()))
    return cabinet.client.post(PATH, content=raw, headers={"content-type": "application/json", "x-solo-timestamp": stamp, "x-solo-signature": "sha256=" + sign_payload(key, raw, stamp)})


def test_snapshot_does_not_find_orders_by_email_without_explicit_claim(cabinet):
    own = order(cabinet, contact(cabinet, email="learner@example.test"), product(cabinet))
    foreign = order(cabinet, contact(cabinet, email="other@example.test"), product(cabinet), request_key="other-order-request")
    assert send(cabinet).json()["orders"] == []
    assert send(cabinet, "claim_orders").json()["claimed"] == 1
    assert send(cabinet, "claim_orders").json()["claimed"] == 0
    values = send(cabinet).json()["orders"]
    assert [r["id"] for r in values] == [own["id"]]
    assert values[0]["balance_minor"] == own["total_minor"]
    assert foreign["id"] not in str(values)
    assert send(cabinet, subject=OTHER).json()["orders"] == []
    assert send(cabinet, "claim_orders", subject=OTHER).status_code == 409


def test_site_signature_and_verified_session_are_required(cabinet):
    assert send(cabinet, key="wrong-key").status_code == 401
    assert send(cabinet, verified=False).status_code == 403
    assert cabinet.client.post(PATH, json={"email": "learner@example.test"}).status_code == 401
    assert cabinet.client.post(PATH, content=b"x" * 16385).status_code == 413
    assert send(cabinet, person_id="arbitrary-person").status_code == 422


def test_message_roundtrip_operator_reply_and_private_notes(cabinet):
    key = str(uuid4())
    r = send(cabinet, "message", request_id=key, text="Вопрос о курсе")
    assert r.status_code == 200, r.text
    tid = r.json()["ticket_id"]
    assert send(cabinet, "message", request_id=key, text="Вопрос о курсе").json()["duplicate"]
    assert send(cabinet, "message", request_id=key, text="Другой текст").status_code == 409
    board = cabinet.client.post("/api/crm/inbox-board/query", json={"period": "all"}).json()
    tickets = [t for column in board["columns"] for t in column["items"]]
    assert len(tickets) == 1 and tickets[0]["state"] == "reply"
    base = "/api/crm/inbox-board/tickets/" + tid + "/commands"
    reply = {"kind": "reply", "text": "Ответ преподавателя", "request_key": "cabinet-reply-001"}
    r = cabinet.client.post(base, json=reply)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "available"
    assert cabinet.client.post(base, json=reply).status_code == 200
    assert cabinet.client.post(base, json={"kind": "note", "text": "Внутренняя заметка", "request_key": "private-note-001"}).status_code == 200
    messages = send(cabinet).json()["messages"]
    assert [m["text"] for m in messages] == ["Вопрос о курсе", "Ответ преподавателя"]
    assert [m["direction"] for m in messages] == ["inbound", "outbound"]
    assert send(cabinet, subject=OTHER).json()["messages"] == []


@pytest.mark.parametrize("state", ["revoked", "conflict", "pending"])
def test_revoked_binding_cannot_be_reactivated_by_message_or_claim(cabinet, state):
    with cabinet.db.begin() as db:
        db.add(OidcLink(id=str(uuid4()), issuer=ISSUER, subject=SUBJECT, provisioning_status=state))
    assert send(cabinet, "message", request_id=str(uuid4()), text="Повторный вопрос").status_code == 403
    assert send(cabinet, "claim_orders").status_code == 403
    with cabinet.db() as db:
        assert db.scalar(select(OidcLink)).provisioning_status == state
        assert not list(db.scalars(select(TicketMessage)))


def test_foreign_payment_never_reaches_provider(cabinet):
    own = order(cabinet, contact(cabinet, email="learner@example.test"), product(cabinet))
    assert send(cabinet, "claim_orders").status_code == 200
    checkout = AsyncMock(return_value={"url": "https://yookassa.ru/fixture-payment"})
    with patch("app.yookassa.checkout", checkout):
        assert send(cabinet, "pay", subject=OTHER, order_id=own["id"], request_id=str(uuid4())).status_code == 404
        checkout.assert_not_called()
        assert send(cabinet, "pay", order_id=own["id"], request_id=str(uuid4())).status_code == 200
        assert checkout.call_args.args[1] == own["id"]


def test_payment_and_grant_states_are_real(cabinet):
    o = order(cabinet, contact(cabinet, email="learner@example.test"), product(cabinet))
    assert send(cabinet, "claim_orders").status_code == 200
    with cabinet.db.begin() as db:
        db.add(Payment(id=str(uuid4()), order_id=o["id"], provider="fixture", external_id="fixture-payment", amount_minor=40000, kind="payment"))
        db.add(AccessGrant(id=str(uuid4()), order_id=o["id"], resource="course", capability="course.view", min_paid_percent=100))
    value = send(cabinet).json()["orders"][0]
    assert value["paid_minor"] == 40000 and value["balance_minor"] == o["total_minor"] - 40000
    assert not value["fully_paid"] and not value["access_granted"]
