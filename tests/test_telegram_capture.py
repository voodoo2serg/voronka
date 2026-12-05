import os,time
os.environ.setdefault('DATABASE_URL','sqlite://')
os.environ.setdefault('REDIS_URL','redis://localhost:6379/0')
from urllib.parse import urlparse,parse_qs
from datetime import timedelta
from unittest.mock import patch
import pytest
from sqlalchemy import select,func
from test_crm import crm,contact
from test_operational import system,hook,make_funnel,graph
from app import worker
from app.db import Admin,Identity,Connection,Contact,Inbox,Outbox,now
from app.crm_models import Person,Profile,Consent,Activity
from app.inbox_models import WorkTicket,TicketMessage
from app.telegram_capture.models import Item,Binding,LinkChallenge,Bot,ProjectBot
from app.telegram_capture.worker import tick,media_tick

BASE='/api/crm/telegram-capture'


def deliver(crm,index,text='',origin=None,user=777,extra=None,callback=None,connection='tg',secret='hook-test'):
    message={'message_id':index,'date':int(time.time()),'chat':{'id':user,'type':'private'},'from':{'id':user,'first_name':'Operator'}}
    if text:message['text']=text
    if origin:message['forward_origin']=origin
    if extra:message.update(extra)
    payload={'update_id':index,'message':message}
    if callback:payload={'update_id':index,'callback_query':{'id':'callback-'+str(index),'from':{'id':user},'message':message,'data':callback}}
    return crm.client.post('/hooks/'+connection,json=payload,headers={'X-Telegram-Bot-Api-Secret-Token':secret})


def configure(crm,c='tg',projects=None,revision=0):
    r=crm.client.put(BASE+'/settings',json={'connection_id':c,'revision':revision,'enabled':True,'project_ids':projects or ['p']})
    assert r.status_code==200,r.text
    return r.json()


def link_staff(crm,index=1,user=777,c='tg',secret='hook-test'):
    r=crm.client.post(BASE+'/link',json={'connection_id':c});assert r.status_code==200,r.text
    start=parse_qs(urlparse(r.json()['url']).query)['start'][0]
    r=deliver(crm,index,'/start '+start,user=user,connection=c,secret=secret);assert r.status_code==200,r.text
    with crm.db() as db:
        b=db.scalar(select(Binding).where(Binding.connection_id==c,Binding.telegram_id==user));assert b and b.active
        return b.id,start


@pytest.fixture
def capture(crm,monkeypatch):
    monkeypatch.setenv('TELEGRAM_CAPTURE_ENABLED','1');monkeypatch.setenv('INBOX_BOARD_ENABLED','1')
    configure(crm);link_staff(crm)
    return crm


def origin(user=900,name='Анна',date=None):
    return {'type':'user','sender_user':{'id':user,'first_name':name},'date':date or int(time.time())}


def get_item(crm):
    with crm.db() as db:return db.scalar(select(Item).order_by(Item.received_at.desc()))


def action(crm,row,kind='assign',**kw):
    return crm.client.post(BASE+'/items/'+row.id+'/'+kind,json={'revision':row.revision,'request_key':'capture-action-001','project_id':'p',**kw})


def test_link_is_explicit_and_never_uses_staff_primary_key_as_telegram(capture):
    with capture.db() as db:
        b=db.scalar(select(Binding));assert b.staff_id==123 and b.telegram_id==777
        assert db.scalar(select(func.count()).select_from(Identity))==0
        assert db.scalar(select(func.count()).select_from(Contact))==0
        assert db.scalar(select(LinkChallenge)).used_at is not None


def test_new_known_author_forward_is_contact_without_registration_and_repeat_is_once(capture):
    for _ in range(2):assert deliver(capture,10,'Нужна консультация',origin()).status_code==200
    assert tick(capture.db)
    assert not tick(capture.db)
    with capture.db() as db:
        row=db.scalar(select(Item));assert row.state=='saved'
        assert db.scalar(select(func.count()).select_from(Person))==1
        assert db.scalar(select(func.count()).select_from(Identity))==0
        assert db.scalar(select(func.count()).select_from(Inbox))==0
        assert db.scalar(select(func.count()).select_from(Consent))==0
        msg=db.scalar(select(TicketMessage));assert msg.body=='Нужна консультация' and msg.delivery=='external_recorded'
        assert msg.payload['capture_id']==row.id
        assert db.scalar(select(WorkTicket)).state=='reply'
        assert db.scalar(select(Profile)).email==''


