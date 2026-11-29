"""Payment-first enrollment and requested certificate policy. No real provider calls."""
import json,time
import pytest
from sqlalchemy import select
from fastapi import HTTPException
from test_crm import crm,contact,product,order
from test_operational import system
from app import course_launch as service,integrations,catalog
from app.crm_models import Payment,Order,Profile,AccessGrant,IntegrationOutbox,IntegrationInbox
from app.crm_service import balance
from app.integrations import sign_payload
from test_service_catalog import publication,acceptance,signed
pytest_plugins=('test_operational','test_crm')

def signed_certificate(crm,monkeypatch,**body):
    secret='certificate-fixture-secret';monkeypatch.setenv('SOLO_PR_WEBHOOK_SECRET',secret)
    raw=json.dumps({'email':'buyer@example.test','proof':'site_email_code',**body}).encode();ts=str(int(time.time()))
    return crm.client.post('/api/crm/integrations/certificates',content=raw,headers={'content-type':'application/json','x-solo-timestamp':ts,'x-solo-signature':sign_payload(secret,raw,ts)})

def setup_course(crm,paid=True,complete=True):
    person=contact(crm,email='buyer@example.test')
    item=product(crm,kind='course',config={'course_id':'course-A'})
    o=order(crm,person,item)
    with crm.db.begin() as db:
        row=db.get(Order,o['id']);row.academic_complete=complete
        service.ensure_certificate_grant(db,row)
        if paid:db.add(Payment(id='course-payment',order_id=row.id,provider='yookassa',external_id='provider-course-payment',amount_minor=row.total_minor))
    return o

def test_receipt_does_not_require_learner_account_and_is_idempotent(crm):
    o=setup_course(crm,complete=False)
    with crm.db.begin() as db:
        row=db.get(Order,o['id']);profile=db.get(Profile,row.profile_id)
        row.snapshot={**row.snapshot,'catalog':{'service':{'starts_at':'2026-12-01T12:00:00+03:00','onboarding_text':'Вход после оплаты: https://lms.solo-pr.ru/'}}}
        for _ in range(2):integrations.enqueue_deal_paid(db,payment_id='course-payment',order=row,profile=profile,financial=balance(db,row))
        events=list(db.scalars(select(IntegrationOutbox).where(IntegrationOutbox.kind=='payment.received')))
        assert len(events)==1
        assert events[0].payload['email']=='buyer@example.test'
        assert events[0].payload['course_start']=='2026-12-01T12:00:00+03:00'
        assert 'lms.solo-pr.ru' in events[0].payload['next_steps']

@pytest.mark.parametrize('provider,evidence',[('manual','bank'),('yookassa','sandbox'),('robokassa','тестовый платёж')])
def test_manual_or_test_payment_does_not_trigger_real_receipt(crm,provider,evidence):
    o=setup_course(crm)
    with crm.db.begin() as db:
        pay=db.get(Payment,'course-payment');pay.provider=provider;pay.evidence=evidence
        row=db.get(Order,o['id']);profile=db.get(Profile,row.profile_id)
        assert service.queue_payment_receipt(db,pay.id,row,profile,balance(db,row)) is None

def test_historical_payment_does_not_emit_new_mail_wave(crm):
    o=setup_course(crm)
    with crm.db.begin() as db:
        row=db.get(Order,o['id']);profile=db.get(Profile,row.profile_id)
        integrations.enqueue_event(db,destination='solo_pr',kind='deal.paid',event_id='deal.paid:course-payment',correlation_id=row.id,payload={})
        integrations.enqueue_deal_paid(db,payment_id='course-payment',order=row,profile=profile,financial=balance(db,row))
        assert not list(db.scalars(select(IntegrationOutbox).where(IntegrationOutbox.kind=='payment.received')))

@pytest.mark.parametrize('paid,complete',[(False,True),(True,False)])
def test_certificate_requires_both_financial_and_academic_right(crm,monkeypatch,paid,complete):
    setup_course(crm,paid=paid,complete=complete)
    assert signed_certificate(crm,monkeypatch,operation='list').json()['items']==[]
    result=signed_certificate(crm,monkeypatch,operation='issue',course_id='course-A',full_name='Иван Петров')
    assert result.status_code==403,result.text

