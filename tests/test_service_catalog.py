import hashlib,json,os,time
os.environ.setdefault('DATABASE_URL','sqlite://')
os.environ.setdefault('REDIS_URL','redis://localhost:6379/0')
import pytest
from sqlalchemy import select
from app import catalog
from app.db import now
from app.catalog_models import CatalogRevision,CatalogPublication,CatalogAcceptance,CatalogPaymentLink
from app.crm_models import Product,Order,Payment,Consent
from app.integrations import sign_payload
pytest_plugins=('test_operational','test_crm')

@pytest.fixture
def service(crm,monkeypatch):
    monkeypatch.setenv('SERVICE_CATALOG_ENABLED','1')
    data={'name':'Консультация','kind':'consultation','description':'Одна встреча 60 минут','result':'Письменные выводы','duration':'В течение 7 дней','unit':'встреча','price_type':'fixed','price_minor':10001,'public':True,
          'vat_code':1,'receipt_mode':'provider','payment_plan':[{'percent':30,'due_days':0,'label':'До начала'},{'percent':40,'due_days':3,'label':'Второй этап'},{'percent':30,'due_days':7,'label':'Завершение'}]}
    r=crm.client.post('/api/crm/projects/p/catalog/drafts',json={'service':data});assert r.status_code==200,r.text
    return r.json()

def seller():return {'name':'ИП Тестовый Исполнитель','inn':'123456789012','registration':'123456789012345','address':'Тестовый адрес, дом 1','email':'seller@example.test',
 'terms':'Условия оказания услуг, согласуемые до оплаты. '*10,'terms_version':'test-1','effective_at':now().isoformat(),'legal_reviewed':True}

def publication(crm,service):
    r=crm.client.post('/api/crm/projects/p/catalog/publications',json={'revision_ids':[service['id']],'seller':seller()});assert r.status_code==200,r.text
    with crm.db.begin() as db:catalog.acknowledge(db,r.json()['id'],r.json()['sha256'])
    return r.json()

def signed(crm,monkeypatch,body):
    secret='service-catalog-test-secret';monkeypatch.setenv('SOLO_PR_WEBHOOK_SECRET',secret)
    raw=json.dumps(body).encode();ts=str(int(time.time()))
    return crm.client.post('/api/crm/integrations/catalog/query',content=raw,headers={'content-type':'application/json','x-solo-timestamp':ts,'x-solo-signature':sign_payload(secret,raw,ts)})

def acceptance(service,pub):
    texts={'processing':'Отдельный текст согласия на обработку данных','marketing':'Необязательное согласие на рекламные сообщения'}
    return {'confirmed':True,'processing':True,'marketing':False,'email_verified':True,'accepted_at':now().isoformat(),'consent_version':'catalog-1',
       'publication_hash':pub['sha256'],'revision_hash':service['sha256'],**{k+'_text':v for k,v in texts.items()},**{k+'_hash':hashlib.sha256(v.encode()).hexdigest() for k,v in texts.items()}}

def test_integer_installments_and_draft_not_automatically_active(crm,service):
    parts=catalog.amounts(service['service']);assert [p['amount_minor'] for p in parts]==[3000,4000,3001]
    with crm.db() as db:assert db.get(Product,service['product_id']).active is False

def test_activation_requires_matching_ack_and_versions_are_immutable(crm,service):
    pub=publication(crm,service)
    with crm.db() as db:
        old=db.get(CatalogRevision,service['id']);assert old.payload['price_minor']==10001
        assert db.get(CatalogPublication,pub['id']).state=='active'
    r=crm.client.post('/api/crm/projects/p/catalog/drafts',json={'product_id':service['product_id'],'service':{**service['service'],'price_minor':20000}})
    assert r.status_code==200 and r.json()['version']==2
    with crm.db() as db:assert db.get(Product,service['product_id']).price_minor==10001
    assert crm.client.post('/api/crm/projects/secret/catalog/publications',json={'revision_ids':[service['id']],'seller':seller()}).status_code==422

def test_publication_missing_scope_or_tax_stays_draft(crm,service):
    r=crm.client.post('/api/crm/projects/p/catalog/drafts',json={'service':{**service['service'],'duration':''}})
    assert r.status_code==200
    p=crm.client.post('/api/crm/projects/p/catalog/publications',json={'revision_ids':[r.json()['id']],'seller':seller()})
    assert p.status_code==422