def test_forward_existing_identity_reuses_person(capture):
    p=contact(capture)
    with capture.db.begin() as db:db.add(Identity(id='real-dialog',contact_id=p['contact_id'],connection_id='tg',external_user_id='900',chat_id='900',name='Анна'))
    deliver(capture,10,'Здравствуйте',origin());assert tick(capture.db)
    assert get_item(capture).person_id==p['person_id']
    with capture.db() as db:assert db.scalar(select(func.count()).select_from(Person))==1


@pytest.mark.parametrize('kind',['hidden_user','channel','chat','copy'])
def test_ambiguous_source_is_pending_not_fake_person(capture,kind):
    o={'type':kind,'sender_user_name':'Анна','date':int(time.time())} if kind!='copy' else None
    if kind=='copy':deliver(capture,9,'/crm_new')
    deliver(capture,10,'Запрос',o);assert tick(capture.db)
    row=get_item(capture);assert row.state=='needs_assignment' and not row.person_id
    with capture.db() as db:assert not db.scalar(select(Person))
    r=action(capture,row,name='Клиент из переписки');assert r.status_code==200,r.text
    assert r.json()['state']=='saved'


def test_own_answer_requires_recipient_and_is_never_resent(capture):
    p=contact(capture);deliver(capture,10,'Я вам отвечаю',origin(user=777,name='Сотрудник'));tick(capture.db)
    row=get_item(capture);assert row.state=='needs_assignment' and row.direction=='outbound'
    assert action(capture,row,direction='outbound').status_code==422
    r=action(capture,row,person_id=p['person_id'],direction='outbound');assert r.status_code==200,r.text
    with capture.db() as db:
        assert db.scalar(select(TicketMessage)).direction=='outbound'
        assert not db.scalar(select(Outbox).where(Outbox.identity_id.is_not(None)))


def test_one_person_hundred_forwards_and_same_text_are_not_dropped(capture):
    for i in range(10,110):deliver(capture,i,'Тот же текст',origin())
    for _ in range(100):assert tick(capture.db)
    with capture.db() as db:
        assert db.scalar(select(func.count()).select_from(Person))==1
        assert db.scalar(select(func.count()).select_from(TicketMessage))==100
        assert db.scalar(select(func.count()).select_from(WorkTicket))==1


def test_one_bot_many_projects_and_project_many_bots_preserve_legacy(capture):
    configure(capture,projects=['p','secret'],revision=1);configure(capture,'other',projects=['p'])
    with capture.db() as db:
        assert db.get(Connection,'tg').project_id=='p'
        assert db.get(Connection,'other').project_id=='secret'
        assert len(list(db.scalars(select(ProjectBot).where(ProjectBot.connection_id=='tg'))))==2
        assert len(list(db.scalars(select(ProjectBot).where(ProjectBot.project_id=='p'))))==2
    b=capture.client.get(BASE+'/settings').json()['bindings'][0]
    assert capture.client.put(BASE+'/bindings/'+b['id']+'/preference',json={'project_id':'secret'}).status_code==200
    deliver(capture,10,'Другой проект',origin());tick(capture.db)
    assert get_item(capture).project_id=='secret'


def test_assignment_repeat_and_wrong_revision(capture):
    deliver(capture,10,'Запрос',{'type':'hidden_user','sender_user_name':'Имя'});tick(capture.db);row=get_item(capture)
    r=action(capture,row,name='Анна');assert r.status_code==200
    assert action(capture,row,name='Анна').json()==r.json()
    assert action(capture,row,name='Другой').status_code==409
    assert capture.client.post(BASE+'/items/'+row.id+'/assign',json={'revision':row.revision,'request_key':'another-key','project_id':'p','name':'Анна'}).status_code==409


def test_reassign_moves_original_without_duplicating_history(capture):
    deliver(capture,10,'Сохраняемый текст',origin());tick(capture.db);row=get_item(capture);old=row.person_id
    p=contact(capture,name='Другой человек');r=action(capture,row,person_id=p['person_id']);assert r.status_code==200,r.text
    with capture.db() as db:
        assert db.scalar(select(func.count()).select_from(TicketMessage))==1
        assert db.scalar(select(WorkTicket)).person_id==p['person_id']
        assert db.scalar(select(func.count()).select_from(Activity))==1


