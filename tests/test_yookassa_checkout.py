import json
import time
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select

from app import payment_vault, yookassa
from app.crm_models import AccessGrant, Invoice, Payment, PaymentCheckout
from app.db import now
from app.integrations import sign_payload
from test_crm import contact, order, product

pytest_plugins = ("test_operational", "test_crm")


@pytest.fixture
def provider(crm, monkeypatch, tmp_path):
    monkeypatch.setenv("CRM_PAYMENT_SECRETS_PATH", str(tmp_path / "payments.env"))
    payment_vault.apply_updates({"YOOKASSA_SHOP_ID": "123", "YOOKASSA_SECRET_KEY": "secret_test_key",
        "YOOKASSA_ENABLED": "1", "YOOKASSA_RECEIPT_MODE": "provider", "YOOKASSA_VAT_CODE": "1"})
    calls = []
    state = {"test": False, "fail": False}
    payments = {}

    def respond(request):
        assert request.headers["authorization"].startswith("Basic ")
        calls.append(request)
        if request.url.path == "/v3/me":
            return httpx.Response(200, json={"account_id": "123", "test": state["test"], "status": "enabled"})
        if request.url.path == '/v3/payments' and request.method=='GET':
            return httpx.Response(200,json={'type':'list','items':[]})
        if request.method == "POST":
            key = request.headers["idempotence-key"]
            data = json.loads(request.content)
            if key in payments:
                assert payments[key]["metadata"] == data["metadata"]
            payment = payments.setdefault(key, {**data, "id": "pay-" + key, "status": "pending", "paid": False,
                "test": state["test"], "recipient": {"account_id": "123"},
                "confirmation": {"type": "redirect", "confirmation_url": "https://yoomoney.ru/checkout/" + key}})
            if state["fail"]:
                raise httpx.ReadTimeout("Response lost after payment creation")
            return httpx.Response(200, json=payment)
        for payment in payments.values():
            if request.url.path.endswith('/' + payment['id']):
                return httpx.Response(200, json=payment)
        return httpx.Response(404)

    cls = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: cls(transport=httpx.MockTransport(respond), **kw))
    return calls, state, payments


def purchase(crm):
    return order(crm, person=contact(crm, email="buyer@example.ru"),
                 item=product(crm, amount=20099, config={"course_id": "course-one"}))


def pay(crm, oid, key="checkout-request-1"):
    return crm.client.post(f"/api/crm/orders/{oid}/yookassa", json={"request_key": key})


def notify(crm, payment, status="succeeded"):
    payment.update(status=status, paid=status == "succeeded")
    return crm.client.post('/api/crm/yookassa/webhook', json={"type": "notification", "event": "payment." + status,
        "object": {"id": payment["id"], "amount": {"value": "0.01", "currency": "USD"}}})


def test_ping_contacts_provider_without_creating_money(crm, provider):
    response = crm.client.post('/api/crm/payment-providers/yookassa/test-ping')
    assert response.status_code == 200, response.text
    assert response.json()["test"] is False
    assert response.json()["ready"] is True
    assert all(call.method == "GET" for call in provider[0])
    assert "secret_test_key" not in response.text

def test_connection_history_records_success_and_controlled_failure(crm,provider,monkeypatch):
    assert crm.client.post('/api/crm/payment-providers/yookassa/test-ping').status_code==200
    from fastapi import HTTPException
    async def refused():raise HTTPException(503,'ЮKassa не приняла Shop ID или секретный ключ')
    monkeypatch.setattr(yookassa,'shop_settings',refused)
    assert crm.client.post('/api/crm/payment-providers/yookassa/test-ping').status_code==503
    r=crm.client.get('/api/crm/payment-providers/yookassa/check-history');assert r.status_code==200
    checks=r.json()['items'];assert len(checks)==2 and {c['ok'] for c in checks}=={True,False}
    assert 'secret_test_key' not in r.text and 'Authorization' not in r.text
    assert all(call.method=='GET' for call in provider[0])

@pytest.mark.parametrize('field,value',[('shop_id','AgentID: 520506'),('shop_id','١٢٣'),('secret_key','test_кириллица'),('secret_key','test_abc def'),('secret_key',r'test\_example')])
def test_malformed_credentials_rejected_before_vault_change(crm,provider,field,value):
    before=payment_vault.secrets_path().read_bytes()
    r=crm.client.put('/api/crm/payment-providers/credentials',json={'provider':'yookassa','fields':{field:value}})
    assert r.status_code==422 and value not in r.text
    assert payment_vault.secrets_path().read_bytes()==before


