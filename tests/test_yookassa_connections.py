import os
from unittest.mock import AsyncMock,patch
import pytest
from sqlalchemy import select
from test_crm import crm
from test_operational import system
from app import payment_vault,secret_box,yookassa_connections as service
from app.crm_models import ConnectionVault
from app.integrations import deliver_one
from app.crm_models import IntegrationOutbox
from app.db import now

@pytest.fixture
def configured(crm,monkeypatch,tmp_path):
    monkeypatch.setenv('CRM_PAYMENT_SECRETS_PATH',str(tmp_path/'secrets.env'))
    monkeypatch.setenv('CRM_SECRETS_FERNET_KEY',secret_box.derive_dev_key_from_seed('payment-directory-test'))
    secret_box.reset_fernet_cache()
    for key in payment_vault.ALLOWED_KEYS:monkeypatch.setenv(key,'')
    payment_vault.apply_updates({'YOOKASSA_SHOP_ID':'1542457','YOOKASSA_SECRET_KEY':'live_original_fixture_key','YOOKASSA_ENABLED':'1','YOOKASSA_RECEIPT_MODE':'provider','YOOKASSA_VAT_CODE':'1'})
    yield crm
    secret_box.reset_fernet_cache()

BASE='/api/crm/payment-providers/yookassa/connections'
def add(crm,shop='1234567',purpose='acceptance',key='test_new_fixture_key'):
    return crm.client.post(BASE,json={'project_id':'p','label':'Другой магазин','shop_id':shop,'secret_key':key,'purpose':purpose})

def test_import_is_idempotent_and_never_exposes_key(configured):
    for _ in range(2):
        r=configured.client.post(BASE+'/import-current',json={'project_id':'p'});assert r.status_code==200,r.text
    listed=configured.client.get(BASE);assert listed.status_code==200
    assert len(listed.json()['items'])==1 and listed.json()['items'][0]['current']
    assert listed.json()['items'][0]['check']['state']=='unchecked'
    assert 'live_original_fixture_key' not in listed.text and 'secrets_blob' not in listed.text

def test_new_shop_and_payout_credentials_preserve_current_and_each_other(configured):
    before=payment_vault.secrets_path().read_bytes()
    a=add(configured);b=add(configured,'520506','payouts','test_payout_fixture_key')
    assert a.status_code==b.status_code==200,(a.text,b.text)
    assert payment_vault.secrets_path().read_bytes()==before
    rows=configured.client.get(BASE).json()['items'];assert len(rows)==3
    assert next(r for r in rows if r['current'])['shop_id']=='1542457'
    with configured.db() as db:
        saved={r.meta['shop_id']:service.pair(r)[1] for r in db.scalars(select(ConnectionVault).where(ConnectionVault.type=='yookassa'))}
        assert saved=={'1542457':'live_original_fixture_key','1234567':'test_new_fixture_key','520506':'test_payout_fixture_key'}
    assert add(configured).status_code==409

def test_separate_check_and_explicit_selection_never_create_money(configured,monkeypatch):
    r=add(configured).json()
    fake=AsyncMock(return_value={'state':'ready','test':True,'payments_enabled':True,'note':'Приём подтверждён'})
    monkeypatch.setattr(service,'probe',fake)
    assert configured.client.post(BASE+'/'+r['id']+'/check').json()['check']['state']=='ready'
    assert os.getenv('YOOKASSA_SHOP_ID')=='1542457'
    assert configured.client.post(BASE+'/'+r['id']+'/activate',json={'confirmed':False}).status_code==422
    a=configured.client.post(BASE+'/'+r['id']+'/activate',json={'confirmed':True});assert a.status_code==200,a.text
    assert os.getenv('YOOKASSA_SHOP_ID')=='1234567' and os.getenv('YOOKASSA_ENABLED')=='0'
    assert not os.getenv('YOOKASSA_RECEIPT_MODE')
    assert len(configured.client.get(BASE).json()['items'])==2
    payout=add(configured,'520506','payouts').json()
    assert configured.client.post(BASE+'/'+payout['id']+'/activate',json={'confirmed':True}).status_code==422

def test_failed_check_is_red_and_does_not_change_current(configured,monkeypatch):
    from fastapi import HTTPException
    r=add(configured).json();monkeypatch.setattr(service,'probe',AsyncMock(side_effect=HTTPException(503,'private provider error')))
    result=configured.client.post(BASE+'/'+r['id']+'/check')
    assert result.status_code==200 and result.json()['check']['state']=='error'
    assert 'private provider error' not in result.text and os.getenv('YOOKASSA_SHOP_ID')=='1542457'

def test_credentials_change_invalidates_green_state(configured,monkeypatch):
    r=add(configured).json();monkeypatch.setattr(service,'probe',AsyncMock(return_value={'state':'ready','test':True,'payments_enabled':True,'note':'OK'}))
    configured.client.post(BASE+'/'+r['id']+'/check')
    with configured.db.begin() as db:
        row=db.get(ConnectionVault,r['id']);row.meta={**row.meta,'shop_id':'99999'}
    listed=configured.client.get(BASE).json()['items']
    assert next(i for i in listed if i['id']==r['id'])['check']['state']=='unchecked'

def test_legacy_replacement_preserves_old_credential_pair(configured):
    r=configured.client.put('/api/crm/payment-providers/credentials',json={'provider':'yookassa','project_id':'p','fields':{'shop_id':'999999','secret_key':'live_replacement_fixture'}})
    assert r.status_code==200,r.text
    with configured.db() as db:
        pairs=[service.pair(r) for r in db.scalars(select(ConnectionVault).where(ConnectionVault.type=='yookassa'))]
        assert ('1542457','live_original_fixture_key') in pairs and ('999999','live_replacement_fixture') in pairs

def test_directory_is_owner_only(configured):
    configured.client.post('/api/crm/staff',json={'login':'editor','password':'editor-password-123','role':'editor','project_ids':['p']})
    token=configured.client.post('/api/crm/login',json={'login':'editor','password':'editor-password-123'}).json()['token'];configured.client.headers['Authorization']='Bearer '+token
    assert configured.client.get(BASE).status_code==403 and add(configured).status_code==403

@pytest.mark.parametrize('status,detail,expected',[(422,'keycloak_sub required until an existing learner can be resolved by email/voronka_profile_id','pending'),(422,'Invalid course binding','dead'),(403,'Forbidden','dead')])
def test_only_registration_gap_keeps_enrollment_retryable(configured,monkeypatch,status,detail,expected):
    import httpx
    monkeypatch.setenv('LMS_END_ENROLLMENT_URL','https://lms.example.test/enroll');monkeypatch.setenv('LMS_END_WEBHOOK_SECRET','test-webhook-secret')
    from app import integrations
    monkeypatch.setattr(integrations,'_url',lambda d:'https://lms.example.test/enroll')
    monkeypatch.setattr(integrations,'_secret',lambda d:'test-webhook-secret')
    with configured.db.begin() as db:
        row=IntegrationOutbox(id='registration-gap',destination=integrations.DEST_LMS,kind='enrollment.desired',event_id='test-gap',payload={},state='pending',attempts=0,created_at=now(),updated_at=now())
        db.add(row)
        with patch('app.integrations.httpx.Client') as cls:
            cls.return_value.__enter__.return_value.post.return_value=httpx.Response(status,json={'detail':detail})
            deliver_one(db,row)
        assert row.state==expected
        if expected=='pending':assert row.last_error=='learner_registration_required' and row.next_attempt_at>now()
