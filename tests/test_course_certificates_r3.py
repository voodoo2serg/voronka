from uuid import uuid4
from sqlalchemy import select,func
from test_crm import crm,contact,order,product  # noqa:F401
from test_learner_cabinet import cabinet,send,OTHER  # noqa:F401
from test_operational import system  # noqa:F401
from test_course_workspace_r3 import setup_course,content,BASE
from app.crm_models import Order,Payment,AccessGrant,IntegrationInbox,IntegrationOutbox
from app.integrations import sign_payload
from app.db import now
import json
import httpx


def published(crm,monkeypatch):
    setup_course(crm,monkeypatch)
    body=content();body['templates']=[{'id':'participation','name':'Участие','headline':'СЕРТИФИКАТ','course_title':'Практикум','hours':8,'background':None}]
    assert crm.client.put(BASE,json={'expected_revision':0,'content':body}).status_code==200
    response=crm.client.post(BASE+'/publish',json={'expected_revision':1})
    assert response.status_code==200,response.text
    return response.json()['published']['id']


def test_manual_issue_requires_confirmation_is_idempotent_and_does_not_invent_finance(crm,monkeypatch):
    publication=published(crm,monkeypatch)
    person=contact(crm,name='Анна Тестовая',email='anna@example.test')
    endpoint='/api/crm/projects/p/courses/native-course/certificates/issue'
    body={'request_id':str(uuid4()),'publication_id':publication,'template_id':'participation','profile_ids':[person['id']],'send_email':True}
    response=crm.client.post(endpoint,json=body);assert response.status_code==200,response.text
    assert response.json()['not_issued']==1
    body.update(request_id=str(uuid4()),confirm_completion=True)
    response=crm.client.post(endpoint,json=body);assert response.status_code==200,response.text
    result=response.json();assert result['issued']==1 and result['sent'] is False
    assert result['items'][0]['delivery_state']=='queued'
    assert crm.client.post(endpoint,json=body).json()==result
    body['request_id']=str(uuid4())
    assert crm.client.post(endpoint,json=body).json()['items'][0]['duplicate'] is True
    with crm.db() as db:
        for model in [Order,Payment,AccessGrant]:assert db.scalar(select(func.count()).select_from(model))==0
        cert=db.scalar(select(IntegrationInbox).where(IntegrationInbox.source=='certificates'))
        assert cert.payload['completion_basis']=='staff_confirmation' and cert.payload['template_snapshot']['definition']['hours']==8
        queue=list(db.scalars(select(IntegrationOutbox).where(IntegrationOutbox.kind=='certificate.delivery_requested')))
        assert len(queue)==1 and queue[0].payload['certificate']['template']['hours']=='8'
    body.update(request_id=str(uuid4()),full_names={person['id']:'Другое Имя'})
    assert crm.client.post(endpoint,json=body).json()['not_issued']==1
    assert crm.client.post(endpoint.replace('/p/','/secret/'),json=body).status_code==404


def test_batch_rejects_reused_request_for_changed_selection_and_foreign_template(crm,monkeypatch):
    publication=published(crm,monkeypatch);person=contact(crm,name='Анна Тестовая')
    endpoint='/api/crm/projects/p/courses/native-course/certificates/issue'
    body={'request_id':str(uuid4()),'publication_id':publication,'template_id':'participation','profile_ids':[person['id']],'confirm_completion':True}
    assert crm.client.post(endpoint,json=body).json()['issued']==1
    body['send_email']=True
    assert crm.client.post(endpoint,json=body).status_code==409
    body.update(request_id=str(uuid4()),template_id='foreign')
    assert crm.client.post(endpoint,json=body).status_code==404


def test_verified_recipient_download_and_worker_receipt_have_distinct_authority(crm,monkeypatch):
    publication=published(crm,monkeypatch);person=contact(crm,name='Анна Тестовая',email='anna@example.test')
    endpoint='/api/crm/projects/p/courses/native-course/certificates/issue'
    issued=crm.client.post(endpoint,json={'request_id':str(uuid4()),'publication_id':publication,'template_id':'participation','profile_ids':[person['id']],'confirm_completion':True}).json()['items'][0]['certificate_id']
    secret='synthetic-receipt-test-'+'x'*40;monkeypatch.setenv('SOLO_PR_WEBHOOK_SECRET',secret)
    def request(body):
        raw=json.dumps(body,separators=(',',':')).encode();ts=str(int(now().timestamp()))
        return crm.client.post('/api/crm/integrations/certificates',content=raw,headers={'x-solo-timestamp':ts,'x-solo-signature':'sha256='+sign_payload(secret,raw,ts)})
    body={'operation':'get','certificate_id':issued,'email':'anna@example.test','proof':'site_email_code'}
    certificate=request(body);assert certificate.status_code==200,certificate.text
    assert request({**body,'email':'foreign@example.test'}).status_code==404
    assert request({**body,'proof':'site_delivery_worker'}).status_code==403
    from app.course_workspace import digest
    delivery={**body,'operation':'delivery','proof':'site_delivery_worker','delivery_key':'synthetic-job','delivery_status':'accepted','certificate_sha256':digest(certificate.json())}
    assert request({**delivery,'certificate_sha256':'0'*64}).status_code==409
    assert request(delivery).status_code==200
    assert request(delivery).status_code==200
    with crm.db() as db:
        from app.crm_models import Interaction
        receipts=list(db.scalars(select(Interaction).where(Interaction.kind=='certificate.delivery')))
        assert len(receipts)==1 and receipts[0].payload['status']=='accepted'


