import os
os.environ.setdefault('DATABASE_URL','sqlite://');os.environ.setdefault('REDIS_URL','redis://localhost:6379/0')
from datetime import timedelta
from sqlalchemy import select,func
from unittest.mock import patch
import pytest
from test_crm import crm,contact
from test_operational import system
from app import runtime,inbox_service as svc,worker,person_graph
from app.db import now,Identity,Contact,Connection,Admin,Event,Outbox,Project,Run,Version,Funnel
from app.crm_models import Person,Profile,Interaction,Communication
from app.inbox_models import WorkTicket,TicketMessage,TicketRead,TicketCommand

@pytest.fixture
def enabled(crm,monkeypatch):monkeypatch.setenv('INBOX_BOARD_ENABLED','1');return crm

def conversation(crm,name='Анна',project='p',connection='tg',number=1,count=1):
    p=crm.client.post('/api/crm/projects/'+project+'/contacts',json={'name':name,'email':f'person-{number}@example.test'}).json()
    with crm.db.begin() as db:
        i=Identity(id='identity-'+str(number),contact_id=p['contact_id'],connection_id=connection,external_user_id=str(number),chat_id=str(number),name=name);db.add(i);db.flush()
        for n in range(count):runtime.event(db,'message.received',connection,p['contact_id'],text='Сообщение '+str(n))
    return p

def query(crm,**kw):
    r=crm.client.post('/api/crm/inbox-board/query',json={'period':'all',**kw});assert r.status_code==200,r.text;return r.json()
def rows(board):return [t for c in board['columns'] for t in c['items']]

def test_one_hundred_messages_are_one_ticket_one_person(enabled):
    conversation(enabled,count=100)
    b=query(enabled)
    assert b['summary']['tickets']==1 and b['summary']['clients']==1 and b['summary']['messages']==100
    assert rows(b)[0]['message_count']==100
    with enabled.db.begin() as db:
        assert svc.sync(db)==0
        assert db.scalar(select(func.count()).select_from(TicketMessage))==100
    d=enabled.client.get('/api/crm/inbox-board/tickets/'+rows(b)[0]['id']).json()
    assert len(d['messages'])==50 and d['more']
    before=d['messages'][0]['sequence'];older=enabled.client.get('/api/crm/inbox-board/tickets/'+d['ticket']['id']+'?before='+str(before)).json()
    assert len(older['messages'])==50
    assert set(m['id'] for m in d['messages']).isdisjoint(m['id'] for m in older['messages'])

def test_types_project_clients_filters_and_unassigned(enabled):
    a=conversation(enabled,number=1);b=conversation(enabled,number=2,name='Илья');conversation(enabled,number=3,name='Секретный клиент',project='secret',connection='other')
    with enabled.db.begin() as db:
        p=db.get(Profile,a['id'])
        person_graph.record_interaction(db,person_id=p.person_id,project_id='p',kind='diagnostic.completed',direction='system',payload={'diagnostic_id':'diagnostic-1','summary':{'effort':10}})
        c=Contact(id='loose-contact');db.add(c);db.flush();db.add(Identity(id='loose-identity',contact_id=c.id,connection_id='loose',external_user_id='8',chat_id='8',name='Без проекта')) if db.get(Connection,'loose') else None
        db.add(Connection(id='no-project',name='Без проекта',platform='telegram',token_env='TOKEN',secret_env='SECRET',config={}))
        db.flush();db.add(Identity(id='unassigned-id',contact_id=c.id,connection_id='no-project',external_user_id='99',chat_id='99',name='Без проекта'));db.flush();runtime.event(db,'message.received','no-project',c.id,text='Здравствуйте')
    project=query(enabled,project_id='p');assert project['summary']['tickets']==3 and project['summary']['clients']==2
    assert query(enabled,project_id='p',technical=False)['summary']['tickets']==2
    assert query(enabled,project_id='p',communication=False)['summary']['technical_events']==1
    assert query(enabled,project_id='p',client_mode='one',person_ids=[a['person_id']])['summary']['clients']==1
    assert query(enabled,project_id='p',client_mode='selected',person_ids=[a['person_id'],b['person_id']])['summary']['tickets']==3
    assert query(enabled,client_mode='unassigned')['summary']['clients']==1
    assert enabled.client.post('/api/crm/inbox-board/query',json={'project_id':'p','client_mode':'one','person_ids':[a['person_id'],b['person_id']]}).status_code==422
    assert enabled.client.get('/api/crm/inbox-board/clients',params={'project_id':'p','q':'Анна'}).json()['total']==1