def test_two_buyers_get_two_orders_retries_keep_one_and_ads_optional(crm,service,monkeypatch):
    pub=publication(crm,service)
    called=[]
    async def checkout(Session,oid,key,**kw):called.append((oid,kw));return {'url':'https://yoomoney.ru/checkout/test','test':True}
    monkeypatch.setattr('app.yookassa.checkout',checkout)
    body={'expected_amount_minor':3000,'expected_part_index':0,'operation':'checkout','revision_id':service['id'],'publication_id':pub['id'],'email':'one@example.test','name':'First Buyer','request_key':'first-buyer-checkout','acceptance':acceptance(service,pub)}
    one=signed(crm,monkeypatch,body);assert one.status_code==200,one.text
    assert signed(crm,monkeypatch,body).json()['order_id']==one.json()['order_id']
    two=signed(crm,monkeypatch,{**body,'email':'two@example.test','request_key':'second-buyer-checkout'})
    assert two.status_code==200 and two.json()['order_id']!=one.json()['order_id']
    assert called[0][1]=={'amount_minor':3000,'part_index':0}
    with crm.db() as db:
        assert len(list(db.scalars(select(Order))))==2
        assert len(list(db.scalars(select(CatalogAcceptance))))==2
        assert not list(db.scalars(select(Payment)))
        assert {c.status for c in db.scalars(select(Consent).where(Consent.purpose=='marketing'))}=={'denied'}

def test_unverified_or_changed_terms_and_foreign_identity_fail(crm,service,monkeypatch):
    pub=publication(crm,service);a=acceptance(service,pub)
    body={'expected_amount_minor':3000,'expected_part_index':0,'operation':'checkout','revision_id':service['id'],'publication_id':pub['id'],'email':'one@example.test','request_key':'one-buyer-checkout','acceptance':a}
    for patch,status in [({'email_verified':False},422),({'publication_hash':'x'},409),({'processing_hash':'x'},422)]:
        r=signed(crm,monkeypatch,{**body,'acceptance':{**a,**patch}});assert r.status_code==status,r.text
    assert crm.client.post('/api/crm/integrations/catalog/query',json=body).status_code==401

@pytest.mark.parametrize('price_type,price,max_price',[('fixed',0,None),('free',1,None),('quote',1,None),('range',100,50)])
def test_invalid_money_modes(crm,service,price_type,price,max_price):
    r=crm.client.post('/api/crm/projects/p/catalog/drafts',json={'service':{**service['service'],'price_type':price_type,'price_minor':price,'max_price_minor':max_price}})
    assert r.status_code==422

def test_prepare_never_calls_provider_and_changed_consent_retained(crm,service,monkeypatch):
    pub=publication(crm,service)
    async def forbidden(*a,**kw):raise AssertionError('prepare must not call provider')
    monkeypatch.setattr('app.yookassa.checkout',forbidden)
    b={'operation':'prepare','revision_id':service['id'],'publication_id':pub['id'],'email':'one@example.test','request_key':'prepare-only-key','acceptance':acceptance(service,pub)}
    r=signed(crm,monkeypatch,b);assert r.status_code==200,r.text
    assert r.json()['due_amount_minor']==3000
    assert signed(crm,monkeypatch,{**b,'acceptance':{**b['acceptance'],'marketing':True}}).status_code==200
    with crm.db() as db:
        assert len(list(db.scalars(select(CatalogAcceptance))))==2
        assert len(list(db.scalars(select(Order))))==1
    mismatch=signed(crm,monkeypatch,{**b,'operation':'checkout','expected_amount_minor':999,'expected_part_index':0})
    assert mismatch.status_code==409

