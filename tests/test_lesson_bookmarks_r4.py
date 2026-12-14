from uuid import uuid4
from sqlalchemy import select
from test_crm import crm,contact,order,product  # noqa:F401
from test_operational import system  # noqa:F401
from test_learner_cabinet import cabinet,send,OTHER  # noqa:F401
from test_course_workspace_r3 import setup_course,content,BASE
from app.crm_models import AccessGrant,Order,IntegrationInbox


def test_playback_saved_across_sessions_is_private_and_never_grants_completion(cabinet,monkeypatch):
    metadata,_=setup_course(cabinet,monkeypatch);metadata['content_type']='video/mp4'
    assert cabinet.client.put(BASE,json={'expected_revision':0,'content':content()}).status_code==200
    assert cabinet.client.post(BASE+'/publish',json={'expected_revision':1}).status_code==200
    learner=contact(cabinet,name='Слушатель Тестовый',email='learner@example.test')
    purchase=order(cabinet,learner,product(cabinet,amount=0,kind='course',config={'course_id':'native-course','site_course_id':'public-course'}))
    with cabinet.db.begin() as db:db.add(AccessGrant(id=str(uuid4()),order_id=purchase['id'],resource='native-course',capability='course.view',min_paid_percent=100))
    assert send(cabinet,'claim_orders').status_code==200
    plan=send(cabinet,'course_materials',course_id='public-course').json()['items'][0]
    fields={'workspace_id':plan['workspace_id'],'publication_id':plan['publication_id'],'lesson_id':'one','asset_id':'lesson-file','position':42.5,'duration':600}
    assert send(cabinet,'lesson_bookmark',subject=OTHER,**fields).status_code==404
    for bad in ['42',True,-1,601]:assert send(cabinet,'lesson_bookmark',**{**fields,'position':bad}).status_code==422
    assert send(cabinet,'lesson_bookmark',**fields).status_code==200
    result=send(cabinet,'course_materials',course_id='public-course').json()['items'][0]
    assert result['lessons'][0]['resources'][0]['bookmark']['position']==42.5
    assert send(cabinet,'lesson_bookmark',**{**fields,'position':100}).status_code==200
    with cabinet.db() as db:
        assert len(list(db.scalars(select(IntegrationInbox).where(IntegrationInbox.source=='lesson-bookmark'))))==1
        assert db.get(Order,purchase['id']).academic_complete is False
    with cabinet.db.begin() as db:db.get(Order,purchase['id']).state='cancelled'
    assert send(cabinet,'lesson_bookmark',**fields).status_code==404
    assert send(cabinet,'course_materials',course_id='public-course').json()['items']==[]