def test_foreign_project_manager_and_unassigned_never_leak(enabled):
    p=conversation(enabled);conversation(enabled,number=2,project='secret',connection='other')
    assert enabled.client.post('/api/crm/staff',json={'login':'limited','password':'limited-password-12','role':'editor','project_ids':['secret']}).status_code==200
    token=enabled.client.post('/api/crm/login',json={'login':'limited','password':'limited-password-12'}).json()['token'];enabled.client.headers['Authorization']='Bearer '+token
    b=query(enabled);assert b['summary']['clients']==1 and all(t['project_id']=='secret' for t in rows(b))
    assert enabled.client.post('/api/crm/inbox-board/query',json={'project_id':'p'}).status_code==404
    assert enabled.client.post('/api/crm/inbox-board/query',json={'client_mode':'unassigned'}).status_code==403
    assert enabled.client.get('/api/crm/inbox-board/clients?project_id=p').status_code==404
    assert enabled.client.post('/api/crm/inbox-board/query',json={'client_mode':'one','person_ids':[p['person_id']]}).status_code==404

def test_read_state_is_per_operator_and_never_marks_future_messages(enabled):
    conversation(enabled,count=2);t=rows(query(enabled))[0];assert t['unread']==2
    assert enabled.client.post('/api/crm/inbox-board/tickets/'+t['id']+'/read',json={'sequence':t['message_seq']}).status_code==200
    assert rows(query(enabled))[0]['unread']==0
    assert enabled.client.post('/api/crm/inbox-board/tickets/'+t['id']+'/read',json={'sequence':999}).status_code==422
    with enabled.db.begin() as db:
        runtime.event(db,'message.received','tg',t['contact_id'],text='Новое после прочтения')
        admin=db.get(Admin,456);other=svc.serialize(db,db.get(WorkTicket,t['id']),admin);assert other['unread']==3
    assert rows(query(enabled))[0]['unread']==1

def test_reply_queued_once_pauses_automation_and_tracks_delivery(enabled):
    conversation(enabled);t=rows(query(enabled))[0]
    data={'kind':'reply','text':'Сервисный ответ','identity_id':t['identity_id'],'purpose':'service','request_key':'reply-key-0001'}
    r=enabled.client.post('/api/crm/inbox-board/tickets/'+t['id']+'/commands',json=data);assert r.status_code==200,r.text
    assert r.json()['status']=='pending'
    assert enabled.client.post('/api/crm/inbox-board/tickets/'+t['id']+'/commands',json=data).json()['outbox_id']==r.json()['outbox_id']
    with enabled.db() as db:assert db.scalar(select(func.count()).select_from(Outbox))==1
    with patch('app.worker.send',return_value='provider-accepted'):assert worker.outgoing()
    d=enabled.client.get('/api/crm/inbox-board/tickets/'+t['id']).json();assert d['messages'][-1]['delivery']=='sent'
    assert d['messages'][-1]['direction']=='outbound' and d['ticket']['state']=='waiting'
    with enabled.db.begin() as db:runtime.event(db,'message.received','tg',t['contact_id'],text='Новый вопрос')
    assert rows(query(enabled))[0]['state']=='reply'