def test_checkout_receipt_and_double_click_reuse_durable_intent(crm, provider):
    oid = purchase(crm)["id"]
    first = pay(crm, oid)
    assert first.status_code == 200, first.text
    assert pay(crm, oid, 'another-click-2').json() == first.json()
    posts = [r for r in provider[0] if r.method == 'POST']
    assert len(posts) == 1
    payload = json.loads(posts[0].content)
    assert payload['amount'] == {'value': '200.99', 'currency': 'RUB'}
    assert payload['receipt']['customer']['email'] == 'buyer@example.ru'
    assert payload['receipt']['items'][0]['vat_code'] == 1
    assert payload['capture'] is True
    with crm.db() as db:
        assert db.scalar(select(PaymentCheckout)).external_id
        assert not list(db.scalars(select(Payment)))
        assert not list(db.scalars(select(AccessGrant)))


def test_timeout_retry_reuses_same_provider_key_and_payload(crm, provider):
    oid = purchase(crm)["id"]
    provider[1]["fail"] = True
    assert pay(crm, oid).status_code == 503
    provider[1]["fail"] = False
    assert pay(crm, oid).status_code == 200
    posts = [r for r in provider[0] if r.method == 'POST']
    assert posts[0].content == posts[1].content
    assert posts[0].headers['idempotence-key'] == posts[1].headers['idempotence-key']
    assert len(provider[2]) == 1


def test_old_uncertain_intent_never_reposts_after_provider_expiry(crm, provider):
    oid = purchase(crm)["id"]
    provider[1]["fail"] = True
    assert pay(crm, oid).status_code == 503
    with crm.db.begin() as db:
        db.scalar(select(PaymentCheckout)).created_at = now() - timedelta(days=2)
    provider[1]["fail"] = False
    assert pay(crm, oid).status_code == 409
    assert len([r for r in provider[0] if r.method == 'POST']) == 1


@pytest.mark.parametrize('test_mode', [False, True])
def test_verified_money_only_once_and_test_never_grants_access(crm, provider, test_mode):
    provider[1]['test'] = test_mode
    oid = purchase(crm)["id"]
    assert pay(crm, oid).status_code == 200
    payment = next(iter(provider[2].values()))
    assert notify(crm, payment, 'waiting_for_capture').status_code == 200
    with crm.db() as db:
        assert not list(db.scalars(select(Payment)))
    for _ in range(2):
        response = notify(crm, payment)
        assert response.status_code == 200, response.text
    with crm.db() as db:
        assert len(list(db.scalars(select(Payment)))) == (0 if test_mode else 1)


def signed_quote(crm, monkeypatch, payload):
    secret = 'checkout-integration-test-secret'
    monkeypatch.setenv('SOLO_PR_WEBHOOK_SECRET', secret)
    raw = json.dumps(payload).encode()
    ts = str(int(time.time()))
    return crm.client.post('/api/crm/integrations/commerce/quote', content=raw,
        headers={'Content-Type': 'application/json', 'X-Solo-Timestamp': ts, 'X-Solo-Signature': sign_payload(secret, raw, ts)})


def test_signed_site_checkout_grants_course_only_after_verified_live_payment(crm, provider, monkeypatch):
    item = product(crm, amount=20099, config={'course_id': 'course-one'})
    payload = {'project_id': 'p', 'product_id': item['id'], 'email': 'buyer@example.ru',
               'name': 'Buyer', 'request_key': 'site-checkout-order-1', 'checkout': True}
    result = signed_quote(crm, monkeypatch, payload)
    assert result.status_code == 200, result.text
    with crm.db() as db:
        assert not list(db.scalars(select(AccessGrant)))
    assert signed_quote(crm, monkeypatch, payload).json()['id'] == result.json()['id']
    assert signed_quote(crm, monkeypatch, {**payload, 'email': 'other@example.ru'}).status_code == 409
    payment = next(iter(provider[2].values()))
    # Stopping new sales cannot erase a payment on an already issued payment link.
    payment_vault.apply_updates({'YOOKASSA_ENABLED': '0'})
    assert notify(crm, payment).status_code == 200
    with crm.db() as db:
        grant = db.scalar(select(AccessGrant))
        assert grant.resource == 'course-one' and grant.min_paid_percent == 100
        assert len(list(db.scalars(select(Payment)))) == 1


@pytest.mark.parametrize('field,value', [('test', True), ('amount', {'value':'1.00', 'currency':'RUB'}),
    ('metadata', {'invoice_id':'unknown'}), ('recipient', {'account_id':'other-shop'})])
def test_forged_or_mismatched_provider_data_cannot_pay_invoice(crm, provider, field, value):
    oid = purchase(crm)['id']
    assert pay(crm, oid).status_code == 200
    payment = next(iter(provider[2].values()))
    payment[field] = value
    assert notify(crm, payment).status_code in (403,409)
    with crm.db() as db:
        assert not list(db.scalars(select(Payment)))