def test_personal_link_email_binding_expiry_and_paid_part(crm,service,monkeypatch):
    from test_crm import contact
    p=contact(crm,email='one@example.test');pub=publication(crm,service)
    r=crm.client.post('/api/crm/projects/p/catalog/links',json={'revision_id':service['id'],'publication_id':pub['id'],'profile_id':p['id']})
    assert r.status_code==200,r.text
    token=r.json()['url'].rsplit('/',1)[-1]
    b={'operation':'prepare','token':token,'email':'two@example.test','request_key':'link-buyer-key','acceptance':acceptance(service,pub)}
    assert signed(crm,monkeypatch,b).status_code==403
    r=signed(crm,monkeypatch,{**b,'email':'one@example.test'});assert r.status_code==200,r.text
    with crm.db.begin() as db:db.add(Payment(id='part-payment',order_id=r.json()['order_id'],provider='yookassa',external_id='original-part',amount_minor=3000))
    again=signed(crm,monkeypatch,{**b,'email':'one@example.test'});assert again.json()['paid'] is True
    assert again.json()['financial']['balance_minor']==7001
    assert crm.client.post('/api/crm/catalog/links/'+crm.client.get('/api/crm/projects/p/catalog').json()['links'][0]['id']+'/revoke').status_code==200
    assert signed(crm,monkeypatch,{**b,'email':'one@example.test'}).status_code==410

def test_individual_quote_freezes_agreement_not_public_minimum(crm,service,monkeypatch):
    from test_crm import contact
    p=contact(crm,email='one@example.test');pub=publication(crm,service)
    spec={**service['service'],'price_minor':20000,'public':False,'description':'Индивидуальные две встречи'}
    r=crm.client.post('/api/crm/projects/p/catalog/proposals',json={'revision_id':service['id'],'publication_id':pub['id'],'profile_id':p['id'],'agreed':spec,'reason':'По согласованному письму заказчика','request_key':'individual-agreement-1'})
    assert r.status_code==200,r.text
    link=crm.client.post('/api/crm/projects/p/catalog/links',json={'revision_id':service['id'],'publication_id':pub['id'],'order_id':r.json()['order_id']}).json()
    token=link['url'].rsplit('/',1)[-1];resolved=signed(crm,monkeypatch,{'operation':'link','token':token}).json()
    assert resolved['item']['service']['price_minor']==20000
    assert resolved['item']['sha256']==r.json()['revision_hash']
    assert 'one@example.test' not in json.dumps(resolved)
    with crm.db() as db:assert db.get(Product,service['product_id']).price_minor==10001

def test_free_enrollment_is_explicit_not_quote_and_uses_site_course_id(crm,service,monkeypatch):
    from app.crm_models import AccessGrant,IntegrationOutbox
    free=crm.client.post('/api/crm/projects/p/catalog/drafts',json={'service':{**service['service'],'price_type':'free','price_minor':0,'site_course_id':'site-program','lms_course_id':'lms-external-program'}}).json()
    pub=publication(crm,free)
    r=signed(crm,monkeypatch,{'operation':'prepare','revision_id':free['id'],'publication_id':pub['id'],'email':'free@example.test','request_key':'free-enrollment-key','acceptance':acceptance(free,pub)})
    assert r.status_code==200 and r.json()['paid'] is True,r.text
    with crm.db() as db:
        assert not list(db.scalars(select(Payment)))
        assert len(list(db.scalars(select(AccessGrant))))==1
        event=db.scalar(select(IntegrationOutbox).where(IntegrationOutbox.destination=='solo_pr',IntegrationOutbox.kind=='access.granted'))
        assert event.payload['course_id']=='site-program'

def test_catalog_additive_migration_roundtrip(crm):
    import importlib.util
    from pathlib import Path
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import inspect
    from app.catalog_models import CatalogAction
    spec=importlib.util.spec_from_file_location('catalog_migration',Path(__file__).resolve().parents[1]/'migrations/versions/0017_service_catalog.py')
    mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
    with crm.db.kw['bind'].begin() as conn:
        for table in [CatalogAction.__table__,CatalogAcceptance.__table__,CatalogPaymentLink.__table__,CatalogPublication.__table__,CatalogRevision.__table__]:table.drop(conn)
        with Operations.context(MigrationContext.configure(conn)):
            mod.upgrade();assert 'crm_catalog_revisions' in inspect(conn).get_table_names()
            mod.downgrade();assert 'crm_catalog_revisions' not in inspect(conn).get_table_names()
            mod.upgrade()
    assert crm.client.get('/api/projects').status_code==200

