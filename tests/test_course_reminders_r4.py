from datetime import timedelta
from uuid import uuid4
import pytest
from sqlalchemy import select
from test_crm import crm, contact  # noqa:F401
from test_operational import system  # noqa:F401
from app.db import now,Identity,Outbox
from app.crm_models import Campaign
from app.crm_routers import course_reminders


@pytest.fixture
def session(crm,monkeypatch):
    start=(now()+timedelta(days=2)).replace(hour=16,minute=0,second=0,microsecond=0)
    row={'id':str(uuid4()),'course_id':'pr','title':'Лекция','starts_at':start.isoformat(),
        'ends_at':(start+timedelta(hours=1)).isoformat(),'timezone':'Europe/Moscow','provider':'none','revision':1,'state':'scheduled'}
    monkeypatch.setattr(course_reminders,'bridge',lambda *a,**kw:{'items':[row]})
    person=contact(crm,name='Анна')
    with crm.db.begin() as db:db.add(Identity(id=str(uuid4()),contact_id=person['contact_id'],connection_id='tg',external_user_id='9988',chat_id='9988',name='Анна'))
    return row,person


def plan(session,**patch):
    row,p=session
    return {'request_id':str(uuid4()),'session_id':row['id'],'revision':1,'connection_id':'tg','profile_ids':[p['id']],
        'steps':[{'kind':'two_hours','title':'Лекция','text':'Здравствуйте, {name}! Через 2 часа занятие.'}],**patch}


def test_time_is_relative_to_session_and_duplicate_plan_never_queues(crm,session):
    body=plan(session);url='/api/crm/projects/p/courses/pr/reminders'
    r=crm.client.post(url,json=body);assert r.status_code==200,r.text
    first=r.json();item=first['items'][0]
    assert first['launched'] is False
    assert item['scheduled_at'].startswith((__import__('datetime').datetime.fromisoformat(session[0]['starts_at'])-timedelta(hours=2)).isoformat())
    assert crm.client.post(url,json=body).json()==first
    second=crm.client.post(url,json={**body,'request_id':str(uuid4())});assert second.status_code==200
    assert second.json()['items'][0]['campaign_id']==item['campaign_id']
    with crm.db() as db:
        assert len(list(db.scalars(select(Campaign))))==1
        assert list(db.scalars(select(Outbox)))==[]
    changed={**body,'request_id':str(uuid4()),'steps':[{'kind':'two_hours','title':'Иное','text':'Другое сообщение'}]}
    assert crm.client.post(url,json=changed).status_code==409


def test_native_launch_guard_defers_on_failure_and_cancels_changed_session(crm,session,monkeypatch):
    from app import worker
    body=plan(session);r=crm.client.post('/api/crm/projects/p/courses/pr/reminders',json=body)
    cid=r.json()['items'][0]['campaign_id'];launched=crm.client.post('/api/crm/campaigns/'+cid+'/launch')
    assert launched.status_code==200,launched.text
    with crm.db.begin() as db:
        out=db.scalar(select(Outbox));assert out.payload['session_guard']['revision']==1
        out.due_at=now()-timedelta(seconds=1)
    def forbidden(*a,**kw):raise AssertionError('No real send during guard failure')
    monkeypatch.setattr(worker,'send',forbidden)
    monkeypatch.setattr(course_reminders,'check_guard',lambda *a:None)
    assert worker.outgoing()
    with crm.db.begin() as db:
        out=db.scalar(select(Outbox));assert out.status=='pending' and out.error=='session_verification_unavailable'
        out.due_at=now()-timedelta(seconds=1)
    monkeypatch.setattr(course_reminders,'check_guard',lambda *a:False)
    crm.cache.delete('send-rate:tg:9988')  # The second attempt represents the later scheduled retry.
    assert worker.outgoing()
    with crm.db() as db:assert db.scalar(select(Outbox)).status=='cancelled'


def test_rescheduled_or_canceled_session_does_not_prepare(crm,session):
    body=plan(session);session[0]['revision']=2
    assert crm.client.post('/api/crm/projects/p/courses/pr/reminders',json=body).status_code==409
    session[0]['revision']=1;session[0]['state']='canceled'
    assert crm.client.post('/api/crm/projects/p/courses/pr/reminders',json=body).status_code==409