def test_reply_checks_optout_again_at_send_time(enabled):
    p=conversation(enabled);t=rows(query(enabled))[0]
    with enabled.db.begin() as db:
        person=db.get(Person,p['person_id']);cp=person_graph.upsert_contact_point(db,person,channel='telegram',value='1',verified=True,connection_id='tg',identity_id=t['identity_id']);person_graph.set_consent(db,cp.id,purpose='marketing',status='granted',evidence='Explicit fixture opt-in');cpid=cp.id
    data={'kind':'reply','text':'Рекламное сообщение','identity_id':t['identity_id'],'purpose':'marketing','request_key':'marketing-reply-key'}
    r=enabled.client.post('/api/crm/inbox-board/tickets/'+t['id']+'/commands',json=data);assert r.status_code==200,r.text
    with enabled.db.begin() as db:person_graph.set_consent(db,cpid,purpose='marketing',status='revoked',evidence='Отписка до отправки')
    with patch('app.worker.send',side_effect=AssertionError('Revoked consent must prevent send')):assert worker.outgoing()
    with enabled.db() as db:assert db.get(Outbox,r.json()['outbox_id']).status=='cancelled'

def test_internal_note_is_not_client_message_and_custom_topic_is_separate(enabled):
    conversation(enabled);t=rows(query(enabled))[0]
    for body in [{'kind':'note','text':'Внутренняя заметка','request_key':'staff-note-0001'},{'kind':'new_topic','subject':'Отдельная тема','request_key':'new-topic-0001'}]:
        r=enabled.client.post('/api/crm/inbox-board/tickets/'+t['id']+'/commands',json=body);assert r.status_code==200,r.text
    b=query(enabled);assert b['summary']['tickets']==2 and b['summary']['clients']==1 and b['summary']['messages']==1

def test_period_filters_latest_activity_keeps_full_thread(enabled):
    conversation(enabled,count=2)
    with enabled.db.begin() as db:
        t=db.scalar(select(WorkTicket));t.created_at=t.last_activity_at=now()-timedelta(days=3)
        for m in db.scalars(select(TicketMessage)):m.occurred_at=now()-timedelta(days=3)
    assert query(enabled,period='day')['summary']['tickets']==0
    with enabled.db.begin() as db:runtime.event(db,'message.received','tg',t.contact_id,text='Сегодня')
    b=query(enabled,period='day');assert b['summary']['tickets']==1 and b['summary']['messages']==1 and rows(b)[0]['message_count']==3

def test_personal_preferences_and_team_configuration_are_independent(enabled):
    meta=enabled.client.get('/api/crm/inbox-board/meta').json();assert meta['configuration']['revision']==0
    r=enabled.client.put('/api/crm/inbox-board/preferences',json={'revision':0,'view':'compact','technical':False});assert r.status_code==200,r.text
    assert enabled.client.put('/api/crm/inbox-board/preferences',json={'revision':0,'view':'list'}).status_code==409
    c=meta['configuration']['value'];body={'revision':0,'columns':c['columns'],'colors':{'communication':'#a34b39','technical':'#8a9b80'},'reopen_on_inbound':True}
    assert enabled.client.put('/api/crm/inbox-board/configuration',json={**body,'colors':{'communication':'url(evil)','technical':'#8a9b80'}}).status_code==422
    assert enabled.client.put('/api/crm/inbox-board/configuration',json=body).status_code==200
    assert enabled.client.get('/api/crm/inbox-board/meta').json()['preferences']['value']['view']=='compact'

def test_feature_off_does_not_capture_or_send(crm,monkeypatch):
    monkeypatch.setenv('INBOX_BOARD_ENABLED','0');conversation(crm)
    assert crm.client.get('/api/crm/inbox-board/meta').json()['enabled'] is False
    assert crm.client.post('/api/crm/inbox-board/query',json={}).status_code==404
    with crm.db() as db:assert db.scalar(select(func.count()).select_from(WorkTicket))==0

def test_signal_lifecycle_uses_one_message_and_no_false_read(enabled):
    p=conversation(enabled)
    with enabled.db.begin() as db:
        c=Communication(id='email-communication',person_id=p['person_id'],project_id='p',direction='outbound',purpose='service',channel='email',status='queued',body_preview='Краткий текст письма');db.add(c);db.flush();svc.sync(db)
        c.status='accepted';svc.sync(db)
    b=query(enabled);assert b['summary']['messages']==2
    messages=[m for t in rows(b) for m in enabled.client.get('/api/crm/inbox-board/tickets/'+t['id']).json()['messages']]
    email=next(m for m in messages if m['source_type']=='communication');assert email['delivery']=='accepted' and email['payload']['preview_only'] is True

