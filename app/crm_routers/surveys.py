"""Versioned site survey intake. Claims and operator decisions remain separate."""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import time
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    StrictStr,
    model_validator,
)
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError

from app.crm_models import ContactPoint, IntegrationInbox, Person, PersonLink, Profile
from app.crm_service import uid
from app.db import Contact as FunnelContact
from app.db import Project, Session, now
from app.person_graph import address_hash, record_interaction

router = APIRouter()


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Question(Strict):
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    title: str = Field(min_length=1, max_length=500)
    description: str = Field(max_length=2000)
    kind: Literal["short", "long", "single", "multiple", "scale"]
    required: bool
    options: list[str] = Field(max_length=20)
    min: int = Field(ge=0, le=10)
    max: int = Field(ge=1, le=10)


class Form(Strict):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(max_length=4000)
    thankYou: str = Field(min_length=1, max_length=1000)
    contactMode: Literal["none", "optional", "required"]
    questions: list[Question] = Field(min_length=1, max_length=30)


class Contact(Strict):
    name: str = Field(max_length=200)
    email: str = Field(max_length=250)


class Consents(Strict):
    processing: Literal[True]
    marketing: bool
    version: str = Field(min_length=1, max_length=80)
    processing_text: str = Field(min_length=1, max_length=4000)
    marketing_text: str = Field(min_length=1, max_length=4000)
    received_at: str = Field(min_length=1, max_length=40)


class Completion(Strict):
    event_id: str = Field(max_length=80)
    kind: Literal["survey.completed"]
    response_id: str = Field(pattern=r"^[a-f0-9-]{36}$")
    survey_id: str = Field(pattern=r"^[a-f0-9-]{36}$")
    survey_code: str = Field(pattern=r"^[a-f0-9]{32}$")
    revision: str = Field(pattern=r"^[a-f0-9-]{36}$")
    project_id: str = Field(pattern=r"^[a-f0-9-]{36}$")
    completed_at: str = Field(min_length=1, max_length=40)
    survey: Form
    answers: dict[str, StrictStr | list[StrictStr] | StrictInt | StrictFloat]
    contact: Contact
    source: str = Field(max_length=100)
    consents: Consents
    identity_status: Literal["self_report"]

    @model_validator(mode="after")
    def validate_answers(self):
        if self.event_id != "survey:" + self.response_id:
            raise ValueError("Invalid event identity")
        ids = {q.id for q in self.survey.questions}
        if len(ids) != len(self.survey.questions) or set(self.answers) - ids:
            raise ValueError("Invalid questions")
        for q in self.survey.questions:
            value = self.answers.get(q.id)
            if value is None or value == "" or value == []:
                if q.required:
                    raise ValueError("Missing answer")
                continue
            if q.kind == "scale":
                valid = type(value) is int and q.min <= value <= q.max
            elif q.kind == "multiple":
                valid = isinstance(value, list) and len(value) <= 20 and len(set(value)) == len(value) and all(v in q.options for v in value)
            else:
                valid = isinstance(value, str) and bool(value.strip()) and len(value) <= (500 if q.kind == "short" else 5000) and (q.kind != "single" or value in q.options)
            if not valid:
                raise ValueError("Invalid answer")
        if self.contact.email and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", self.contact.email):
            raise ValueError("Invalid email")
        if self.survey.contactMode == "required" and not (self.contact.name and self.contact.email):
            raise ValueError("Contact required")
        if self.survey.contactMode == "none" and (self.contact.name or self.contact.email or self.consents.marketing):
            raise ValueError("Anonymous form must not include contact")
        if self.consents.marketing and not self.contact.email:
            raise ValueError("Marketing claim requires email")
        return self


