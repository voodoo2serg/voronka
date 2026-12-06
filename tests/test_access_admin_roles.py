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


def test_platform_revocation_can_be_restored_but_old_native_disable_cannot(access,crm,monkeypatch):
    from contextlib import nullcontext
    from app import platform_revision
    monkeypatch.setattr(platform_revision,'revision_guard',lambda *a,**kw:nullcontext())
    assert access(role='owner',assignmentRevision=1).status_code==200
    assert access(role='none',assignmentRevision=2).status_code==200
    assert access(role='owner',assignmentRevision=3).status_code==200
    # A legacy/native disable is not evidence that the R1 dispatcher owns restoration.
    assert access(role='none').status_code==200
    response=access(role='owner',assignmentRevision=4)
    assert response.status_code==409 and response.json()['detail']=='native_staff_disabled'


def test_global_scope_filters_legacy_memberships_without_persisting_role_downgrade(access,crm,monkeypatch):
    from app import auth,platform_policy
    from app.db import Project
    from fastapi import HTTPException
    assert access(role='owner').status_code==200
    with crm.db.begin() as db:
        link=db.scalar(select(OidcLink).where(OidcLink.subject==SUBJECT));aid=db.get(Account,link.account_id).admin_id
        db.add(Project(id='foreign-platform-project',name='Foreign project'))
        db.flush();db.add(Membership(id=str(uuid.uuid4()),admin_id=aid,project_id='foreign-platform-project'))
    monkeypatch.setattr(auth,'cache',crm.cache)
    monkeypatch.setenv('PLATFORM_ACCESS_MODE','enforce')
    monkeypatch.setattr(platform_policy,'read_policy',lambda *a,**kw:{'role':'admin','projects':['p']})
    token=auth.issue_session(aid)
    response=crm.client.get('/api/crm/me',headers={'authorization':'Bearer '+token})
    assert response.status_code==200,response.text
    assert response.json()['role']=='editor'
    assert {p['id'] for p in response.json()['projects']}=={'p'}
    with crm.db() as db:
        assert db.get(Admin,aid).role=='owner'
        assert db.scalar(select(Membership).where(Membership.admin_id==aid,Membership.project_id=='foreign-platform-project'))
    def denied(*a,**kw):raise HTTPException(403,'service_disabled')
    monkeypatch.setattr(platform_policy,'read_policy',denied)
    assert crm.client.get('/api/crm/me',headers={'authorization':'Bearer '+token}).status_code==403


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