def test_refund_is_verified_and_receipt_pending_is_separate(crm,service,monkeypatch):
    import asyncio
    from app import catalog_finance as finance
    from app.catalog_models import CatalogAction
    pub=publication(crm,service)
    r=signed(crm,monkeypatch,{'operation':'prepare','revision_id':service['id'],'publication_id':pub['id'],'email':'refund@example.test','request_key':'refund-order-key','acceptance':acceptance(service,pub)})
    oid=r.json()['order_id']
    with crm.db.begin() as db:db.add(Payment(id='original-payment',order_id=oid,provider='yookassa',external_id='yk-live-payment',amount_minor=10001))
    state={'test':False,'receipt_registration':'pending','amount':'30.00'}
    monkeypatch.setattr(finance,'credentials',lambda:('fixture-shop','fixture-secret'))
    async def verified(id):return {'id':id,'test':state['test'],'paid':True,'status':'succeeded'}
    async def provider(*a,**kw):return {'id':'refund-1','payment_id':'yk-live-payment','status':'succeeded','amount':{'value':state['amount'],'currency':'RUB'},'receipt_registration':state['receipt_registration']}
    monkeypatch.setattr(finance,'verified_payment',verified);monkeypatch.setattr(finance,'provider_request',provider)
    state['test']=True
    from fastapi import HTTPException
    with pytest.raises(HTTPException):asyncio.run(finance.receive_refund(crm.db,'refund-1'))
    state['test']=False
    assert asyncio.run(finance.receive_refund(crm.db,'refund-1'))['verified_refund']
    assert asyncio.run(finance.receive_refund(crm.db,'refund-1'))['duplicate']
    with crm.db() as db:
        assert len(list(db.scalars(select(Payment).where(Payment.kind=='refund'))))==1
        receipt=db.scalar(select(CatalogAction).where(CatalogAction.kind=='refund_receipt'));rid=receipt.id;assert receipt.state=='pending'
    state['receipt_registration']='succeeded';asyncio.run(finance.refresh(crm.db,rid))
    with crm.db() as db:assert db.get(CatalogAction,rid).state=='succeeded'

def test_foreign_project_and_non_owner_cannot_edit(crm,service):
    assert crm.client.post('/api/crm/staff',json={'login':'limited','password':'limited-password-12','project_ids':['secret']}).status_code==200
    r=crm.client.post('/api/crm/login',json={'login':'limited','password':'limited-password-12'})
    crm.client.headers['Authorization']='Bearer '+r.json()['token']
    assert crm.client.get('/api/crm/projects/p/catalog').status_code==404
    assert crm.client.post('/api/crm/projects/secret/catalog/drafts',json={'service':service['service']}).status_code==403

def test_concurrent_prepare_keeps_one_order_on_postgres(crm,service,monkeypatch):
    if crm.db.kw['bind'].dialect.name!='postgresql':pytest.skip('Requires PostgreSQL row locks')
    from concurrent.futures import ThreadPoolExecutor
    pub=publication(crm,service)
    body={'operation':'prepare','revision_id':service['id'],'publication_id':pub['id'],'email':'parallel@example.test','request_key':'parallel-catalog-key','acceptance':acceptance(service,pub)}
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(lambda i:signed(crm,monkeypatch,body),range(2)))
    assert all(r.status_code==200 for r in results)
    assert results[0].json()['order_id']==results[1].json()['order_id']
    with crm.db() as db:assert len(list(db.scalars(select(Order))))==1