def test_webhook_cannot_pay_unbound_other_provider_invoice(crm, provider):
    oid = purchase(crm)['id']
    with crm.db.begin() as db:
        db.add(Invoice(id='other-provider', order_id=oid, number='12345', amount_minor=20099, test=False))
    provider[2]['forged'] = {'id':'real-but-unbound', 'recipient': {'account_id':'123'}, 'test':False,
        'amount': {'value':'200.99', 'currency':'RUB'}, 'metadata': {'invoice_id':'other-provider'}}
    assert notify(crm, provider[2]['forged']).status_code == 409


def test_disabled_and_unconfigured_fiscalization_never_create_payment(crm, provider):
    oid = purchase(crm)['id']
    payment_vault.apply_updates({'YOOKASSA_ENABLED':'0'})
    assert pay(crm, oid).status_code == 503
    payment_vault.apply_updates({'YOOKASSA_ENABLED':'1', 'YOOKASSA_RECEIPT_MODE': None})
    assert pay(crm, oid).status_code == 503
    assert not provider[2]


def test_urls_are_validated():
    from fastapi import HTTPException
    for value in ['http://yoomoney.ru/pay', 'https://yoomoney.ru.evil.test/pay', 'https://user:secret@yoomoney.ru/pay']:
        with pytest.raises(HTTPException):
            yookassa.confirmed_url(value)


def test_provider_auth_error_never_echoes_provider_body(crm, provider, monkeypatch):
    # Reset patched factory: transport is controlled entirely by this test.
    from httpx._client import AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: AsyncClient(transport=httpx.MockTransport(
        lambda req: httpx.Response(401, json={'description':'secret_test_key private error'})), **kw))
    r = crm.client.post('/api/crm/payment-providers/yookassa/test-ping')
    assert r.status_code == 503
    assert 'secret_test_key' not in r.text and 'private error' not in r.text

def test_gateway_settings_alone_do_not_pass_payment_acceptance_check(crm,provider,monkeypatch):
    from httpx._client import AsyncClient
    paths=[]
    def respond(request):
        paths.append(request.url.path)
        return httpx.Response(200,json={'account_id':'123','test':True,'status':'enabled'}) if request.url.path=='/v3/me' else httpx.Response(403,json={'description':'private provider response'})
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:AsyncClient(transport=httpx.MockTransport(respond),**kw))
    r=crm.client.post('/api/crm/payment-providers/yookassa/test-ping')
    assert r.status_code==503 and paths==['/v3/me','/v3/payments']
    history=crm.client.get('/api/crm/payment-providers/yookassa/check-history').json()['items']
    assert history[0]['ok'] is False and 'private provider response' not in str(history)


def test_vault_rejects_multiline_values_atomically(crm, provider):
    before = payment_vault.read_vault_map()
    with pytest.raises(ValueError):
        payment_vault.apply_updates({'YOOKASSA_SHOP_ID':'changed', 'YOOKASSA_SECRET_KEY':'a\nYOOKASSA_ENABLED=1'})
    assert payment_vault.read_vault_map() == before


def test_checkout_migration_preserves_existing_invoices(crm):
    import importlib.util
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import inspect
    oid = purchase(crm)['id']
    with crm.db.begin() as db:
        db.add(Invoice(id='migration-invoice', order_id=oid, number='migration-1', amount_minor=20099, test=True))
    from pathlib import Path
    spec = importlib.util.spec_from_file_location('checkout_migration', Path(__file__).resolve().parents[1] / 'migrations/versions/0016_payment_checkouts.py')
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with crm.db.kw['bind'].begin() as conn:
        PaymentCheckout.__table__.drop(conn)
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            assert 'crm_payment_checkouts' in inspect(conn).get_table_names()
            migration.downgrade()
            assert 'crm_payment_checkouts' not in inspect(conn).get_table_names()
            migration.upgrade()
    with crm.db() as db:
        assert db.get(Invoice, 'migration-invoice').amount_minor == 20099


def test_concurrent_checkout_and_notifications_are_idempotent_on_postgres(crm, provider):
    if crm.db.kw['bind'].dialect.name != 'postgresql':
        pytest.skip('PostgreSQL row locking verified in postgres-integration CI')
    from concurrent.futures import ThreadPoolExecutor
    oid = purchase(crm)['id']
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda i: pay(crm, oid, 'parallel-request-' + str(i)), range(2)))
    assert all(r.status_code == 200 for r in results)
    assert results[0].json() == results[1].json()
    payment = next(iter(provider[2].values()))
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda i: notify(crm, payment), range(2)))
    assert all(r.status_code == 200 for r in responses)
    with crm.db() as db:
        assert len(list(db.scalars(select(Payment)))) == 1
        assert len(list(db.scalars(select(PaymentCheckout)))) == 1
