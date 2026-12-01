"""Negative tests for the reviewed privilege, grant, credential and queue boundaries."""
import asyncio,json,time
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from sqlalchemy import select
from fastapi import HTTPException
from app import auth,secret_box,catalog_finance
from app.db import now,Admin
from app.crm_models import Account,OidcLink,PaymentCheckout,ConnectionVault
from app.catalog_models import CatalogAction,CatalogRevision
from app.integrations import sign_payload
from test_crm import contact,order
pytest_plugins=("test_operational","test_crm")

def provision(crm,monkeypatch,**values):
    monkeypatch.setenv("STAFF_PROVISION_SECRET","dedicated-staff-fixture")
    monkeypatch.setenv("STAFF_PROVISION_ISSUER","https://login.example.test/realms/solo-pr")
    monkeypatch.setenv("STAFF_PROVISION_CRM_PROJECT_ID","p")
    body={"source":"solo_pr","data":{"issuer":"https://login.example.test/realms/solo-pr",
        "subject":"staff-subject","email":"helper@example.test","role":"partner","project_id":"p",**values}}
    raw=json.dumps(body).encode();ts=str(int(time.time()))
    return crm.client.post("/api/crm/integrations/solo_pr/staff",content=raw,
        headers={"x-solo-timestamp":ts,"x-solo-signature":sign_payload("dedicated-staff-fixture",raw,ts)})

def test_provision_does_not_link_email_or_owner_or_foreign_issuer(crm,monkeypatch):
    assert provision(crm,monkeypatch,email="owner@example.ru").status_code==409
    assert provision(crm,monkeypatch,role="owner").status_code==409
    assert provision(crm,monkeypatch,issuer="https://evil.example/realms/solo-pr").status_code==409
    assert provision(crm,monkeypatch,project_id="secret").status_code==409
    with crm.db() as db:
        assert db.get(Account,"owner-account").password_hash
        assert not list(db.scalars(select(OidcLink)))

def test_staff_identity_is_idempotent_and_partner_is_editor(crm,monkeypatch):
    a=provision(crm,monkeypatch);assert a.status_code==200,a.text
    b=provision(crm,monkeypatch);assert b.json()["account_id"]==a.json()["account_id"]
    with crm.db.begin() as db:
        account=db.get(Account,a.json()["account_id"]);admin=db.get(Admin,account.admin_id)
        assert admin.role=="editor";admin.active=False
    assert provision(crm,monkeypatch).status_code==409
    with crm.db.begin() as db:
        db.get(Admin,account.admin_id).active=True
        db.get(OidcLink,a.json()["link_id"]).provisioning_status="revoked"
    assert provision(crm,monkeypatch).status_code==409

def test_staff_rejects_general_integration_key(crm,monkeypatch):
    monkeypatch.setenv("SOLO_PR_WEBHOOK_SECRET","general-fixture")
    monkeypatch.setenv("STAFF_PROVISION_SECRET","dedicated-fixture")
    raw=b'{}';ts=str(int(time.time()))
    response=crm.client.post("/api/crm/integrations/solo_pr/staff",content=raw,
        headers={"x-solo-timestamp":ts,"x-solo-signature":sign_payload("general-fixture",raw,ts)})
    assert response.status_code==401

def test_manager_lists_only_assigned_agreements(crm):
    a=crm.client.post("/api/crm/staff",json={"login":"manager-check","password":"manager-check-password","project_ids":["p"]}).json()
    own=contact(crm,owner_id=a["id"]);other=contact(crm)
    for p in (own,other):
        r=crm.client.post("/api/crm/projects/p/agreements",json={"person_id":p["person_id"],"title":"Условия работы"})
        assert r.status_code==200,r.text
    token=crm.client.post("/api/crm/login",json={"login":"manager-check","password":"manager-check-password"}).json()["token"]
    crm.client.headers["Authorization"]="Bearer "+token
    rows=crm.client.get("/api/crm/projects/p/agreements").json()
    assert len(rows)==1 and rows[0]["person_id"]==own["person_id"]

@pytest.mark.parametrize("state,expired,academic,capability",[
    ("cancelled",False,True,"course.view"),("open",True,True,"course.view"),
    ("open",False,False,"certificate.issue")])