def test_closing_receipt_is_explicit_and_not_success_until_verified(crm,service,monkeypatch):
    from app import catalog_finance as finance
    pub=publication(crm,service)
    r=signed(crm,monkeypatch,{'operation':'prepare','revision_id':service['id'],'publication_id':pub['id'],'email':'fulfilled@example.test','request_key':'fulfilled-order-key','acceptance':acceptance(service,pub)})
    oid=r.json()['order_id']
    with crm.db.begin() as db:db.add(Payment(id='fulfilled-payment',order_id=oid,provider='yookassa',external_id='fulfilled-live-payment',amount_minor=10001))
    requests=[];state={'value':'pending'}
    monkeypatch.setenv('YOOKASSA_ENABLED','1');monkeypatch.setattr(finance,'credentials',lambda:('fixture-shop','fixture-key'))
    async def verified(id):return {'id':id,'test':False,'paid':True,'status':'succeeded'}
    async def provider(method,path,**kw):
        requests.append((method,path,kw));return {'id':'receipt-1','payment_id':'fulfilled-live-payment','type':'payment','status':state['value']}
    monkeypatch.setattr(finance,'verified_payment',verified);monkeypatch.setattr(finance,'provider_request',provider)
    a=crm.client.post('/api/crm/catalog/orders/'+oid+'/actions',json={'kind':'fulfill','request_key':'fulfill-action-key','reason':'Услуга оказана полностью, результат передан заказчику'})
    assert a.status_code==200 and not requests,a.text
    aid=a.json()['id'];r=crm.client.post('/api/crm/catalog/actions/'+aid+'/execute');assert r.status_code==200 and r.json()['state']=='pending',r.text
    assert requests[0][2]['payload']['items'][0]['payment_mode']=='full_payment'
    assert requests[0][2]['payload']['settlements'][0]['type']=='prepayment'
    state['value']='succeeded';assert crm.client.post('/api/crm/catalog/actions/'+aid+'/refresh').json()['state']=='succeeded'
    again=crm.client.post('/api/crm/catalog/orders/'+oid+'/actions',json={'kind':'fulfill','request_key':'fulfill-action-key','reason':'Тот же запрос после таймаута'})
    assert again.json()['id']==aid

def test_shared_link_campaign_export_and_legacy_quote_guard(crm,service,monkeypatch):
    pub=publication(crm,service)
    link=crm.client.post('/api/crm/projects/p/catalog/links',json={'revision_id':service['id'],'publication_id':pub['id'],'campaign_id':'=SUM(1,2)'}).json()
    r=signed(crm,monkeypatch,{'operation':'prepare','token':link['url'].rsplit('/',1)[-1],'email':'campaign@example.test','request_key':'campaign-order-key','acceptance':acceptance(service,pub)})
    assert r.status_code==200,r.text
    export=crm.client.get('/api/crm/projects/p/catalog/export');assert "'=SUM(1,2)" in export.text
    secret='service-catalog-test-secret';ts=str(int(time.time()));body=json.dumps({'project_id':'p','product_id':service['product_id'],'email':'campaign@example.test','request_key':'legacy-new-order'}).encode()
    response=crm.client.post('/api/crm/integrations/commerce/quote',content=body,headers={'content-type':'application/json','x-solo-timestamp':ts,'x-solo-signature':sign_payload(secret,body,ts)})
    assert response.status_code==409,response.text

def test_signal_catalog_real_signature_scope_allowlist_and_replay(crm,service,monkeypatch):
    from uuid import uuid4
    pub=publication(crm,service);secret='fixture-signal-catalog'
    monkeypatch.setenv('SIGNAL_M2M_SECRET',secret);monkeypatch.setenv('SIGNAL_M2M_SCOPES','catalog:read,catalog:link');monkeypatch.setenv('SIGNAL_M2M_PROJECT_ALLOWLIST','p')
    def headers(raw=b'',scope='catalog:read'):
        ts=str(int(time.time()));return {'content-type':'application/json','x-signal-timestamp':ts,'x-signal-signature':sign_payload(secret,raw,ts),'x-signal-jti':uuid4().hex,'x-signal-service':'signal','x-signal-scopes':scope}
    h=headers();r=crm.client.get('/api/crm/m2m/projects/p/catalog',headers=h);assert r.status_code==200,r.text
    assert r.json()['publication']['publication_id']==pub['id']
    assert crm.client.get('/api/crm/m2m/projects/p/catalog',headers=h).status_code==409
    assert crm.client.get('/api/crm/m2m/projects/secret/catalog',headers=headers()).status_code==403
    body=json.dumps({'revision_id':service['id'],'publication_id':pub['id'],'days':7}).encode()
    r=crm.client.post('/api/crm/m2m/projects/p/catalog/links',content=body,headers=headers(body,'catalog:link'));assert r.status_code==200,r.text
    assert r.json()['url'].startswith('https://solo-pr.ru/pay/')
