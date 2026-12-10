import hashlib
import hmac
import json
import secrets
import time
import uuid

import pytest
from sqlalchemy import select
from test_crm import crm  # noqa: F401
from test_operational import system  # noqa: F401
from app.crm_models import Consent, ContactPoint, Interaction, Person, Profile
from app.db import Project

PROJECT = "11111111-1111-1111-1111-111111111111"
PATH = "/api/crm/integrations/solo_pr/prisma_ai"
SECRET = "prisma-ai-ci-fixture-secret-32-bytes"

@pytest.fixture
def diagnostic(crm, monkeypatch):
    from app.crm_routers import diagnostics
    monkeypatch.setattr(diagnostics, "Session", crm.db)
    monkeypatch.setenv("PRISMA_AI_ENABLED", "1")
    monkeypatch.setenv("PRISMA_AI_MARKETING_ENABLED", "0")
    monkeypatch.setenv("PRISMA_AI_OPTOUT_SYNC_ENABLED", "0")
    monkeypatch.setenv("PRISMA_AI_CRM_SECRET", SECRET)
    monkeypatch.setenv("PRISMA_AI_PROJECT_IDS", PROJECT)
    monkeypatch.setenv("PRISMA7_PROJECT_IDS", "")
    with crm.db.begin() as db:
        db.add(Project(id=PROJECT, name="PRISMA AI", goal="Test"))
    return crm

def completion(marketing=False):
    identity = str(uuid.uuid4())
    processing, ads = "Save and deliver report", "Optional newsletter"
    return dict(kind="prisma_ai.completed", event_id="prisma_ai.completed:"+identity,
                diagnostic_id=identity, project_id=PROJECT, methodology_version="prizma-ai/3",
                completed_at="2026-12-10T12:00:00Z",
                contact=dict(name="Guest", email="guest@example.invalid"),
                consents=dict(processing=True, marketing=marketing, version="prisma-ai-delivery-1",
                    processing_text=processing, marketing_text=ads,
                    processing_text_hash=hashlib.sha256(processing.encode()).hexdigest(),
                    marketing_text_hash=hashlib.sha256(ads.encode()).hexdigest(),
                    received_at="2026-12-10T12:00:00Z"))

def event(payload, kind, **kwargs):
    return dict(kind=kind, event_id=kind+":"+payload["diagnostic_id"],
                diagnostic_id=payload["diagnostic_id"], project_id=payload["project_id"], **kwargs)

def wire(value):
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    ts, nonce = str(int(time.time())), secrets.token_hex(24)
    message = "\n".join(["v1", ts, nonce, "POST", PATH, hashlib.sha256(raw).hexdigest()])
    return raw, {"content-type": "application/json", "x-prisma-timestamp": ts,
                 "x-prisma-nonce": nonce, "x-prisma-signature": hmac.new(SECRET.encode(), message.encode(), hashlib.sha256).hexdigest()}

def send(diagnostic, value):
    raw, headers = wire(value)
    return diagnostic.client.post(PATH, content=raw, headers=headers)

@pytest.mark.parametrize("marketing", [False, True])
def test_completion_proof_and_marketing_hold(diagnostic, marketing):
    payload = completion(marketing)
    response = send(diagnostic, payload)
    assert response.status_code == 200, response.text
    person = response.json()["person_id"]
    assert send(diagnostic, payload).json()["person_id"] == person
    with diagnostic.db() as db:
        assert db.get(Person, person).lifecycle_stage == "provisional"
        point = db.scalar(select(ContactPoint).where(ContactPoint.person_id == person))
        assert not point.verified
        assert not list(db.scalars(select(Consent).where(Consent.contact_point_id == point.id)))
        profile = db.scalar(select(Profile).where(Profile.person_id == person))
        assert profile.stopped and profile.source == "prisma_ai"
        saved = db.scalar(select(Interaction).where(Interaction.external_event_key == payload["event_id"]))
        assert saved.payload["consent_receipt"]["marketing"] is marketing
        assert "answers" not in saved.payload
    proof = event(payload, "prisma_ai.verified", verified_at="2026-12-10T12:05:00Z",
                  email_hash=hashlib.sha256(payload["contact"]["email"].encode()).hexdigest(), owner_session_matched=True)
    assert send(diagnostic, {**proof, "email_hash": "0"*64}).status_code == 422
    assert send(diagnostic, proof).status_code == 200
    assert send(diagnostic, proof).json()["duplicate"] is True
    with diagnostic.db() as db:
        point = db.scalar(select(ContactPoint).where(ContactPoint.person_id == person))
        assert point.verified
        consent = {c.purpose:c.status for c in db.scalars(select(Consent).where(Consent.contact_point_id == point.id))}
        assert consent == {"service":"granted", "marketing":"unknown" if marketing else "denied"}
    assert send(diagnostic, event(payload, "prisma_ai.deleted")).status_code == 200

