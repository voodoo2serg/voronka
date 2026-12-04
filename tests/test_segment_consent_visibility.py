import json

from sqlalchemy import select
from test_crm import crm  # noqa: F401
from test_m2m_communications import _headers, m2m  # noqa: F401
from test_operational import system  # noqa: F401

from app.crm_models import Consent, ContactPoint, Person, Profile
from app.db import Contact
from app.person_graph import address_hash


def test_unfiltered_segment_shows_receipt_and_stop_without_changing_them(m2m, monkeypatch):
    with m2m.db.begin() as db:
        db.add(Person(id="survey-person", display_name="Участник"))
        db.flush()
        db.add(Contact(id="survey-contact", person_id="survey-person"))
        db.flush()
        db.add(Profile(id="survey-profile", contact_id="survey-contact", person_id="survey-person", project_id="p", name="Участник", email="person@example.invalid", stopped=True, extra={"marketing_consent_claimed": True}))
        db.add(ContactPoint(id="survey-point", person_id="survey-person", channel="email", raw_value="person@example.invalid", normalized_value="person@example.invalid", address_hash=address_hash("email", "person@example.invalid"), verified=False))
        db.flush()
        db.add(Consent(id="survey-consent", contact_point_id="survey-point", purpose="marketing", status="denied", evidence="Ответ в анкете"))
    value = {"channel": "email", "purpose": "marketing", "only_sendable": False, "missing_policy": "deny", "limit": 200, "offset": 0}
    raw = json.dumps(value).encode()
    response = m2m.client.post("/api/crm/m2m/projects/p/segments/export", content=raw, headers=_headers(raw, scopes="contact:segment:read"))
    assert response.status_code == 200, response.text
    point = next(row for row in response.json()["items"] if row["contact_point_id"] == "survey-point")
    assert point["consent_status"] == "denied" and point["profile_stopped"] is True
    assert point["verified"] is False and point["consent_source"] == "Ответ в анкете"
    assert point["marketing_consent_claimed"] is True
    with m2m.db() as db:
        assert db.get(Consent, "survey-consent").status == "denied"
        assert db.scalar(select(Profile).where(Profile.id == "survey-profile")).stopped is True
    monkeypatch.setenv("SIGNAL_M2M_SCOPES", "timeline:write")
    receipt = {"person_id": "survey-person", "email": "person@example.invalid", "channel": "email", "purpose": "individual", "status": "accepted", "external_event_key": "individual:one:accepted", "communication_key": "individual:one", "kind": "operator.individual_message", "body_preview": "Материалы курса", "evidence_ref": "signal:individual:one"}
    raw = json.dumps(receipt).encode()
    saved = m2m.client.post("/api/crm/m2m/projects/p/communications/ingest", content=raw, headers=_headers(raw, scopes="timeline:write"))
    assert saved.status_code == 200, saved.text
    with m2m.db() as db:
        assert db.get(Consent, "survey-consent").status == "denied"