def test_old_inbound_does_not_override_newer_reply_and_day_filter_sees_import(capture):
    deliver(capture,10,'Первое',origin());tick(capture.db);row=get_item(capture)
    with capture.db.begin() as db:
        t=db.get(WorkTicket,row.ticket_id);t.state='done'
    deliver(capture,11,'Архивное сообщение',origin(date=int(time.time())-86400*90));tick(capture.db)
    with capture.db() as db:assert db.get(WorkTicket,row.ticket_id).state=='done'
    board=capture.client.post('/api/crm/inbox-board/query',json={'period':'day'}).json()
    assert board['summary']['messages']==2


def test_access_revocation_blocks_processing_and_staff_ack(capture):
    deliver(capture,10,'Запрос',origin())
    bid=capture.client.get(BASE+'/settings').json()['bindings'][0]['id']
    assert capture.client.delete(BASE+'/bindings/'+bid).status_code==200
    tick(capture.db);assert get_item(capture).state=='failed'
    with capture.db() as db:assert not db.scalar(select(Person))
    with patch('app.worker.send',side_effect=AssertionError('Revoked staff must not receive client data')):
        assert worker.outgoing()


def test_wrong_webhook_secret_never_captures(capture):
    assert deliver(capture,10,'Запрос',origin(),secret='wrong').status_code==403
    with capture.db() as db:assert not db.scalar(select(Item))


def test_link_expiry_and_replay_and_unknown_user_have_no_customer_identity(capture):
    r=capture.client.post(BASE+'/link',json={'connection_id':'tg'}).json();start=parse_qs(urlparse(r['url']).query)['start'][0]
    with capture.db.begin() as db:
        for ch in db.scalars(select(LinkChallenge).where(LinkChallenge.used_at.is_(None))):ch.expires_at=now()-timedelta(seconds=1)
    deliver(capture,20,'/start '+start,user=888);deliver(capture,21,'/crm',user=888)
    with capture.db() as db:
        assert not db.scalar(select(Identity))
        assert not db.scalar(select(Binding).where(Binding.telegram_id==888))


def test_prisma_and_course_start_pass_through_staff_dialog(capture):
    deliver(capture,9,'/crm_new');deliver(capture,10,'/start native-course-entry')
    with capture.db() as db:
        assert db.scalar(select(Inbox)).payload['payload']=='native-course-entry'
        assert not db.scalar(select(Item))
    with patch('app.prisma_telegram.bind_prisma_chat') as bind:
        deliver(capture,11,'/start p5_test-payload');assert bind.called


def test_feature_off_keeps_staff_forwards_out_of_legacy_inbox(capture,monkeypatch):
    monkeypatch.setenv('TELEGRAM_CAPTURE_ENABLED','0');deliver(capture,10,'Запрос',origin())
    with capture.db() as db:assert not db.scalar(select(Item)) and not db.scalar(select(Inbox))


def test_album_private_attachment_download_and_retry(capture):
    deliver(capture,10,'Фото',origin(),extra={'media_group_id':'album1','photo':[{'file_id':'telegram-file','file_size':4}]});tick(capture.db)
    row=get_item(capture);assert row.batch_id
    def fake(c,item_id,index,a):
        path=capture.root/'telegram-capture'/item_id;path.mkdir(parents=True,exist_ok=True);p=path/'0.bin';p.write_bytes(b'data')
        return {'state':'ready','path':str(p.relative_to(capture.root))}
    with patch('app.telegram_capture.media.download',side_effect=fake):
        assert media_tick(capture.db)
        for _ in range(100):
            if media_tick(capture.db):break
            time.sleep(.01)
    r=capture.client.get(BASE+'/items/'+row.id+'/attachments/0');assert r.status_code==200 and r.content==b'data'
    assert 'no-store' in r.headers['cache-control']
    assert 'file_id' not in capture.client.get(BASE+'/items/'+row.id).text


def test_pending_callback_selects_project_and_stale_button_cannot_assign(capture):
    configure(capture,projects=['p','secret'],revision=1)
    deliver(capture,10,'/crm')
    with capture.db() as db:b=db.scalar(select(Binding));nonce=b.context['nonce']
    assert deliver(capture,11,callback='sc:'+nonce+':projects').status_code==200
    with capture.db() as db:b=db.scalar(select(Binding));nonce=b.context['nonce']
    deliver(capture,12,callback='sc:'+nonce+':p:secret')
    with capture.db() as db:assert db.scalar(select(Binding)).project_id=='secret'
    deliver(capture,13,callback='sc:'+nonce+':p:p')
    with capture.db() as db:assert db.scalar(select(Binding)).project_id=='secret'