def test_signed_certificate_same_person_repeat_and_delivery_history(crm,monkeypatch):
    setup_course(crm)
    assert crm.client.post('/api/crm/integrations/certificates',json={'operation':'list'}).status_code==401
    listed=signed_certificate(crm,monkeypatch,operation='list')
    assert listed.status_code==200 and listed.json()['items'][0]['course_id']=='course-A',listed.text
    issue=lambda **kw:signed_certificate(crm,monkeypatch,operation='issue',course_id='course-A',full_name='Иван Петров',**kw)
    first=issue();assert first.status_code==200,first.text
    assert issue().json()==first.json()
    assert issue(email='stranger@example.test').status_code==403
    changed=signed_certificate(crm,monkeypatch,operation='issue',course_id='course-A',full_name='Пётр Иванов')
    assert changed.status_code==409
    cid=first.json()['certificate_id']
    for _ in range(2):
        assert signed_certificate(crm,monkeypatch,operation='delivery',certificate_id=cid,delivery_key='mail-job-key',delivery_status='accepted').status_code==200
    assert signed_certificate(crm,monkeypatch,operation='delivery',email='stranger@example.test',certificate_id=cid,delivery_key='mail-job-key').status_code==404
    with crm.db() as db:
        assert len(list(db.scalars(select(IntegrationInbox).where(IntegrationInbox.source=='certificates'))))==1
    with crm.db.begin() as db:db.get(Order,db.scalar(select(IntegrationInbox).where(IntegrationInbox.id==cid)).correlation_id).academic_complete=False
    assert issue().status_code==403

def test_paid_catalog_course_has_grants_before_login_but_no_unpaid_access(crm,monkeypatch):
    monkeypatch.setenv('SERVICE_CATALOG_ENABLED','1')
    data={'name':'Курс после оплаты','kind':'course','description':'Программа курса','result':'Обучение','duration':'Декабрь 2026','unit':'курс','price_type':'fixed','price_minor':10000,'public':True,'vat_code':1,'receipt_mode':'provider','lms_course_id':'course-paid','site_course_id':'site-paid','payment_plan':[{'percent':100,'due_days':0,'label':'Оплата'}],'starts_at':'2026-12-01T12:00:00+03:00','onboarding_text':'Регистрация после покупки'}
    draft=crm.client.post('/api/crm/projects/p/catalog/drafts',json={'service':data});assert draft.status_code==200,draft.text
    rev=draft.json();pub=publication(crm,rev)
    result=signed(crm,monkeypatch,{'operation':'prepare','revision_id':rev['id'],'publication_id':pub['id'],'email':'new@example.test','request_key':'payment-before-account','acceptance':acceptance(rev,pub)})
    assert result.status_code==200,result.text
    with crm.db() as db:
        grants=list(db.scalars(select(AccessGrant).where(AccessGrant.order_id==result.json()['order_id'])))
        assert {g.capability for g in grants}=={'course.view','certificate.issue'}
        assert all(g.min_paid_percent==100 for g in grants)
        assert not list(db.scalars(select(IntegrationOutbox).where(IntegrationOutbox.kind.in_(['enrollment.desired','access.granted']))))


def test_completion_only_marks_identified_course_and_missing_marker_marks_none(crm):
    from app.crm_routers.integrations import CompletionBody,_apply_lms_learning_event
    first=setup_course(crm,complete=False)
    with crm.db() as db:pid=db.get(Order,first['id']).profile_id
    second=order(crm,person={'id':pid},item=product(crm,kind='course',config={'course_id':'course-B'}),request_key='second-course-order')
    missing=_apply_lms_learning_event(CompletionBody(event_id='missing-course-event',voronka_profile_id=pid,completed=True))
    assert missing['orders_updated']==[]
    result=_apply_lms_learning_event(CompletionBody(event_id='completed-course-A',voronka_profile_id=pid,resource='course-A',completed=True))
    assert result['orders_updated']==[first['id']]
    with crm.db() as db:
        assert db.get(Order,first['id']).academic_complete
        assert not db.get(Order,second['id']).academic_complete


def test_payment_delivery_wire_keeps_project_context_without_lms_confirmation(crm,monkeypatch):
    import httpx
    from unittest.mock import patch
    o=setup_course(crm,complete=False)
    monkeypatch.setattr(integrations,'_url',lambda destination:'https://signal.example.test/events')
    monkeypatch.setattr(integrations,'_secret',lambda destination:'fixture-secret')
    monkeypatch.setattr(integrations,'_confirm_enrollment',lambda *a:(_ for _ in ()).throw(AssertionError('Payment must not wait for LMS')))
    with crm.db.begin() as db:
        row=db.get(Order,o['id']);profile=db.get(Profile,row.profile_id)
        event=service.queue_payment_receipt(db,'course-payment',row,profile,balance(db,row))
        with patch('app.integrations.httpx.Client') as cls:
            cls.return_value.__enter__.return_value.post.return_value=httpx.Response(202,json={'status':'queued'})
            assert integrations.deliver_one(db,event)
            wire=json.loads(cls.return_value.__enter__.return_value.post.call_args.kwargs['content'])
        assert wire['project_id']=='p' and wire['order_id']==row.id
        assert wire['event_type']=='payment.received'
        assert wire['email']=='buyer@example.test'
        assert event.state=='sent'