def test_direct_grant_never_emits_disallowed_access(crm,state,expired,academic,capability):
    from app.crm_models import Order,IntegrationOutbox
    o=order(crm)
    with crm.db.begin() as db:
        row=db.get(Order,o["id"]);row.state=state;row.academic_complete=academic
    body={"resource":"specific-course","capability":capability,"min_paid_percent":0}
    if expired:body["expires_at"]=(now()-timedelta(days=1)).isoformat()
    r=crm.client.post("/api/crm/orders/"+o["id"]+"/grants",json=body);assert r.status_code==200,r.text
    with crm.db() as db:
        assert not list(db.scalars(select(IntegrationOutbox).where(IntegrationOutbox.kind=="access.granted")))

def test_wrong_key_fails_closed_and_missing_persistent_key_keeps_history(crm,monkeypatch,tmp_path):
    monkeypatch.setenv("CRM_SECRETS_FERNET_KEY",secret_box.derive_dev_key_from_seed("one"));secret_box.reset_fernet_cache()
    blob=secret_box.encrypt_mapping({"secret":"fixture-only"})
    monkeypatch.setenv("CRM_SECRETS_FERNET_KEY",secret_box.derive_dev_key_from_seed("two"));secret_box.reset_fernet_cache()
    with pytest.raises(HTTPException):secret_box.decrypt_mapping(blob)
    monkeypatch.delenv("CRM_SECRETS_FERNET_KEY")
    monkeypatch.setenv("CRM_SECRETS_REQUIRE_PERSISTENT","1")
    monkeypatch.setenv("CRM_SECRETS_FERNET_KEY_PATH",str(tmp_path/"missing.key"))
    monkeypatch.chdir(tmp_path)
    import app.db
    monkeypatch.setattr(app.db,"Session",crm.db)
    with crm.db.begin() as db:
        db.add(ConnectionVault(id="encrypted-history",project_id="p",type="yookassa",label="Магазин",
            meta={"shop_id":"old-shop"},secrets_blob=blob,secret_masks={},has_secret=True))
    secret_box.reset_fernet_cache()
    with pytest.raises(HTTPException):secret_box.get_fernet()
    assert not (tmp_path/"missing.key").exists()
    secret_box.reset_fernet_cache()

def test_historic_shop_is_resolved_without_switching_current(crm,monkeypatch):
    from app.merchant_auth import checkout_auth
    monkeypatch.setenv("CRM_SECRETS_FERNET_KEY",secret_box.derive_dev_key_from_seed("historic"));secret_box.reset_fernet_cache()
    monkeypatch.setattr("app.merchant_auth.runtime_pair",lambda:("new-shop","new-fixture-key"))
    blob=secret_box.encrypt_mapping({"secret_key":"old-fixture-key"})
    with crm.db.begin() as db:
        db.add(ConnectionVault(id="old",project_id="p",type="yookassa",label="Прежний магазин",
            meta={"shop_id":"old-shop","purpose":"acceptance"},secrets_blob=blob,secret_masks={},has_secret=True))
        db.flush()
        assert checkout_auth(db,SimpleNamespace(connection_id="old",shop_id="old-shop"))==("old-shop","old-fixture-key")
    secret_box.reset_fernet_cache()


def test_historical_payment_webhook_verified_with_archived_shop_when_current_removed(crm,monkeypatch,tmp_path):
    import httpx,base64
    from app import payment_vault
    from app.crm_models import Invoice,Payment
    monkeypatch.setenv('CRM_PAYMENT_SECRETS_PATH',str(tmp_path/'empty-payment.env'))
    monkeypatch.setenv('CRM_SECRETS_FERNET_KEY',secret_box.derive_dev_key_from_seed('old-shop-webhook'));secret_box.reset_fernet_cache()
    monkeypatch.delenv('YOOKASSA_SHOP_ID',raising=False);monkeypatch.delenv('YOOKASSA_SECRET_KEY',raising=False)
    purchase=order(crm)
    with crm.db.begin() as db:
        db.add(ConnectionVault(id='archived-shop',project_id='p',type='yookassa',label='Прежний магазин',meta={'shop_id':'old-shop','purpose':'acceptance'},
            secrets_blob=secret_box.encrypt_mapping({'secret_key':'old-fixture-key'}),secret_masks={},has_secret=True))
        db.add(Invoice(id='old-invoice',order_id=purchase['id'],number='old-1',amount_minor=100000,test=False,state='pending'));db.flush()
        db.add(PaymentCheckout(id='old-checkout',order_id=purchase['id'],invoice_id='old-invoice',request_key='old-request',
            shop_id='old-shop',connection_id='archived-shop',external_id='old-payment',request_payload={}))
    client_type=httpx.AsyncClient;seen=[]
    def provider(request):
        seen.append(request.headers['authorization'])
        return httpx.Response(200,json={'id':'old-payment','status':'succeeded','paid':True,'test':False,
            'recipient':{'account_id':'old-shop'},'amount':{'value':'1000.00','currency':'RUB'},'metadata':{'invoice_id':'old-invoice'}})
    monkeypatch.setattr('app.yookassa_verification.httpx.AsyncClient',lambda **kwargs:client_type(transport=httpx.MockTransport(provider),**kwargs))
    event={'event':'payment.succeeded','object':{'id':'old-payment'}}
    for _ in range(2):
        r=crm.client.post('/api/crm/yookassa/webhook',json=event);assert r.status_code==200,r.text
    assert seen and all(s=='Basic '+base64.b64encode(b'old-shop:old-fixture-key').decode() for s in seen)
    with crm.db() as db:assert len(list(db.scalars(select(Payment).where(Payment.external_id=='old-payment'))))==1
    secret_box.reset_fernet_cache()