def test_real_dialog_can_reply_in_explicitly_mapped_second_project(capture):
    from app import runtime
    configure(capture,projects=['p','secret'],revision=1)
    p=contact(capture)
    with capture.db.begin() as db:
        db.add(Identity(id='real-dialog',contact_id=p['contact_id'],connection_id='tg',external_user_id='900',chat_id='900',name='Анна'));db.flush()
        runtime.event(db,'message.received','tg',p['contact_id'],text='Настоящее входящее боту')
        db.scalar(select(Binding)).project_id='secret'
    deliver(capture,10,'Запрос на другой проект',origin());tick(capture.db);row=get_item(capture)
    d=capture.client.get('/api/crm/inbox-board/tickets/'+row.ticket_id).json();assert d['identities'][0]['id']=='real-dialog'
    r=capture.client.post('/api/crm/inbox-board/tickets/'+row.ticket_id+'/commands',json={'request_key':'mapped-reply-001','kind':'reply','identity_id':'real-dialog','text':'Ответ','purpose':'service'})
    assert r.status_code==200,r.text
    with capture.db() as db:
        msg=db.scalar(select(TicketMessage).where(TicketMessage.source_id==r.json()['outbox_id']))
        assert db.get(WorkTicket,msg.ticket_id).project_id=='secret'


def test_forward_does_not_create_deliverable_identity_or_prove_inbound(capture):
    deliver(capture,10,'Скопировано из личного диалога',origin());tick(capture.db);row=get_item(capture)
    with capture.db.begin() as db:
        p=db.scalar(select(Profile).where(Profile.person_id==row.person_id));db.add(Identity(id='imported-id',contact_id=p.contact_id,connection_id='tg',external_user_id='900',chat_id='900',name='Анна'))
    r=capture.client.post('/api/crm/inbox-board/tickets/'+row.ticket_id+'/commands',json={'request_key':'fake-channel-001','kind':'reply','identity_id':'imported-id','text':'Ответ','purpose':'service'})
    assert r.status_code==422


def test_revoked_operator_forward_never_enters_customer_pipeline(capture):
    bid=capture.client.get(BASE+'/settings').json()['bindings'][0]['id'];capture.client.delete(BASE+'/bindings/'+bid)
    deliver(capture,10,'Не создавать сотрудника клиентом',origin())
    with capture.db() as db:assert not db.scalar(select(Inbox)) and not db.scalar(select(Item))


def test_other_project_staff_cannot_read_or_reassign_capture(capture):
    deliver(capture,10,'Частный текст',origin());tick(capture.db);row=get_item(capture)
    r=capture.client.post('/api/crm/staff',json={'login':'limited-capture','password':'limited-password-123','role':'editor','project_ids':['secret']});assert r.status_code==200
    token=capture.client.post('/api/crm/login',json={'login':'limited-capture','password':'limited-password-123'}).json()['token'];capture.client.headers['Authorization']='Bearer '+token
    assert capture.client.get(BASE+'/items').json()['total']==0
    assert capture.client.get(BASE+'/items/'+row.id).status_code==404
    assert action(capture,row,name='Другой').status_code==404
    assert capture.client.put(BASE+'/settings',json={'connection_id':'tg','revision':1,'enabled':True,'project_ids':['secret']}).status_code==403


def test_processing_failure_is_retriable_and_durable(capture):
    deliver(capture,10,'Не потерять',origin())
    with patch('app.telegram_capture.worker.normalize',side_effect=RuntimeError('sensitive payload must not appear')):assert tick(capture.db)
    row=get_item(capture);assert row.state=='received' and row.error=='RuntimeError' and row.raw['message']['text']=='Не потерять'
    with capture.db.begin() as db:db.get(Item,row.id).available_at=now()-timedelta(seconds=1)
    assert tick(capture.db);assert get_item(capture).state=='saved'


