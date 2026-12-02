import hashlib
import hmac
import json
import time
import uuid
import pytest
from sqlalchemy import select, func
from app.crm_models import Account, OidcLink, Membership
from app.db import Admin, Event
from app.crm_routers import access_admin

pytest_plugins = ("test_operational", "test_crm")
ISSUER = "https://idp.example.invalid/realms/solo"
OWNER = "11111111-1111-4111-8111-111111111111"
SUBJECT = "22222222-2222-4222-8222-222222222222"
SECRET = "access-" + "x" * 40


@pytest.fixture
def access(crm, monkeypatch):
    import redis

    monkeypatch.setattr(access_admin, "Session", crm.db)
    monkeypatch.setenv("ACCESS_ADMIN_SECRET", SECRET)
    monkeypatch.setenv("ACCESS_ADMIN_ISSUER", ISSUER)
    monkeypatch.setenv("ACCESS_SUPERADMIN_SUB", OWNER)
    monkeypatch.setattr(redis.Redis, "from_url", lambda *a, **kw: crm.cache)

    def send(**changes):
        body = {
            "version": 1,
            "operation": "set_role",
            "actor": {"issuer": ISSUER, "subject": OWNER},
            "target": {
                "issuer": ISSUER,
                "subject": SUBJECT,
                "email": "person@example.invalid",
                "name": "Manager",
            },
            "role": "manager",
            "projects": ["p"],
            "requestId": str(uuid.uuid4()),
            **changes,
        }
        raw = json.dumps(body).encode()
        stamp = str(int(time.time()))
        nonce = str(uuid.uuid4())
        sig = hmac.new(
            SECRET.encode(),
            b"access-admin-v1\n"
            + stamp.encode()
            + b"\n"
            + nonce.encode()
            + b"\n"
            + raw,
            hashlib.sha256,
        ).hexdigest()
        return crm.client.post(
            "/api/crm/internal/access-admin",
            content=raw,
            headers={
                "content-type": "application/json",
                "x-access-timestamp": stamp,
                "x-access-nonce": nonce,
                "x-access-signature": sig,
            },
        )

    return send


def test_native_grant_and_revoke_keep_account_and_history(access, crm):
    response = access()
    assert response.status_code == 200, response.text
    with crm.db() as db:
        link = db.scalar(select(OidcLink).where(OidcLink.subject == SUBJECT))
        account = db.get(Account, link.account_id)
        aid = account.admin_id
        account_id = account.id
        password = account.password_hash
        assert db.get(Admin, aid).active
        assert list(
            db.scalars(select(Membership.project_id).where(Membership.admin_id == aid))
        ) == ["p"]
    response = access(role="owner")
    assert response.status_code == 200, response.text
    response = access(role="none")
    assert response.status_code == 200, response.text
    with crm.db() as db:
        assert not db.get(Admin, aid).active
        assert db.get(Account, account_id).password_hash == password
        assert (
            db.scalar(
                select(OidcLink).where(OidcLink.subject == SUBJECT)
            ).provisioning_status
            == "revoked"
        )
        events = list(
            db.scalars(
                select(Event).where(Event.kind == "crm.staff.superadmin_role_changed")
            )
        )
        assert len(events) == 3 and all(
            e.payload["actor_subject"] == OWNER for e in events
        )


def test_wrong_project_rolls_back_the_whole_new_account(access, crm):
    assert access(projects=["not-a-project"]).status_code == 422
    with crm.db() as db:
        assert (
            db.scalar(select(Account).where(Account.email == "person@example.invalid"))
            is None
        )
        assert db.scalar(select(OidcLink).where(OidcLink.subject == SUBJECT)) is None


def test_existing_mailbox_is_not_a_license_to_rebind_native_owner(access, crm):
    response = access(
        target={"issuer": ISSUER, "subject": SUBJECT, "email": "owner@example.ru"}
    )
    assert response.status_code == 409
    with crm.db() as db:
        assert db.get(Account, "owner-account").admin_id == 123


@pytest.mark.parametrize("role", ["superadmin", None, {}])
def test_invalid_role_does_not_change_any_account(access, crm, role):
    assert access(role=role).status_code == 422
    with crm.db() as db:
        assert db.scalar(select(func.count()).select_from(Account)) == 1
