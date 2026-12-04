import hashlib
import hmac
import json
import secrets
import time
import uuid

import pytest
from app.crm_models import (
    Consent,
    ContactPoint,
    IntegrationInbox,
    Interaction,
    Person,
    Profile,
)
from app.db import Project
from sqlalchemy import select
from test_crm import crm  # noqa: F401
from test_operational import system  # noqa: F401

PROJECT = "11111111-1111-1111-1111-111111111111"
PATH = "/api/crm/integrations/solo_pr/surveys"


@pytest.fixture
def survey(crm, monkeypatch):  # noqa: F811 - imported pytest fixture
    from app.crm_routers import surveys
    monkeypatch.setattr(surveys, "Session", crm.db)
    monkeypatch.setenv("PRISMA_CRM_SECRET", "test-survey-secret")
    monkeypatch.setenv("PRISMA_PROJECT_IDS", PROJECT)
    monkeypatch.delenv("SURVEY_PROJECT_IDS", raising=False)
    with crm.db.begin() as db:
        db.add(Project(id=PROJECT, name="Курс", goal="Test"))
    return crm


def body(contact=False):
    identity = str(uuid.uuid4())
    return {"event_id": "survey:" + identity, "kind": "survey.completed", "response_id": identity, "survey_id": str(uuid.uuid4()), "survey_code": "a" * 32, "revision": str(uuid.uuid4()), "project_id": PROJECT, "completed_at": "2026-12-04T12:00:00Z", "survey": {"title": "Удовлетворённость", "description": "Опрос", "thankYou": "Спасибо", "contactMode": "optional", "questions": [{"id": "score", "title": "Ваша оценка", "description": "", "kind": "scale", "required": True, "options": [], "min": 0, "max": 10}]}, "answers": {"score": 0}, "contact": {"name": "Участник" if contact else "", "email": "person@example.invalid" if contact else ""}, "source": "telegram", "consents": {"processing": True, "marketing": bool(contact), "version": "survey-1", "processing_text": "Согласие на обработку", "marketing_text": "Согласие на рассылку", "received_at": "2026-12-04T12:00:00Z"}, "identity_status": "self_report"}


def wire(value):
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    timestamp, nonce = str(int(time.time())), secrets.token_hex(24)
    signature = hmac.new(b"test-survey-secret", "\n".join(["v1", timestamp, nonce, "POST", PATH, hashlib.sha256(raw).hexdigest()]).encode(), hashlib.sha256).hexdigest()
    return raw, {"content-type": "application/json", "x-prisma-timestamp": timestamp, "x-prisma-nonce": nonce, "x-prisma-signature": signature}


def send(survey, value):
    raw, headers = wire(value)
    return survey.client.post(PATH, content=raw, headers=headers)


def test_anonymous_responses_durable_and_idempotent(survey):
    payload = body()
    result = send(survey, payload)
    assert result.status_code == 200, result.text
    assert result.json()["person_id"] is None
    assert send(survey, payload).json()["duplicate"] is True
    with survey.db() as db:
        rows = list(db.scalars(select(IntegrationInbox).where(IntegrationInbox.source == "solo_pr_survey")))
        assert len(rows) == 1 and rows[0].payload["answers"]["score"] == 0
        assert rows[0].payload["survey"]["title"] == "Удовлетворённость"
        assert len(list(db.scalars(select(Person)))) == 0
    assert send(survey, {**payload, "source": "changed"}).status_code == 409


def test_contact_claim_and_receipt_do_not_invent_permission(survey):
    result = send(survey, body(True))
    assert result.status_code == 200, result.text
    person = result.json()["person_id"]
    with survey.db() as db:
        assert db.get(Person, person).lifecycle_stage == "provisional"
        profile = db.scalar(select(Profile).where(Profile.person_id == person))
        assert profile.source == "survey" and profile.stopped is False
        assert profile.extra["marketing_consent_claimed"] is True
        assert db.scalar(select(ContactPoint).where(ContactPoint.person_id == person)).verified is False
        assert len(list(db.scalars(select(Consent)))) == 0
        assert db.scalar(select(Interaction).where(Interaction.kind == "survey.completed")).payload["answers"]["score"] == 0


def test_signature_scope_replay_and_answer_validation(survey):
    payload = body()
    raw, headers = wire(payload)
    assert survey.client.post(PATH, content=raw, headers=headers).status_code == 200
    assert survey.client.post(PATH, content=raw, headers=headers).status_code == 401
    assert survey.client.post(PATH, content=raw+b" ", headers=headers).status_code == 401
    assert send(survey, {**body(), "project_id": "22222222-2222-2222-2222-222222222222"}).status_code == 403
    for answer in [True, -1, 11, "wrong"]:
        assert send(survey, {**body(), "answers": {"score": answer}}).status_code == 422
