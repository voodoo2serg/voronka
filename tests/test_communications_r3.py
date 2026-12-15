from uuid import uuid4

import pytest
from sqlalchemy import select

from test_crm import crm,contact  # noqa:F401
from test_operational import system  # noqa:F401
from app.action_graph import compile_actions
from app.communication_templates import render
from app.db import Identity,Outbox,Run,Version
from app.crm_models import Campaign


def node(id,kind='telegram',**config):return {'id':id,'kind':kind,'title':'Шаг '+id,'config':config}


def dialog(crm):
    p=contact(crm,name='Анна Исаева')
    with crm.db.begin() as db:
        db.add(Identity(id=str(uuid4()),contact_id=p['contact_id'],connection_id='tg',external_user_id=str(uuid4()),chat_id='101',name=p['name']))
    return p


def chain(crm,nodes):
    response=crm.client.post('/api/crm/projects/p/action-chains',json={'name':'Траектория','nodes':nodes})
    assert response.status_code==200,response.text
    return response.json()


def test_real_minutes_conditions_and_invalid_graph():
    graph=compile_actions([node('a',wait_minutes=2,body='Привет'),node('c','condition',key='score',equals='Да',yes='yes',no='no'),node('yes',body='Да',next='finish'),node('no',body='Нет',next='finish')])
    assert graph['start']=='delay:a' and graph['nodes']['delay:a']['seconds']==120
    assert graph['nodes']['c']['yes']=='yes'
    with pytest.raises(ValueError):compile_actions([node('a',next='a')])
    with pytest.raises(ValueError):compile_actions([node('a','condition',key='score',yes='missing',no='finish')])
    with pytest.raises(ValueError):compile_actions([node('a','payment',body='Оплата')])


def test_web_survey_is_an_executable_link_and_does_not_wait_for_telegram_answer():
    graph=compile_actions([node('web','survey',survey_mode='web',url='https://solo-pr.ru/survey/'+'a'*32,body='Ваше мнение'),node('end','finish')])
    assert graph['nodes']['web']['type']=='text'
    assert graph['nodes']['web']['buttons']==[{'text':'Пройти опрос','url':'https://solo-pr.ru/survey/'+'a'*32}]
    assert graph['nodes']['web']['next']=='end'
    for url in ['', 'javascript:alert(1)','http://solo-pr.ru/survey/test']:
        with pytest.raises(ValueError):compile_actions([node('web','survey',survey_mode='web',url=url)])
    with pytest.raises(ValueError):compile_actions([node('web','survey',survey_mode='unknown')])
    with pytest.raises(ValueError,match='Условие по ответу'):
        compile_actions([node('web','survey',survey_mode='web',key='score',url='https://solo-pr.ru/survey/'+'a'*32),node('branch','condition',key='score',yes='finish',no='finish')])


def test_payment_step_uses_configured_link_without_creating_a_charge():
    graph=compile_actions([node('pay','payment',link_mode='catalog',url='https://solo-pr.ru/pay/test-link',body='Оплатите услугу')])
    assert graph['nodes']['pay']['type']=='text'
    assert graph['nodes']['pay']['buttons']==[{'text':'Оплатить','url':'https://solo-pr.ru/pay/test-link'}]


def test_literal_personalization_and_header_values():
    assert render('Здравствуйте, {name}!',name='')=='Здравствуйте, коллега!'
    assert render('{name} / {full_name}',name='Анна Исаева')=='Анна / Анна Исаева'
    assert '\n' not in render('{full_name}',name='Имя\nBcc: other')
    with pytest.raises(ValueError):render('{system_password}')


def test_validation_never_sends_and_publication_retry_keeps_version(crm):
    row=chain(crm,[node('a',body='Привет'),node('w','wait',wait_minutes=3)])
    response=crm.client.post('/api/crm/action-chains/'+row['id']+'/validate')
    assert response.status_code==200,response.text
    assert response.json()['sent'] is False
    with crm.db() as db:assert not list(db.scalars(select(Outbox)))
    first=crm.client.post('/api/crm/action-chains/'+row['id']+'/publish');assert first.status_code==200,first.text
    second=crm.client.post('/api/crm/action-chains/'+row['id']+'/publish');assert second.status_code==200
    with crm.db() as db:assert len(list(db.scalars(select(Version))))==1