def test_manual_reply_pauses_live_automation_and_holds_queued_steps(enabled):
    from test_operational import make_funnel
    conversation(enabled);t=rows(query(enabled))[0]
    fid,entry=make_funnel(enabled,{'start':'q','nodes':{'q':{'type':'question','key':'reply','text':'Ответьте','next':'end'},'end':{'type':'finish'}}})
    with enabled.db.begin() as db:
        f=db.get(Funnel,fid);f.project_id='p'
        r=Run(id='live-run',identity_id=t['identity_id'],version_id=f.published_version_id,entry_token=entry,current='q',status='waiting',state={});db.add(r);db.flush()
        db.add(Outbox(id='automated-step',identity_id=t['identity_id'],connection_id='tg',run_id=r.id,chat_id='1',payload={'type':'text','text':'Автоматический шаг'},status='pending'))
    res=enabled.client.post('/api/crm/inbox-board/tickets/'+t['id']+'/commands',json={'kind':'reply','text':'Отвечает сотрудник','identity_id':t['identity_id'],'request_key':'manual-reply-hold'});assert res.status_code==200,res.text
    with enabled.db() as db:
        assert db.get(Run,'live-run').status=='paused'
        assert db.get(Outbox,'automated-step').status=='held'

def test_published_chain_requires_optin_and_can_be_stopped(enabled):
    from test_operational import make_funnel
    p=conversation(enabled);t=rows(query(enabled))[0]
    fid,_=make_funnel(enabled,{'start':'q','nodes':{'q':{'type':'question','key':'reply','text':'Первый шаг','next':'end'},'end':{'type':'finish'}}})
    with enabled.db.begin() as db:db.get(Funnel,fid).project_id='p'
    body={'kind':'start','funnel_id':fid,'identity_id':t['identity_id'],'request_key':'launch-chain-key'};url='/api/crm/inbox-board/tickets/'+t['id']+'/commands'
    assert enabled.client.post(url,json=body).status_code in (403,409,422)
    with enabled.db.begin() as db:
        cp=person_graph.upsert_contact_point(db,db.get(Person,p['person_id']),channel='telegram',value='1',verified=True,connection_id='tg',identity_id=t['identity_id']);person_graph.set_consent(db,cp.id,purpose='marketing',status='granted',evidence='Explicit test optin')
    response=enabled.client.post(url,json=body);assert response.status_code==200,response.text
    assert enabled.client.post(url,json=body).json()['run_id']==response.json()['run_id']
    assert enabled.client.post(url,json={**body,'request_key':'another-chain-key'}).status_code==409
    with enabled.db() as db:
        out=db.scalar(select(Outbox));assert out.payload['_inbox_ticket_id']==t['id'] and out.payload['_inbox_purpose']=='marketing'
    stop=enabled.client.post(url,json={'kind':'stop','run_id':response.json()['run_id'],'request_key':'stop-chain-key'});assert stop.status_code==200,stop.text
    with enabled.db() as db:assert db.scalar(select(Outbox)).status=='cancelled'

def test_legacy_inbound_without_identity_and_failed_delivery_are_visible(enabled):
    with enabled.db.begin() as db:
        db.add(Contact(id='legacy-contact'));db.flush();runtime.event(db,'message.received','tg','legacy-contact',text='Старое входящее')
    assert query(enabled)['summary']['messages']==1
    conversation(enabled,number=2)
    with enabled.db.begin() as db:
        i=db.get(Identity,'identity-2');out=runtime.queue(db,i,{'type':'text','text':'Не удалось отправить'});db.flush();oid=out.id
    query(enabled)
    with enabled.db.begin() as db:out=db.get(Outbox,oid);out.status='failed';out.error='Controlled test failure'
    b=query(enabled);assert b['summary']['technical_events']==1
    t=next(t for t in rows(b) if t['category']=='technical')
    r=enabled.client.post('/api/crm/inbox-board/tickets/'+t['id']+'/commands',json={'kind':'reply','text':'Нельзя отвечать от имени события','identity_id':'identity-2','request_key':'no-reply-to-system'});assert r.status_code==422