def test_frozen_0022_migration_roundtrip_preserves_existing_connection(crm):
    import importlib.util
    from sqlalchemy import inspect
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from app.db import Base
    engine=crm.db.kw['bind']
    tables=[t for t in Base.metadata.sorted_tables if t.name.startswith('crm_capture_')]
    spec=importlib.util.spec_from_file_location('capture_migration','migrations/versions/0022_telegram_capture.py')
    migration=importlib.util.module_from_spec(spec);spec.loader.exec_module(migration)
    with engine.begin() as conn:
        for table in reversed(tables):table.drop(conn)
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            inspector=inspect(conn)
            for table in tables:
                assert {c.name for c in table.columns}=={c['name'] for c in inspector.get_columns(table.name)}
                assert {i.name for i in table.indexes}=={i['name'] for i in inspector.get_indexes(table.name) if not i.get('duplicates_constraint')}
                expected={tuple(c.name for c in constraint.columns) for constraint in table.constraints if constraint.__class__.__name__=='UniqueConstraint'}
                assert expected=={tuple(c['column_names']) for c in inspector.get_unique_constraints(table.name)}
            migration.downgrade()
            assert not any(n.startswith('crm_capture_') for n in inspect(conn).get_table_names())
            migration.upgrade()
    with crm.db() as db:assert db.get(Connection,'tg').project_id=='p'


def test_postgres_duplicate_delivery_and_assignment_are_serialized(capture):
    if capture.db.kw['bind'].dialect.name!='postgresql':pytest.skip('Real PostgreSQL locking test')
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses=list(pool.map(lambda _:deliver(capture,10,'Параллельное событие',{'type':'hidden_user','sender_user_name':'Клиент'}),range(2)))
    assert all(r.status_code==200 for r in responses)
    tick(capture.db);row=get_item(capture)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda _:action(capture,row,name='Клиент'),range(2)))
    assert all(r.status_code==200 for r in results)
    assert results[0].json()==results[1].json()
    with capture.db() as db:
        assert db.scalar(select(func.count()).select_from(Item))==1
        assert db.scalar(select(func.count()).select_from(TicketMessage))==1


def test_staff_can_reuse_known_client_across_their_own_projects(capture):
    configure(capture,projects=['p','secret'],revision=1)
    p=contact(capture)
    with capture.db.begin() as db:db.add(Identity(id='client-in-p',contact_id=p['contact_id'],connection_id='tg',external_user_id='900',chat_id='900',name='Анна'))
    r=capture.client.post('/api/crm/staff',json={'login':'multi-project-staff','password':'multi-project-password','role':'editor','project_ids':['p','secret']});assert r.status_code==200
    token=capture.client.post('/api/crm/login',json={'login':'multi-project-staff','password':'multi-project-password'}).json()['token'];capture.client.headers['Authorization']='Bearer '+token
    bid,_=link_staff(capture,index=20,user=888)
    assert capture.client.put(BASE+'/bindings/'+bid+'/preference',json={'project_id':'secret'}).status_code==200
    deliver(capture,30,'Сохранить тому же человеку в другом доступном проекте',origin(),user=888);tick(capture.db)
    row=get_item(capture);assert row.state=='saved' and row.project_id=='secret' and row.person_id==p['person_id']
    with capture.db() as db:
        assert db.scalar(select(func.count()).select_from(Person))==1
        assert db.scalar(select(func.count()).select_from(Profile).where(Profile.person_id==p['person_id']))==2


def test_manager_cannot_read_capture_after_client_reassigned_outside_their_scope(capture):
    owner_auth=capture.client.headers['Authorization']
    person=contact(capture,name='Клиент владельца')
    r=capture.client.post('/api/crm/staff',json={'login':'capture-manager','password':'manager-password-123','role':'manager','project_ids':['p']});assert r.status_code==200
    token=capture.client.post('/api/crm/login',json={'login':'capture-manager','password':'manager-password-123'}).json()['token'];capture.client.headers['Authorization']='Bearer '+token
    link_staff(capture,index=20,user=888)
    deliver(capture,30,'Скрытый клиент',{'type':'hidden_user','sender_user_name':'Автор'},user=888);tick(capture.db)
    row=get_item(capture)
    assert capture.client.get(BASE+'/items/'+row.id).status_code==200
    capture.client.headers['Authorization']=owner_auth
    assert action(capture,row,person_id=person['person_id']).status_code==200
    capture.client.headers['Authorization']='Bearer '+token
    assert capture.client.get(BASE+'/items/'+row.id).status_code==404
    assert capture.client.get(BASE+'/items?state=all').json()['total']==0