def test_campaign_draft_retry_preview_and_frozen_personalized_queue(crm):
    person=dialog(crm);body={'title':'Для {name}','text':'Здравствуйте, {full_name}!','connection_id':'tg','profile_ids':[person['id']],'request_id':str(uuid4())}
    first=crm.client.post('/api/crm/projects/p/campaigns',json=body);assert first.status_code==200,first.text
    cid=first.json()['id'];assert crm.client.post('/api/crm/projects/p/campaigns',json=body).json()['id']==cid
    assert crm.client.post('/api/crm/projects/p/campaigns',json={**body,'text':'Изменённый текст'}).status_code==409
    response=crm.client.get('/api/crm/campaigns/'+cid+'/preview');assert response.status_code==200,response.text
    preview=response.json();assert preview['total']==1 and preview['eligible']==1 and preview['sent'] is False
    assert preview['items'][0]['text']=='Здравствуйте, Анна Исаева!'
    with crm.db() as db:assert not list(db.scalars(select(Outbox)))
    assert crm.client.post('/api/crm/campaigns/'+cid+'/launch').status_code==200
    assert crm.client.post('/api/crm/campaigns/'+cid+'/launch').status_code==200
    with crm.db.begin() as db:
        rows=list(db.scalars(select(Outbox)));assert len(rows)==1 and rows[0].payload['subject']=='Для Анна';rows[0].status='sent'
    result=crm.client.get('/api/crm/campaigns/'+cid+'/results').json();assert result['counts']=={'accepted':1}


def test_launch_idempotent_stops_pending_and_draft_does_not_change_version(crm):
    person=dialog(crm);row=chain(crm,[node('a',body='Привет, {name}!'),node('wait','wait',wait_minutes=10),node('last',body='Ещё сообщение')]);published=crm.client.post('/api/crm/action-chains/'+row['id']+'/publish').json()
    body={'request_id':str(uuid4()),'revision':published['revision'],'connection_id':'tg','profile_ids':[person['id']]}
    response=crm.client.post('/api/crm/action-chains/'+row['id']+'/launch',json=body);assert response.status_code==200,response.text
    result=response.json();assert len(result['started'])==1
    assert crm.client.post('/api/crm/action-chains/'+row['id']+'/launch',json=body).json()==result
    rid=result['started'][0]['run_id']
    with crm.db() as db:
        run=db.get(Run,rid);vid=run.version_id;assert run.status=='delayed';assert len(list(db.scalars(select(Outbox))))==1
    changed=crm.client.patch('/api/crm/action-chains/'+row['id'],json={'revision':published['revision'],'nodes':[node('replacement',body='Другой текст')]});assert changed.status_code==200,changed.text
    with crm.db() as db:assert db.get(Run,rid).version_id==vid and 'a' in db.get(Version,vid).graph['nodes']
    response=crm.client.post('/api/crm/action-executions/'+rid+'/control',json={'action':'stop'});assert response.status_code==200,response.text
    with crm.db() as db:assert db.get(Run,rid).status=='stopped' and db.scalar(select(Outbox)).status=='cancelled'
    assert crm.client.post('/api/crm/action-executions/'+rid+'/control',json={'action':'pause'}).status_code==409
    assert crm.client.post('/api/crm/action-executions/'+rid+'/control',json={'action':'resume'}).status_code==409


def test_wrong_channel_pauses_without_fabricated_telegram_identity(crm):
    person=dialog(crm);row=chain(crm,[node('a','email',body='Привет')]);published=crm.client.post('/api/crm/action-chains/'+row['id']+'/publish').json()
    response=crm.client.post('/api/crm/action-chains/'+row['id']+'/launch',json={'request_id':str(uuid4()),'revision':published['revision'],'connection_id':'tg','profile_ids':[person['id']]})
    assert response.status_code==422
    with crm.db() as db:assert not list(db.scalars(select(Run))) and len(list(db.scalars(select(Identity))))==1