def test_manager_sees_assigned_people_only(enabled):
    a=conversation(enabled);conversation(enabled,number=2)
    r=enabled.client.post('/api/crm/staff',json={'login':'manager','password':'manager-password-123','role':'manager','project_ids':['p']});assert r.status_code==200,r.text
    token=enabled.client.post('/api/crm/login',json={'login':'manager','password':'manager-password-123'}).json()['token']
    from app.crm_models import Account
    with enabled.db.begin() as db:
        account=db.scalar(select(Account).where(Account.login=='manager'));db.get(Profile,a['id']).owner_id=account.admin_id
    enabled.client.headers['Authorization']='Bearer '+token
    b=query(enabled);assert b['summary']['clients']==1 and rows(b)[0]['person_id']==a['person_id']

def test_inbox_migration_roundtrip_preserves_contacts_and_source_events(enabled):
    import importlib.util
    from pathlib import Path
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import inspect
    from app.db import Base
    conversation(enabled)
    tables=[t for t in Base.metadata.sorted_tables if t.name.startswith('crm_inbox_')]
    spec=importlib.util.spec_from_file_location('inbox_migration',Path(__file__).resolve().parents[1]/'migrations/versions/0018_operator_inbox.py');mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
    engine=enabled.db.kw['bind']
    with engine.begin() as conn:
        before=conn.scalar(select(func.count()).select_from(Event));people=conn.scalar(select(func.count()).select_from(Person))
        Base.metadata.drop_all(conn,tables=list(reversed(tables)))
        with Operations.context(MigrationContext.configure(conn)):
            mod.upgrade();assert 'crm_inbox_tickets' in inspect(conn).get_table_names()
            mod.downgrade();assert 'crm_inbox_tickets' not in inspect(conn).get_table_names()
            mod.upgrade()
        assert conn.scalar(select(func.count()).select_from(Event))==before
        assert conn.scalar(select(func.count()).select_from(Person))==people
    assert query(enabled)['summary']['tickets']==1

def test_parallel_projection_has_one_ticket_and_unique_sequences(enabled):
    if enabled.db.kw['bind'].dialect.name!='postgresql':pytest.skip('Requires PostgreSQL row locks')
    from concurrent.futures import ThreadPoolExecutor
    p=conversation(enabled)
    def add(index):
        with enabled.db.begin() as db:
            return svc.append(db,person_id=p['person_id'],project_id='p',category='communication',topic='parallel-topic',subject='Параллельные сообщения',source_key='parallel:'+str(index),source_type='test',source_id=str(index),direction='inbound',channel='telegram',body='Сообщение '+str(index)).id
    with ThreadPoolExecutor(max_workers=4) as pool:ids=list(pool.map(add,[0,1,2,3,0,1]))
    assert len(set(ids))==1
    with enabled.db() as db:
        messages=list(db.scalars(select(TicketMessage).where(TicketMessage.ticket_id==ids[0]).order_by(TicketMessage.sequence)))
        assert len(messages)==4 and [m.sequence for m in messages]==[1,2,3,4]

def test_parallel_forced_thread_refreshes_cached_sequence(enabled):
    if enabled.db.kw['bind'].dialect.name!='postgresql':pytest.skip('Requires PostgreSQL row locks')
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    p=conversation(enabled);tid=rows(query(enabled))[0]['id'];barrier=Barrier(4)
    def add(index):
        with enabled.db.begin() as db:
            cached=db.get(WorkTicket,tid);barrier.wait(timeout=15)
            svc.append(db,person_id=p['person_id'],project_id='p',category='communication',topic=cached.topic,subject=cached.subject,source_key='forced:'+str(index),source_type='test',source_id=str(index),direction='outbound',channel='telegram',body='Ответ '+str(index),ticket=cached)
    with ThreadPoolExecutor(max_workers=4) as pool:list(pool.map(add,range(4)))
    with enabled.db() as db:
        messages=list(db.scalars(select(TicketMessage).where(TicketMessage.ticket_id==tid).order_by(TicketMessage.sequence)))
        assert [m.sequence for m in messages]==[1,2,3,4,5]