def test_finance_poll_advances_past_bad_pending_rows(crm,monkeypatch):
    o=order(crm)
    monkeypatch.setenv("SERVICE_CATALOG_ENABLED","1")
    with crm.db.begin() as db:
        for i in range(12):db.add(CatalogAction(id=f"action-{i:02d}",order_id=o["id"],kind="refund",
            request_key=f"request-{i}",payload={},actor_id=123,state="pending"))
    seen=[]
    async def refused(factory,ident):
        seen.append(ident);raise HTTPException(503,"private provider fixture")
    monkeypatch.setattr(catalog_finance,"refresh",refused)
    asyncio.run(catalog_finance.poll(crm.db));asyncio.run(catalog_finance.poll(crm.db))
    assert len(set(seen))==12
    with crm.db() as db:
        assert all(row.next_poll_at and row.poll_error=="provider_503" for row in db.scalars(select(CatalogAction)))

def test_catalog_audit_ids_are_big_integer():
    from sqlalchemy import BigInteger
    from app.catalog_models import CatalogPublication
    assert all(isinstance(m.__table__.c.actor_id.type,BigInteger) for m in (CatalogRevision,CatalogPublication,CatalogAction))

def test_explicit_revoke_keeps_passwords_and_history(crm,monkeypatch):
    from scripts.revoke_staff_access import revoke
    a=crm.client.post("/api/crm/staff",json={"login":"test1","password":"tester-only-password","project_ids":["p"]}).json()
    with crm.db() as db:
        account=db.scalar(select(Account).where(Account.admin_id==a["id"]));ident=account.id;before=account.password_hash
    assert revoke(crm.db,[ident])[0]["active"]
    monkeypatch.setattr(auth,"revoke_sessions",lambda ident:None)
    revoke(crm.db,[ident],apply=True)
    with crm.db() as db:
        assert not db.get(Admin,a["id"]).active
        assert db.get(Account,ident).password_hash==before
        assert db.get(Account,"owner-account").password_hash
    with pytest.raises(ValueError):revoke(crm.db,["owner-account"],apply=True)

def test_bootstrap_is_previewed_owner_only_idempotent_and_never_sends(crm):
    from app.crm_models import IntegrationOutbox,Product,Payment
    path="/api/crm/projects/p/launch/bootstrap"
    preview=crm.client.post(path,json={"operation":"preview"});assert preview.status_code==200,preview.text
    items=preview.json()["items"];assert len(items)==4
    flagship=next(i for i in items if i["key"]=="flagship")
    assert flagship["service"]["price_minor"]==18000000
    assert [p["percent"] for p in flagship["service"]["payment_plan"]]==[25]*4
    assert next(i for i in items if i["key"]=="documents")["service"]["price_minor"]==199000
    body={"operation":"commit","source_hash":preview.json()["source_hash"]}
    assert crm.client.post(path,json=body).json()["created"]==4
    assert crm.client.post(path,json=body).json()["created"]==0
    with crm.db() as db:
        assert all(not p.active for p in db.scalars(select(Product)))
        assert not list(db.scalars(select(Payment)))
        assert not list(db.scalars(select(IntegrationOutbox)))
    check=crm.client.get("/api/crm/projects/p/launch-readiness").json()
    assert check["ready"] is False
    assert next(s for s in check["steps"] if s["key"]=="documents")["state"]=="missing"