def test_actual_question_answer_drives_branch(crm):
    from app import runtime
    from app.db import Connection
    person=dialog(crm)
    row=chain(crm,[node('q','survey',key='interest',question='Вам интересен курс?',options=['Да','Нет']),node('c','condition',key='interest',equals='Да',yes='yes',no='no'),node('yes',body='Выбрали курс',next='finish'),node('no',body='Другой вариант',next='finish')])
    published=crm.client.post('/api/crm/action-chains/'+row['id']+'/publish').json()
    result=crm.client.post('/api/crm/action-chains/'+row['id']+'/launch',json={'request_id':str(uuid4()),'revision':published['revision'],'connection_id':'tg','profile_ids':[person['id']]}).json()
    rid=result['started'][0]['run_id']
    with crm.db.begin() as db:
        run=db.get(Run,rid);assert run.status=='waiting'
        identity=db.get(Identity,run.identity_id)
        # Simulate the transport receipt for the prompt; no Telegram call.
        for out in db.scalars(select(Outbox).where(Outbox.run_id==rid)):
            out.status='sent';out.external_message_id='fixture-prompt'
        db.flush()
        runtime.consume(db,db.get(Connection,'tg'),{'user_id':identity.external_user_id,'chat_id':identity.chat_id,'text':'Да'})
    with crm.db() as db:
        assert db.get(Run,rid).state['interest']=='Да'
        texts=[row.payload.get('text') for row in db.scalars(select(Outbox).where(Outbox.run_id==rid))]
        assert 'Выбрали курс' in texts and 'Другой вариант' not in texts


def test_campaign_plan_freezes_schedule_and_course_in_native_queue(crm):
    from datetime import datetime
    person=dialog(crm)
    payload={'request_id':str(uuid4()),'title':'Курс {course}','text':'{name}, встречаемся на {course}','connection_id':'tg','profile_ids':[person['id']],'goal':'Записать на курс','event_name':'Первая лекция','course':'ПРИЗМА','scheduled_at':'2030-01-02T18:00:00+03:00'}
    draft=crm.client.post('/api/crm/projects/p/campaigns',json=payload);assert draft.status_code==200,draft.text
    cid=draft.json()['id'];preview=crm.client.get('/api/crm/campaigns/'+cid+'/preview').json()
    assert preview['items'][0]['subject']=='Курс ПРИЗМА' and preview['preparation']['goal']=='Записать на курс'
    assert crm.client.post('/api/crm/campaigns/'+cid+'/launch').status_code==200
    with crm.db() as db:
        out=db.scalar(select(Outbox));assert out.due_at.replace(tzinfo=None)==datetime(2030,1,2,15)
        assert out.payload['text']=='Анна, встречаемся на ПРИЗМА'
    assert crm.client.post('/api/crm/projects/p/campaigns',json={**payload,'scheduled_at':'2030-01-02T18:00:00'}).status_code==422


