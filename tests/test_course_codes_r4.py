from uuid import uuid4
from datetime import timedelta
import pytest
from sqlalchemy import select,func
from test_crm import crm,contact,order,product  # noqa:F401
from test_operational import system  # noqa:F401
from test_learner_cabinet import cabinet,send,OTHER  # noqa:F401
from test_service_catalog import service,seller,publication  # noqa:F401
from app.db import now
from app.crm_models import Order,Payment,IntegrationInbox,AccessGrant,Promo
from app import secret_box,catalog
from app.db import Identity,Outbox
from app import worker
from app.db import Connection
from app.inbox_models import TicketMessage


def issue(cabinet,service,mode='course_access',**extra):
    pub=publication(cabinet,service)
    body={'request_id':str(uuid4()),'name':'Тестовая партия','mode':mode,'revision_id':service['id'],'publication_id':pub['id'],'expires_at':(now()+timedelta(days=7)).isoformat(),**extra}
    r=cabinet.client.post('/api/crm/projects/p/code-batches',json=body);assert r.status_code==200,r.text
    assert cabinet.client.post('/api/crm/projects/p/code-batches',json=body).json()==r.json()
    bid=r.json()['id'];values=cabinet.client.post('/api/crm/projects/p/code-batches/'+bid+'/export').json()
    return bid,values['items'],body


@pytest.fixture
def course(cabinet,service,monkeypatch):
    monkeypatch.setenv('CRM_SECRETS_FERNET_KEY',secret_box.derive_dev_key_from_seed('synthetic-r4-course-codes'))
    secret_box.reset_fernet_cache()
    response=cabinet.client.post('/api/crm/projects/p/catalog/drafts',json={'product_id':service['product_id'],'service':{**service['service'],'lms_course_id':'native-course','site_course_id':'public-course','kind':'course'}})
    assert response.status_code==200,response.text
    yield response.json()
    secret_box.reset_fernet_cache()


def test_unique_batch_retry_and_code_redeem_do_not_create_payment(cabinet,course):
    bid,items,body=issue(cabinet,course,count=2)
    assert len({v['code'] for v in items})==2
    assert 'SPR-' not in str(cabinet.client.get('/api/crm/projects/p/code-batches').json())
    changed=cabinet.client.post('/api/crm/projects/p/code-batches',json={**body,'count':3});assert changed.status_code==409
    first=send(cabinet,'redeem_code',text=items[0]['code']);assert first.status_code==200,first.text
    assert first.json()['enrollment']=='queued'
    second=send(cabinet,'redeem_code',text=items[0]['code']);assert second.status_code==200 and second.json()['duplicate'] is True
    assert send(cabinet,'redeem_code',subject=OTHER,email='other@example.test',text=items[0]['code']).status_code==409
    with cabinet.db() as db:
        orders=list(db.scalars(select(Order)));assert len(orders)==1 and orders[0].total_minor==0
        assert orders[0].snapshot['source']=='course_access_code' and not orders[0].academic_complete
        assert db.scalar(select(func.count()).select_from(Payment))==0
        assert db.scalar(select(func.count()).select_from(AccessGrant))==2
        stored=db.get(IntegrationInbox,items[0]['id']);assert items[0]['code'] not in str(stored.payload)
    assert send(cabinet).json()['courses'][0]['id']=='public-course'
    assert cabinet.client.post('/api/crm/projects/p/code-batches/'+bid+'/revoke').status_code==200
    assert send(cabinet,'redeem_code',text=items[1]['code']).status_code==409


def test_personal_code_expiry_and_foreign_recipient(cabinet,course):
    person=contact(cabinet,name='Слушатель Тестовый',email='learner@example.test')
    bid,items,_=issue(cabinet,course,profile_ids=[person['id']])
    assert send(cabinet,'redeem_code',subject=OTHER,email='other@example.test',text=items[0]['code']).status_code==403
    with cabinet.db.begin() as db:
        row=db.get(IntegrationInbox,bid);row.payload={**row.payload,'expires_at':(now()-timedelta(seconds=1)).isoformat()}
    assert send(cabinet,'redeem_code',text=items[0]['code']).status_code==409
    with cabinet.db() as db:assert db.scalar(select(func.count()).select_from(Order))==0


def test_discount_uses_native_promo_and_frozen_offer_not_free_access(cabinet,course):
    _,items,_=issue(cabinet,course,mode='discount',percent=20)
    result=send(cabinet,'redeem_code',text=items[0]['code']);assert result.status_code==200,result.text
    assert result.json()['amount_minor']==8001 and result.json()['url'].startswith('https://solo-pr.ru/pay/')
    with cabinet.db() as db:
        assert db.scalar(select(Promo)).reserved==1
        assert db.scalar(select(Order)).snapshot['catalog']['individual'] is True
        assert db.scalar(select(func.count()).select_from(AccessGrant))==0
        assert db.scalar(select(func.count()).select_from(Payment))==0