def test_signature_scope_minimization_and_erasure(diagnostic, monkeypatch):
    payload = completion()
    raw, headers = wire(payload)
    assert diagnostic.client.post(PATH, content=raw+b" ", headers=headers).status_code == 401
    assert send(diagnostic, {**payload,"answers":["private"]}).status_code == 422
    assert send(diagnostic, {**payload,"project_id":str(uuid.uuid4())}).status_code == 403
    monkeypatch.setenv("PRISMA7_PROJECT_IDS", PROJECT)
    assert send(diagnostic, payload).status_code == 403
    monkeypatch.setenv("PRISMA7_PROJECT_IDS", "")
    assert diagnostic.client.post(PATH, content=raw, headers=headers).status_code == 200
    assert diagnostic.client.post(PATH, content=raw, headers=headers).status_code == 401
    assert send(diagnostic, {**payload,"contact":{"name":"Changed","email":"guest@example.invalid"}}).status_code == 409
    late = completion()
    assert send(diagnostic, event(late,"prisma_ai.deleted")).status_code == 200
    assert send(diagnostic, late).status_code == 410


def test_signal_optout_before_registration_and_after_proof(diagnostic, monkeypatch):
    from app.crm_routers import m2m_communications
    from app.person_graph import send_allowed
    from app.crm_models import IntegrationInbox
    from test_m2m_communications import _headers, SECRET as M2M_SECRET

    monkeypatch.setattr(m2m_communications, "Session", diagnostic.db)
    monkeypatch.setenv("SIGNAL_M2M_SECRET", M2M_SECRET)
    monkeypatch.setenv("SIGNAL_M2M_SERVICE_ID", "signal")
    monkeypatch.setenv("SIGNAL_M2M_PROJECT_ALLOWLIST", PROJECT)
    monkeypatch.setenv("SIGNAL_M2M_SCOPES", "consent:write,person:read")
    monkeypatch.setenv("PRISMA_AI_OPTOUT_SYNC_ENABLED", "1")
    monkeypatch.setenv("PRISMA_AI_MARKETING_ENABLED", "1")
    payload = completion(True)
    digest = hashlib.sha256(payload["contact"]["email"].encode()).hexdigest()
    raw = json.dumps({"email_hash": digest}).encode()
    url = "/api/crm/m2m/projects/" + PROJECT + "/email-optout"

    assert diagnostic.client.post(url, content=raw, headers=_headers(raw, scopes="person:read")).status_code == 403
    response = diagnostic.client.post(url, content=raw, headers=_headers(raw, scopes="consent:write"))
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "revoked"
    person = send(diagnostic, payload).json()["person_id"]
    proof = event(payload, "prisma_ai.verified", verified_at="2026-12-10T12:05:00Z",
                  email_hash=digest, owner_session_matched=True)
    assert send(diagnostic, proof).status_code == 200
    assert diagnostic.client.post(url, content=raw, headers=_headers(raw, scopes="consent:write")).status_code == 200
    with diagnostic.db() as db:
        point = db.scalar(select(ContactPoint).where(ContactPoint.person_id == person))
        consent = {c.purpose:c.status for c in db.scalars(select(Consent).where(Consent.contact_point_id == point.id))}
        assert consent == {"service":"granted", "marketing":"revoked"}
        assert send_allowed(db, person_id=person, channel="email", purpose="marketing") == (False, "email_opted_out")
        assert send_allowed(db, person_id=person, channel="email", purpose="service")[0] is True
        receipts = list(db.scalars(select(IntegrationInbox).where(IntegrationInbox.source == "signal_email_optout")))
        assert len(receipts) == 1
        assert receipts[0].event_key == digest
        assert payload["contact"]["email"] not in json.dumps(receipts[0].payload)


@pytest.mark.parametrize("requested,matched,sync,expected", [
    (True, True, True, "granted"),
    (False, True, True, "denied"),
    (True, False, True, "unknown"),
    (True, True, False, "unknown"),
])
def test_ai_marketing_activation(diagnostic, monkeypatch, requested, matched, sync, expected):
    from app.person_graph import send_allowed
    monkeypatch.setenv("PRISMA_AI_MARKETING_ENABLED", "1")
    monkeypatch.setenv("PRISMA_AI_OPTOUT_SYNC_ENABLED", "1" if sync else "0")
    payload = completion(requested)
    person = send(diagnostic, payload).json()["person_id"]
    with diagnostic.db() as db:
        assert not send_allowed(db, person_id=person, channel="email", purpose="marketing")[0]
    proof = event(payload, "prisma_ai.verified", verified_at="2026-12-10T12:05:00Z",
                  email_hash=hashlib.sha256(payload["contact"]["email"].encode()).hexdigest(),
                  owner_session_matched=matched)
    assert send(diagnostic, proof).status_code == 200
    with diagnostic.db() as db:
        point = db.scalar(select(ContactPoint).where(ContactPoint.person_id == person))
        marketing = db.scalar(select(Consent).where(Consent.contact_point_id == point.id, Consent.purpose == "marketing"))
        assert marketing.status == expected
        profile = db.scalar(select(Profile).where(Profile.person_id == person))
        assert profile.stopped == (expected != "granted")
        assert send_allowed(db, person_id=person, channel="email", purpose="marketing")[0] == (expected == "granted")
        assert send_allowed(db, person_id=person, channel="email", purpose="service")[0]
        monkeypatch.setenv("PRISMA_AI_MARKETING_ENABLED", "0")
        assert not send_allowed(db, person_id=person, channel="email", purpose="marketing")[0]
    assert send(diagnostic, event(payload, "prisma_ai.deleted")).status_code == 200