@router.post("/integrations/solo_pr/surveys")
async def receive_survey(request: Request):
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > 512 * 1024:
            raise HTTPException(413, "Survey too large")
    secret = os.getenv("PRISMA_CRM_SECRET", "")
    timestamp = request.headers.get("x-prisma-timestamp", "")
    nonce = request.headers.get("x-prisma-nonce", "")
    if not secret or not re.fullmatch(r"\d{10,12}", timestamp) or abs(time.time() - int(timestamp)) > 300 or not re.fullmatch(r"[a-f0-9]{48}", nonce) or request.url.query:
        raise HTTPException(401, "Invalid signature")
    digest = hashlib.sha256(raw).hexdigest()
    message = f"v1\n{timestamp}\n{nonce}\nPOST\n{request.url.path}\n{digest}"
    expected = hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()
    signature = request.headers.get("x-prisma-signature", "")
    if not re.fullmatch(r"[a-f0-9]{64}", signature) or not hmac.compare_digest(expected, signature):
        raise HTTPException(401, "Invalid signature")
    try:
        body = Completion.model_validate_json(raw)
    except ValueError as exc:
        raise HTTPException(422, "Invalid survey") from exc
    allowlist = os.getenv("SURVEY_PROJECT_IDS", os.getenv("PRISMA_PROJECT_IDS", ""))
    if body.project_id not in {p.strip() for p in allowlist.split(",") if p.strip()}:
        raise HTTPException(403, "Project not allowed")
    with Session.begin() as db:
        if db.get_bind().dialect.name == "postgresql":
            key = int.from_bytes(hashlib.sha256(body.event_id.encode()).digest()[:8], signed=True)
            db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})
        if not db.get(Project, body.project_id):
            raise HTTPException(404, "Project not found")
        db.execute(delete(IntegrationInbox).where(IntegrationInbox.source == "survey_nonce", IntegrationInbox.created_at < now() - timedelta(seconds=601)))
        try:
            with db.begin_nested():
                db.add(IntegrationInbox(id=uid(), source="survey_nonce", event_key=hashlib.sha256(nonce.encode()).hexdigest(), kind="nonce", payload={}, state="applied"))
                db.flush()
        except IntegrityError as exc:
            raise HTTPException(401, "Replayed request") from exc
        previous = db.scalar(select(IntegrationInbox).where(IntegrationInbox.source == "solo_pr_survey", IntegrationInbox.event_key == body.event_id))
        if previous:
            if previous.payload.get("body_hash") != digest:
                raise HTTPException(409, "Survey identity conflict")
            return {"response_id": body.response_id, "person_id": previous.payload.get("person_id"), "duplicate": True}
        person_id = None
        if body.contact.name or body.contact.email:
            person = Person(id=uid(), lifecycle_stage="provisional", display_name=body.contact.name or "Участник опроса", extra={"source": "survey", "identity_status": "self_report"})
            db.add(person)
            db.flush()
            person_id = person.id
            db.add(PersonLink(id=uid(), person_id=person.id, service="solo_pr", native_id=body.event_id, verified_by="self_report"))
            local = FunnelContact(id=uid(), person_id=person.id)
            db.add(local)
            db.flush()
            db.add(Profile(id=uid(), contact_id=local.id, person_id=person.id, project_id=body.project_id, name=person.display_name, email=body.contact.email.lower() or None, source="survey", tags=["Опрос", body.survey.title[:80]], extra={"response_id": body.response_id, "survey_id": body.survey_id, "marketing_consent_claimed": body.consents.marketing, "identity_status": "self_report"}, stopped=False))
            if body.contact.email:
                email = body.contact.email.strip().lower()
                db.add(ContactPoint(id=uid(), person_id=person.id, channel="email", raw_value=email, normalized_value=email, address_hash=address_hash("email", email), verified=False))
            record_interaction(db, person_id=person.id, project_id=body.project_id, kind="survey.completed", direction="inbound", channel="web", source_service="solo_pr", external_event_key=body.event_id, evidence_status="self_report", payload=body.model_dump())
        db.add(IntegrationInbox(id=uid(), source="solo_pr_survey", event_key=body.event_id, kind=body.kind, payload={**body.model_dump(), "person_id": person_id, "body_hash": digest}, state="applied"))
        return {"response_id": body.response_id, "person_id": person_id, "duplicate": False}