def test_code_delivery_preview_does_not_send_and_worker_decrypts_only_at_transport(cabinet,course,monkeypatch):
    person=contact(cabinet,name='Анна Слушатель',email='learner@example.test')
    with cabinet.db.begin() as db:db.add(Identity(id='private-code-chat',contact_id=person['contact_id'],connection_id='tg',external_user_id='901',chat_id='901',name='Анна'))
    bid,items,_=issue(cabinet,course,profile_ids=[person['id']])
    base='/api/crm/projects/p/code-batches/'+bid
    body={'connection_id':'tg','title':'Ваш доступ','text':'{name}, код: {code}'}
    preview=cabinet.client.post(base+'/delivery-preview',json=body);assert preview.status_code==200,preview.text
    assert preview.json()['items'][0]['eligible'] is True
    assert items[0]['code'] not in preview.text
    with cabinet.db() as db:assert db.scalar(select(func.count()).select_from(Outbox))==0
    sent=cabinet.client.post(base+'/send',json=body);assert sent.status_code==200,sent.text
    assert sent.json()['queued']==1
    assert cabinet.client.post(base+'/send',json=body).json()['items'][0]['outbox_id']==sent.json()['items'][0]['outbox_id']
    with cabinet.db() as db:
        out=db.scalar(select(Outbox));assert items[0]['code'] not in str(out.payload)
    calls=[]
    def transport(connection,chat,payload,rid):calls.append(payload);return 'code-message'
    monkeypatch.setattr(worker,'send',transport)
    assert worker.outgoing() is True
    assert calls[0]['text']=='Анна, код: '+items[0]['code']
    with cabinet.db() as db:assert db.scalar(select(Outbox)).status=='sent'


def test_expired_personal_discount_cannot_bypass_via_manual_order(cabinet,course):
    person=contact(cabinet,name='Слушатель Тестовый',email='learner@example.test')
    bid,items,_=issue(cabinet,course,mode='discount',profile_ids=[person['id']])
    other=contact(cabinet,name='Другой Слушатель',email='other@example.test')
    body={'profile_id':other['id'],'product_id':course['product_id'],'promo_code':items[0]['code'],'request_key':'wrong-recipient-code'}
    assert cabinet.client.post('/api/crm/projects/p/orders',json=body).status_code==403
    with cabinet.db.begin() as db:
        row=db.get(IntegrationInbox,bid);row.payload={**row.payload,'expires_at':(now()-timedelta(seconds=1)).isoformat()}
    assert cabinet.client.post('/api/crm/projects/p/orders',json={**body,'profile_id':person['id']}).status_code==409


def test_email_code_delivery_shows_queue_and_final_state_in_contact_history(cabinet,course,monkeypatch):
    person=contact(cabinet,name='Анна Слушатель',email='learner@example.test')
    with cabinet.db.begin() as db:db.add(Connection(id='course-smtp',name='Письма',platform='email',role='bot',project_id='p',token_env='NONE',secret_env='NONE',config={}))
    bid,items,_=issue(cabinet,course,profile_ids=[person['id']])
    response=cabinet.client.post('/api/crm/projects/p/code-batches/'+bid+'/send',json={'connection_id':'course-smtp','title':'Ваш доступ','text':'{name}, код {code}'})
    assert response.status_code==200 and response.json()['queued']==1,response.text
    with cabinet.db() as db:
        message=db.scalar(select(TicketMessage).where(TicketMessage.channel=='email'));assert message.delivery=='pending'
        assert items[0]['code'] not in message.body
    monkeypatch.setattr(worker,'send',lambda *args:'email-message-id')
    assert worker.outgoing() is True
    with cabinet.db() as db:assert db.scalar(select(TicketMessage).where(TicketMessage.channel=='email')).delivery=='sent'


def test_repeated_code_does_not_redirect_to_expired_link_or_cancelled_order(cabinet,course):
    _,items,_=issue(cabinet,course,mode='discount',percent=20)
    result=send(cabinet,'redeem_code',text=items[0]['code'])
    assert result.status_code==200,result.text
    assert send(cabinet,'redeem_code',text=items[0]['code']).json()['duplicate'] is True
    from app.catalog_models import CatalogPaymentLink
    with cabinet.db.begin() as db:
        link=db.scalar(select(CatalogPaymentLink).where(CatalogPaymentLink.order_id==result.json()['order_id']))
        link.expires_at=now()-timedelta(seconds=1)
    assert send(cabinet,'redeem_code',text=items[0]['code']).status_code==410
    with cabinet.db.begin() as db:db.get(Order,result.json()['order_id']).state='cancelled'
    assert send(cabinet,'redeem_code',text=items[0]['code']).status_code==409


def test_postgres_last_activation_is_atomic_for_two_learners(cabinet,course):
    with cabinet.db() as db:
        if db.bind.dialect.name!='postgresql':pytest.skip('Requires real PostgreSQL row locks')
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    _,items,_=issue(cabinet,course,count=1,max_uses=1)
    gate=Barrier(2)
    subjects=[str(uuid4()),str(uuid4())]
    def activate(index):
        gate.wait(timeout=10)
        return send(cabinet,'redeem_code',subject=subjects[index-1],email='parallel-'+str(index)+'@example.test',text=items[0]['code']).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:statuses=list(pool.map(activate,[1,2]))
    assert sorted(statuses)==[200,409]
    with cabinet.db() as db:
        assert db.scalar(select(func.count()).select_from(Order))==1
        assert db.scalar(select(func.count()).select_from(Payment))==0
        assert db.get(IntegrationInbox,items[0]['id']).payload['used']==1
