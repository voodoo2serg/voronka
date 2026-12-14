from uuid import uuid4
from sqlalchemy import select
from test_crm import crm,contact  # noqa:F401
from test_operational import system  # noqa:F401
from test_course_certificates_r3 import published
from app.db import Identity,Outbox
from app.crm_models import IntegrationInbox
from app import worker


def test_certificate_telegram_is_service_notification_deduped_and_revocation_checked(crm,monkeypatch):
    pub=published(crm,monkeypatch);person=contact(crm,name='Анна Тестовая',email='anna@example.test')
    with crm.db.begin() as db:db.add(Identity(id='personal',contact_id=person['contact_id'],connection_id='tg',external_user_id='901',chat_id='901',name='Анна'))
    base='/api/crm/projects/p/courses/native-course/certificates/issue'
    body={'request_id':str(uuid4()),'publication_id':pub,'template_id':'participation','profile_ids':[person['id']],'confirm_completion':True,'telegram_connection_id':'tg'}
    first=crm.client.post(base,json=body);assert first.status_code==200,first.text
    result=first.json()['items'][0];assert result['telegram_delivery']['state']=='pending'
    assert crm.client.post(base,json={**body,'request_id':str(uuid4())}).json()['items'][0]['telegram_delivery']['duplicate'] is True
    with crm.db() as db:
        deliveries=list(db.scalars(select(Outbox)));assert len(deliveries)==1
        assert deliveries[0].chat_id=='901'
        assert 'https://solo-pr.ru/account' in deliveries[0].payload['text']
        assert 'anna@example.test' not in deliveries[0].payload['text']
    with crm.db.begin() as db:db.get(IntegrationInbox,result['certificate_id']).state='revoked'
    def forbidden(*args):raise AssertionError('Revoked certificate must not be sent')
    monkeypatch.setattr(worker,'send',forbidden)
    assert worker.outgoing() is True
    with crm.db() as db:assert db.scalar(select(Outbox)).status=='cancelled'


def test_group_is_never_used_for_personal_certificate(crm,monkeypatch):
    pub=published(crm,monkeypatch);person=contact(crm,name='Анна Тестовая',email='anna@example.test')
    with crm.db.begin() as db:db.add(Identity(id='group',contact_id=person['contact_id'],connection_id='tg',external_user_id='901',chat_id='-100901',name='Анна'))
    result=crm.client.post('/api/crm/projects/p/courses/native-course/certificates/issue',json={'request_id':str(uuid4()),'publication_id':pub,'template_id':'participation','profile_ids':[person['id']],'confirm_completion':True,'telegram_connection_id':'tg'})
    assert result.status_code==200,result.text
    item=result.json()['items'][0];assert item['state']=='issued' and item['delivery_error']
    with crm.db() as db:assert not list(db.scalars(select(Outbox)))