def test_active_ai_subscription_revoked_by_signal(diagnostic, monkeypatch):
    from app.crm_routers import m2m_communications
    from app.person_graph import send_allowed
    from test_m2m_communications import _headers, SECRET as M2M_SECRET

    monkeypatch.setattr(m2m_communications, "Session", diagnostic.db)
    monkeypatch.setenv("SIGNAL_M2M_SECRET", M2M_SECRET)
    monkeypatch.setenv("SIGNAL_M2M_SERVICE_ID", "signal")
    monkeypatch.setenv("SIGNAL_M2M_PROJECT_ALLOWLIST", PROJECT)
    monkeypatch.setenv("SIGNAL_M2M_SCOPES", "consent:write")
    monkeypatch.setenv("PRISMA_AI_OPTOUT_SYNC_ENABLED", "1")
    monkeypatch.setenv("PRISMA_AI_MARKETING_ENABLED", "1")
    payload = completion(True)
    person = send(diagnostic, payload).json()["person_id"]
    digest = hashlib.sha256(payload["contact"]["email"].encode()).hexdigest()
    proof = event(payload, "prisma_ai.verified", verified_at="2026-12-10T12:05:00Z",
                  email_hash=digest, owner_session_matched=True)
    assert send(diagnostic, proof).status_code == 200
    with diagnostic.db() as db:
        assert send_allowed(db, person_id=person, channel="email", purpose="marketing")[0]
    raw = json.dumps({"email_hash": digest}).encode()
    response = diagnostic.client.post("/api/crm/m2m/projects/" + PROJECT + "/email-optout",
                                     content=raw, headers=_headers(raw, scopes="consent:write"))
    assert response.status_code == 200, response.text
    assert send(diagnostic, proof).json()["duplicate"] is True
    with diagnostic.db() as db:
        assert send_allowed(db, person_id=person, channel="email", purpose="marketing") == (False, "email_opted_out")
        assert send_allowed(db, person_id=person, channel="email", purpose="service")[0]
        point = db.scalar(select(ContactPoint).where(ContactPoint.person_id == person))
        marketing = db.scalar(select(Consent).where(Consent.contact_point_id == point.id, Consent.purpose == "marketing"))
        assert marketing.status == "revoked"


@pytest.mark.parametrize("subscription", ["granted", "denied", "revoked", "unknown", None])
def test_consulting_lead_preserves_subscription_and_is_idempotent(crm, subscription):
    from app.crm_routers.integrations import _apply_inbound_lead, normalize_lead_body
    from app.crm_models import Deal, IntegrationInbox
    from app.person_graph import set_consent

    email = "consulting@example.invalid"
    initial = normalize_lead_body({"type": "lead.created", "event_id": "initial-consulting-contact",
        "data": {"source": "solo_pr", "project_id": "p", "email": email,
                 "contact_type": "email", "contact": email, "name": "Guest",
                 "service": "Initial request", "consent": True, "ads_consent": True}})
    initial_result = _apply_inbound_lead(initial)
    with crm.db.begin() as db:
        point = db.scalar(select(ContactPoint).where(ContactPoint.person_id == initial_result["person_id"],
                                                       ContactPoint.channel == "email"))
        assert point is not None
        point_id = point.id
        if subscription is None:
            current = db.scalar(select(Consent).where(Consent.contact_point_id == point_id, Consent.purpose == "marketing"))
            db.delete(current)
        else:
            set_consent(db, point_id, purpose="marketing", status=subscription, evidence="before consultation")
    title = "ПРИЗМА AI — персональный стратегический разбор"
    payload = normalize_lead_body({"type": "lead.created", "event_id": "consulting-request-unique",
        "data": {"source": "solo_pr", "project_id": "p", "email": email, "contact_type": "email",
                 "contact": email, "name": "Guest", "service": title,
                 "consent": True, "ads_consent": False}})
    first = _apply_inbound_lead(payload)
    retry = _apply_inbound_lead(payload)
    assert first["duplicate"] is False
    assert retry["duplicate"] is True
    assert first["inbox_id"] == retry["inbox_id"]
    with crm.db() as db:
        saved = db.scalar(select(Consent).where(Consent.contact_point_id == point_id, Consent.purpose == "marketing"))
        assert (saved.status if saved else None) == subscription
        if saved:
            assert saved.evidence == "before consultation"
        assert db.get(Profile, first["profile_id"]).extra["ads_consent"] is True
        assert len(list(db.scalars(select(Deal).where(Deal.title == title)))) == 1
        assert len(list(db.scalars(select(IntegrationInbox).where(
            IntegrationInbox.source == "solo_pr", IntegrationInbox.event_key == payload.event_id)))) == 1