def test_cabinet_lists_only_owned_certificates_and_hides_revoked(cabinet,monkeypatch):
    publication=published(cabinet,monkeypatch);person=contact(cabinet,name='Анна Тестовая',email='learner@example.test')
    order(cabinet,person,product(cabinet,amount=0))
    response=cabinet.client.post('/api/crm/projects/p/courses/native-course/certificates/issue',json={'request_id':str(uuid4()),'publication_id':publication,'template_id':'participation','profile_ids':[person['id']],'confirm_completion':True})
    assert response.status_code==200,response.text
    ident=response.json()['items'][0]['certificate_id']
    assert send(cabinet,'certificates').json()['items']==[]
    assert send(cabinet,'claim_orders').status_code==200
    assert send(cabinet,'certificates').json()['items'][0]['certificate_id']==ident
    assert send(cabinet,'certificate',certificate_id=ident).json()['certificate']['certificate_id']==ident
    assert send(cabinet,'certificate',subject=OTHER,certificate_id=ident).status_code==404
    with cabinet.db.begin() as db:db.get(IntegrationInbox,ident).state='revoked'
    assert send(cabinet,'certificates').json()['items']==[]
    assert send(cabinet,'certificate',certificate_id=ident).status_code==404


def test_staff_download_rechecks_project_before_signed_pdf_render(crm,monkeypatch):
    publication=published(crm,monkeypatch);person=contact(crm,name='Анна Тестовая',email='anna@example.test')
    body={'request_id':str(uuid4()),'publication_id':publication,'template_id':'participation','profile_ids':[person['id']],'confirm_completion':True}
    ident=crm.client.post('/api/crm/projects/p/courses/native-course/certificates/issue',json=body).json()['items'][0]['certificate_id']
    secret='synthetic-render-key-'+'x'*40;monkeypatch.setenv('SOLO_PR_WEBHOOK_SECRET',secret);monkeypatch.setenv('SOLO_PR_EVENTS_URL','https://site.fixture.invalid/api/integrations/events')
    calls=[];original=httpx.Client
    def render(request):
        calls.append(request);assert str(request.url)=='https://site.fixture.invalid/api/integrations/certificates/render'
        assert request.headers['x-solo-signature']=='sha256='+sign_payload(secret,request.content,request.headers['x-solo-timestamp'])
        payload=json.loads(request.content);assert payload['certificate']['certificate_id']==ident and payload['email']=='anna@example.test'
        return httpx.Response(200,content=b'%PDF-fixture',headers={'content-type':'application/pdf'})
    monkeypatch.setattr('app.crm_routers.course_certificates.httpx.Client',lambda **kwargs:original(**kwargs,transport=httpx.MockTransport(render)))
    path='/api/crm/projects/p/courses/native-course/certificates/'+ident+'/pdf'
    assert crm.client.get(path.replace('/p/','/secret/')).status_code==404 and not calls
    response=crm.client.get(path);assert response.status_code==200,response.text
    assert response.content==b'%PDF-fixture' and response.headers['cache-control']=='private, no-store' and len(calls)==1
    with crm.db.begin() as db:db.get(IntegrationInbox,ident).state='revoked'
    assert crm.client.get(path).status_code==404 and len(calls)==1


def test_certificate_queue_requires_exact_acknowledgement(crm,monkeypatch):
    publication=published(crm,monkeypatch);person=contact(crm,name='Анна Тестовая',email='anna@example.test')
    body={'request_id':str(uuid4()),'publication_id':publication,'template_id':'participation','profile_ids':[person['id']],'confirm_completion':True,'send_email':True}
    assert crm.client.post('/api/crm/projects/p/courses/native-course/certificates/issue',json=body).json()['issued']==1
    monkeypatch.setenv('SOLO_PR_EVENTS_URL','https://site.fixture.invalid/api/integrations/events');monkeypatch.setenv('SOLO_PR_WEBHOOK_SECRET','synthetic-delivery-key-'+'x'*40)
    original=httpx.Client;ack=[]
    def deliver(request):
        assert str(request.url)=='https://site.fixture.invalid/api/integrations/certificates'
        payload=json.loads(request.content);assert payload['kind']==payload['type']=='certificate.delivery_requested' and payload['event_id']==payload['idempotency_key']
        return httpx.Response(200,json=ack)
    monkeypatch.setattr('app.integrations.httpx.Client',lambda **kwargs:original(**kwargs,transport=httpx.MockTransport(deliver)))
    from app import integrations
    with crm.db.begin() as db:
        queued=db.scalar(select(IntegrationOutbox).where(IntegrationOutbox.kind=='certificate.delivery_requested'))
        assert integrations.deliver_one(db,queued) is True
        assert queued.state=='pending' and queued.last_error=='certificate_ack_mismatch'
        ack={'certificate_id':queued.payload['certificate']['certificate_id'],'sha256':queued.payload['sha256'],'status':'queued'}
        assert integrations.deliver_one(db,queued) is True and queued.state=='sent'