def test_attachment_scope_preview_without_download_and_single_launch(crm,monkeypatch):
    from app import signal_media,media_bridge
    from app.db import Asset
    person=dialog(crm);downloads=[]
    metadata={'asset_id':'library-file','project_id':'p','kind':'image','media_kind':'photo','has_bytes':True,'status':'ready','revision':2,'title':'Картинка','sha256':'a'*64}
    def catalog(pid,*,asset_id,operation=None,**kwargs):
        return {'id':'use'} if operation=='uses' else dict(metadata)
    monkeypatch.setattr(signal_media,'catalog_request',catalog)
    def prepare(db,**kwargs):
        downloads.append(kwargs);asset=Asset(id='delivery-file',name='Картинка',kind='photo',mime='image/png',connection_ids=['tg'],telegram_refs={'tg':'fixture-photo'},metadata_json={});db.add(asset);db.flush();return asset,False
    monkeypatch.setattr(media_bridge,'ensure_voronka_asset_from_signal',prepare)
    payload={'request_id':str(uuid4()),'title':'Вложение','text':'Здравствуйте','connection_id':'tg','profile_ids':[person['id']],'attachment_id':'library-file','attachment_revision':2}
    metadata['project_id']='secret'
    assert crm.client.post('/api/crm/projects/p/campaigns',json=payload).status_code==409
    metadata['project_id']='p'
    response=crm.client.post('/api/crm/projects/p/campaigns',json=payload);assert response.status_code==200,response.text
    cid=response.json()['id'];preview=crm.client.get('/api/crm/campaigns/'+cid+'/preview');assert preview.status_code==200 and preview.json()['eligible']==1
    assert not downloads
    assert crm.client.post('/api/crm/campaigns/'+cid+'/launch').status_code==200
    assert crm.client.post('/api/crm/campaigns/'+cid+'/launch').status_code==200
    assert len(downloads)==1
    with crm.db() as db:assert db.scalar(select(Outbox)).payload['asset_id']=='delivery-file'
    assert crm.client.post('/api/crm/projects/p/campaigns',json={**payload,'request_id':str(uuid4()),'asset_id':'foreign-bank-file'}).status_code==404


def test_manual_reply_pauses_other_channel_only_in_same_project(crm):
    from app.crm_routers.inbox_board import pause_automation
    from app.db import Connection
    from app.crm_models import Profile
    person=dialog(crm)
    with crm.db.begin() as db:
        profile=db.get(Profile,person['id'])
        db.add(Connection(id='mail-p',name='Email',platform='email',project_id='p',token_env='FIXTURE_EMAIL',secret_env='FIXTURE_SECRET',config={}))
        db.flush()
        db.add(Identity(id='mail-person',contact_id=profile.contact_id,connection_id='mail-p',external_user_id='person@example.invalid',chat_id='person@example.invalid'))
        db.add(Profile(id='secret-membership',contact_id=profile.contact_id,person_id=profile.person_id,project_id='secret',name=profile.name))
        db.add(Identity(id='other-person',contact_id=profile.contact_id,connection_id='other',external_user_id='other-person',chat_id='other-person'))
    row=chain(crm,[node('a',body='Начало'),node('w','wait',wait_minutes=10)])
    published=crm.client.post('/api/crm/action-chains/'+row['id']+'/publish').json()
    first=crm.client.post('/api/crm/action-chains/'+row['id']+'/launch',json={'request_id':str(uuid4()),'revision':published['revision'],'connection_id':'tg','profile_ids':[person['id']]}).json()['started'][0]['run_id']
    row=crm.client.post('/api/crm/projects/secret/action-chains',json={'name':'Другая','nodes':[node('a',body='Секрет'),node('w','wait',wait_minutes=10)]}).json()
    published=crm.client.post('/api/crm/action-chains/'+row['id']+'/publish').json()
    second=crm.client.post('/api/crm/action-chains/'+row['id']+'/launch',json={'request_id':str(uuid4()),'revision':published['revision'],'connection_id':'other','profile_ids':['secret-membership']}).json()['started'][0]['run_id']
    with crm.db.begin() as db:assert pause_automation(db,db.get(Identity,'mail-person'))==1
    with crm.db() as db:
        assert db.get(Run,first).status=='paused' and db.get(Run,second).status=='delayed'
        assert db.scalar(select(Outbox).where(Outbox.run_id==first)).status=='held'
        assert db.scalar(select(Outbox).where(Outbox.run_id==second)).status=='pending'


