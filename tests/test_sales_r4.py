from test_crm import crm, contact, product, order  # noqa:F401
from test_operational import system  # noqa:F401
from app.crm_models import Payment, Order, PaymentCheckout, Invoice
from uuid import uuid4


def test_native_money_filters_paging_and_frozen_title(crm):
    person = contact(crm, name='Ольга')
    item = product(crm, amount=10000)
    first = order(crm, person, item, request_key='first-sales-order')
    second = order(crm, person, item, request_key='second-sales-order')
    with crm.db.begin() as db:
        db.add(Payment(id=str(uuid4()), order_id=first['id'], provider='manual', external_id='paid-first', amount_minor=8000, kind='payment'))
        db.add(Payment(id=str(uuid4()), order_id=first['id'], provider='manual', external_id='refund-first', amount_minor=2000, kind='refund'))
    result = crm.client.get('/api/crm/projects/p/sales?payment=partial').json()
    assert result['total'] == 1
    assert result['items'][0]['paid_minor'] == 6000
    assert result['items'][0]['balance_minor'] == 4000
    assert crm.client.get('/api/crm/projects/p/sales?payment=unpaid').json()['items'][0]['id'] == second['id']
    assert crm.client.get('/api/crm/projects/p/sales?limit=1').json()['total'] == 2
    assert len(crm.client.get('/api/crm/projects/p/sales?offset=1&limit=1').json()['items']) == 1
    assert crm.client.get('/api/crm/projects/p/sales?q=%25').json()['total'] == 0
    assert crm.client.get('/api/crm/projects/p/sales?q=Ольга').json()['total'] == 2
    assert crm.client.get('/api/crm/projects/p/sales?since=2026-01-01').status_code == 422


def test_detail_does_not_invent_account_or_expose_payment_payload(crm):
    o = order(crm)
    with crm.db.begin() as db:
        db.add(Invoice(id='invoice-check', order_id=o['id'], number='12345678', amount_minor=100000, test=True, state='pending'))
        db.flush()
        db.add(PaymentCheckout(id=str(uuid4()), order_id=o['id'], invoice_id='invoice-check', request_key='test-checkout', shop_id='123', request_payload={'test':True,'secret':'never-show-this'}, confirmation_url='https://example.invalid/private-token'))
    response = crm.client.get('/api/crm/sales/'+o['id'])
    assert response.status_code == 200, response.text
    data = response.json()
    assert data['account']['linked'] is False
    assert data['payments'] == []
    assert data['attempts'][0]['test'] is True
    assert 'never-show-this' not in response.text and 'private-token' not in response.text


def test_project_scope_and_no_lookup_leak(crm):
    o = order(crm)
    assert crm.client.post('/api/crm/staff', json={'login':'limited-sales','password':'limited-password-12','project_ids':['secret']}).status_code == 200
    login = crm.client.post('/api/crm/login',json={'login':'limited-sales','password':'limited-password-12'}).json()
    crm.client.headers['Authorization'] = 'Bearer '+login['token']
    assert crm.client.get('/api/crm/projects/p/sales').status_code == 404
    assert crm.client.get('/api/crm/sales/'+o['id']).status_code in [403,404]
