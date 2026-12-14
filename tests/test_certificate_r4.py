from uuid import uuid4
import copy,json
import pytest,httpx
from sqlalchemy import select,func
from test_crm import crm,contact  # noqa:F401
from test_operational import system  # noqa:F401
from test_course_certificates_r3 import published
from app.crm_models import IntegrationInbox,IntegrationOutbox,Order,Payment
from app.certificate_grades import format_grade
from fastapi import HTTPException


def test_grade_policy_scales_zero_and_missing_without_imaginary_results():
    policy={'source':'openolat_total','scale':10,'decimals':1,'rounding':'half_up'}
    value={'available':True,'completed':True,'source':'openolat_rest','source_revision':'snapshot-one','fetched_at':'2027-01-01T12:00:00Z','score_percent':0}
    assert format_grade(value,policy)[0]=='0.0 / 10'
    assert format_grade({**value,'score_percent':76.5},policy)[0]=='7.7 / 10'
    assert format_grade({**value,'score_percent':76.5},{**policy,'rounding':'down'})[0]=='7.6 / 10'
    for changed in [{'available':False},{'completed':False},{'score_percent':101},{'source':'invented'},{'score_percent':None},{'score_percent':'invalid'}]:
        with pytest.raises(HTTPException):format_grade({**value,**changed},policy)


def test_reissue_creates_new_immutable_document_and_keeps_old(crm,monkeypatch):
    pub=published(crm,monkeypatch);person=contact(crm,name='Анна Тестовая',email='anna@example.test')
    base='/api/crm/projects/p/courses/native-course/certificates'
    issued=crm.client.post(base+'/issue',json={'request_id':str(uuid4()),'publication_id':pub,'template_id':'participation','profile_ids':[person['id']],'grades':{person['id']:'0'},'confirm_completion':True}).json()['items'][0]['certificate_id']
    with crm.db() as db:old=copy.deepcopy(db.get(IntegrationInbox,issued).payload)
    body={'request_id':str(uuid4()),'publication_id':pub,'template_id':'participation','full_name':'Анна Исправленная','reason':'Исправление фамилии по обращению участника'}
    first=crm.client.post(base+'/'+issued+'/reissue',json=body);assert first.status_code==200,first.text
    result=first.json();new_id=result['certificate']['certificate_id'];assert new_id!=issued
    assert result['certificate']['grade']=='0'
    assert crm.client.post(base+'/'+issued+'/reissue',json=body).json()['certificate']['certificate_id']==new_id
    assert crm.client.post(base+'/'+issued+'/reissue',json={**body,'full_name':'Другое Имя'}).status_code==409
    with crm.db() as db:
        assert db.get(IntegrationInbox,issued).payload==old
        assert db.get(IntegrationInbox,new_id).payload['reissued_from']==issued
        assert db.scalar(select(func.count()).select_from(Order))==0
        assert db.scalar(select(func.count()).select_from(Payment))==0
        assert db.scalar(select(func.count()).select_from(IntegrationOutbox))==0
    candidates=crm.client.get('/api/crm/projects/p/courses/native-course/certificate-candidates').json()
    assert candidates['items'][0]['certificate_id']==new_id


def test_pdf_preview_has_no_award_or_delivery_side_effect(crm,monkeypatch):
    pub=published(crm,monkeypatch);person=contact(crm,name='Анна Оченьдлинная Тестовая',email='anna@example.test')
    monkeypatch.setenv('SOLO_PR_EVENTS_URL','https://site.example.test/api/integrations/events')
    monkeypatch.setenv('SOLO_PR_WEBHOOK_SECRET','preview-test-'+40*'x')
    original=httpx.Client
    def handle(request):
        assert request.url.path=='/api/integrations/certificates/preview'
        value=json.loads(request.content)
        assert value['certificate']['full_name']=='Анна Оченьдлинная Тестовая'
        assert value['certificate']['number']=='ПРЕДПРОСМОТР'
        assert 'email' not in value
        return httpx.Response(200,content=b'%PDF-1.7 synthetic preview',headers={'content-type':'application/pdf'})
    monkeypatch.setattr('app.crm_routers.certificate_preview.httpx.Client',lambda **kw:original(transport=httpx.MockTransport(handle)))
    result=crm.client.post('/api/crm/projects/p/courses/native-course/certificates/preview',json={'publication_id':pub,'template_id':'participation','profile_id':person['id']})
    assert result.status_code==200,result.text
    with crm.db() as db:
        assert db.scalar(select(func.count()).select_from(IntegrationInbox).where(IntegrationInbox.source=='certificates'))==0
        assert db.scalar(select(func.count()).select_from(IntegrationOutbox))==0


def test_result_refresh_checks_project_identity_and_uses_one_lms_request(crm,monkeypatch):
    published(crm,monkeypatch)
    from app.crm_routers import course_calendar
    from app.crm_models import OidcLink,Profile
    issuer='https://auth.example.invalid/realms/solo-pr'
    monkeypatch.setenv('ACCESS_ADMIN_ISSUER',issuer)
    person=contact(crm,name='Анна',email='refresh@example.test')
    subject=str(uuid4())
    with crm.db.begin() as db:db.add(OidcLink(id=str(uuid4()),issuer=issuer,subject=subject,person_id=db.get(Profile,person['id']).person_id,provisioning_status='linked'))
    calls=[]
    def bridge(admin,pid,cid,operation,payload):
        calls.append((pid,cid,operation,payload));return {'items':{subject:{'queued':True}}}
    monkeypatch.setattr(course_calendar,'bridge',bridge)
    response=crm.client.post('/api/crm/projects/p/courses/native-course/results/refresh',json={'profile_ids':[person['id'],person['id']]})
    assert response.status_code==200,response.text
    assert response.json()['queued']==1
    assert calls==[('p','native-course','academic_refresh_batch',{'subjects':[subject]})]


def test_course_links_are_project_scoped_and_lms_outage_is_visible(crm,monkeypatch):
    published(crm,monkeypatch)
    from app.crm_routers import course_calendar
    def bridge(*args):
        assert args[3]=='course_links'
        return {'title':'Учебный курс','active':True,'openolat_course_id':'101','openolat_group_id':'202'}
    monkeypatch.setattr(course_calendar,'bridge',bridge)
    url='/api/crm/projects/p/courses/native-course/links'
    response=crm.client.get(url);assert response.status_code==200,response.text
    assert response.json()['lms']['openolat_group_id']=='202'
    assert response.json()['services']==[]
    def unavailable(*args):raise HTTPException(503,'LMS временно недоступна')
    monkeypatch.setattr(course_calendar,'bridge',unavailable)
    response=crm.client.get(url);assert response.status_code==200
    assert response.json()['lms']=={'available':False,'reason':'LMS временно недоступна'}
    assert crm.client.get('/api/crm/projects/foreign/courses/native-course/links').status_code==404