def test_assistant_missing_input_and_real_idempotent_draft_without_send(crm):
    empty=crm.client.post('/api/crm/projects/p/assistant/prepare-campaign',json={'request_id':str(uuid4())})
    assert empty.status_code==200,empty.text
    assert empty.json()['state']=='needs_input' and empty.json()['object'] is None
    assert {v['field'] for v in empty.json()['missing']}=={'title','text','connection_id','profile_ids'}
    person=dialog(crm)
    payload={'request_id':str(uuid4()),'title':'Письмо','text':'Привет, {name}','connection_id':'tg','profile_ids':[person['id']]}
    first=crm.client.post('/api/crm/projects/p/assistant/prepare-campaign',json=payload)
    assert first.status_code==200,first.text
    receipt=first.json();assert receipt['state']=='prepared' and receipt['sent'] is False and receipt['executed'] is False
    assert receipt['preview']['eligible']==1
    assert crm.client.post('/api/crm/projects/p/assistant/prepare-campaign',json=payload).json()['object']==receipt['object']
    assert crm.client.post('/api/crm/projects/p/assistant/prepare-campaign',json={**payload,'role':'owner'}).status_code==422
    with crm.db() as db:
        assert db.get(Campaign,receipt['object']['id']) is not None
        assert not list(db.scalars(select(Outbox)))


def test_legacy_and_new_download_require_exact_project_before_fetch(crm,monkeypatch):
    from app import signal_media
    fetched=[]
    monkeypatch.setattr(signal_media,'catalog_request',lambda *a,**kw:{'asset_id':'file','project_id':'secret'})
    monkeypatch.setattr(signal_media,'fetch_asset_bytes',lambda *a,**kw:fetched.append(a))
    for path in ['/api/crm/projects/p/media/signal/file/content','/api/crm/projects/p/materials/file/content']:
        response=crm.client.get(path)
        assert response.status_code==404,response.text
    assert not fetched


def test_research_project_scope_csv_formula_and_immutable_fact_versions(crm):
    from app.crm_models import IntegrationInbox
    from app.diagnostic_archive import digest
    person=contact(crm,name='=SUM(A1:A2)')
    with crm.db.begin() as db:
        profile=db.get(__import__('app.crm_models',fromlist=['Profile']).Profile,person['id'])
        base={'person_id':profile.person_id,'project_id':'p','completed_at':'2026-12-07T10:00:00Z'}
        db.add(IntegrationInbox(id=str(uuid4()),source='solo_pr_survey',event_key='survey-a',kind='survey.completed',payload={**base,'response_id':'a','survey_id':'s','revision':2,'survey':{'title':'Обратная связь'},'contact':{'name':person['name']},'answers':{'a':0,'b':False,'c':None}}))
        db.add(IntegrationInbox(id=str(uuid4()),source='solo_pr_survey',event_key='survey-secret',kind='survey.completed',payload={**base,'project_id':'secret','response_id':'hidden','answers':{'secret':'never export'}}))
        report={'submission':{'contact':{'name':person['name']},'current':{'a':0}},'factAssessment':{'calculation':{'result':{'questionnaireVersion':'q1','methodologyVersion':'m2','aggregationVersion':'a3'}}}}
        db.add(IntegrationInbox(id=str(uuid4()),source='crm_diagnostic_archive',event_key='fact-a',kind='diagnostic.archive',payload={**base,'diagnostic_id':'fact-a','report':report,'sha256':digest(report)}))
    response=crm.client.get('/api/crm/projects/p/research/responses');assert response.status_code==200,response.text
    rows=response.json()['items'];assert len(rows)==2
    survey=next(row for row in rows if row['type']=='survey');assert survey['answers']=={'a':0,'b':False,'c':None} and survey['profile_id']==person['id']
    fact=next(row for row in rows if row['type']=='prizma5');assert fact['versions']=={'questionnaireVersion':'q1','methodologyVersion':'m2','aggregationVersion':'a3'}
    exported=crm.client.get('/api/crm/projects/p/research/export.csv');assert exported.status_code==200
    assert exported.content.startswith(b'\xef\xbb\xbf') and "'=SUM" in exported.text and 'never export' not in exported.text
    assert crm.client.post('/api/crm/staff',json={'login':'research-limited','password':'limited-password-12','project_ids':['secret']}).status_code==200
    login=crm.client.post('/api/crm/login',json={'login':'research-limited','password':'limited-password-12'}).json()
    crm.client.headers['Authorization']='Bearer '+login['token']
    assert crm.client.get('/api/crm/projects/p/research/export.csv').status_code==404
    assert crm.client.post('/api/crm/projects/p/assistant/prepare-campaign',json={'request_id':str(uuid4())}).status_code==404
