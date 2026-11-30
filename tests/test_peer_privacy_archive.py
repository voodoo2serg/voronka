import copy,json,time
from sqlalchemy import select
from test_operational import system
from test_crm import crm
from test_prisma5_diagnostics import diagnostic,full_body,send,proof,PROJECT
from app.crm_models import IntegrationInbox,Consent,Profile
from app.integrations import sign_payload

def privacy(crm,monkeypatch,email):
    monkeypatch.setenv('SOLO_PR_WEBHOOK_SECRET','privacy-fixture')
    raw=json.dumps({'type':'subject.delete','source':'solo_pr','event_id':'subject.delete:late-user',
        'data':{'user_id':'late-user','email':email,'external_id':'late-sub'}}).encode();ts=str(int(time.time()))
    response=crm.client.post('/api/crm/integrations/solo_pr/privacy',content=raw,headers={
        'x-solo-timestamp':ts,'x-solo-signature':sign_payload('privacy-fixture',raw,ts)})
    assert response.status_code==202,response.text
    return crm.client.get('/api/crm/integrations/privacy-requests').json()['items'][0]['id']

def test_privacy_decision_blocks_late_leads_and_preserves_revocation(crm,monkeypatch):
    from app.crm_routers.integrations import LeadBody,_apply_inbound_lead
    lead=LeadBody(event_id='lead-before',email='late@example.test',source='solo_pr',project_id='p',consent=True,ads_consent=True)
    ident=_apply_inbound_lead(lead)['profile_id']
    request=privacy(crm,monkeypatch,lead.email)
    for event in ('lead-late-1','lead-late-2'):
        lead.event_id=event
        from fastapi import HTTPException
        import pytest
        with pytest.raises(HTTPException) as error:_apply_inbound_lead(lead)
        assert error.value.status_code==410
    url='/api/crm/integrations/privacy-requests/'+request+'/decision'
    assert crm.client.post(url,json={'decision':'revoke'}).json()['state']=='revoked'
    assert crm.client.post(url,json={'decision':'revoke'}).status_code==200
    assert crm.client.post(url,json={'decision':'retain'}).status_code==409
    with crm.db() as db:
        assert db.get(Profile,ident).stopped
        assert all(c.status=='revoked' for c in db.scalars(select(Consent)))
        assert db.scalar(select(IntegrationInbox.id).where(IntegrationInbox.source=='privacy_tombstone'))
    lead.event_id='lead-after-decision'
    with pytest.raises(HTTPException):_apply_inbound_lead(lead)

def test_delayed_identity_proof_does_not_regrant_consent(diagnostic,monkeypatch):
    payload=full_body();assert send(diagnostic,payload).status_code==200
    privacy(diagnostic,monkeypatch,payload['contact']['email'])
    assert send(diagnostic,proof(payload)).status_code==410
    with diagnostic.db() as db:assert not list(db.scalars(select(Consent)))

def full_calculation():
    payload=full_body()
    rules={'questionnaireVersion':'q1','methodologyVersion':'m1','aggregationVersion':'a1','scaleMaximum':10,
        'indicators':{'proof':{'kind':'linear','field':'proof','ceiling':10}},
        'components':[{'id':'component-'+str(i)} for i in range(15)],'axes':[{'id':'axis-'+str(i)} for i in range(5)],'caps':[]}
    estimate={'value':4,'lower':4,'upper':4,'coverage':1,'status':'observed'}
    result={k:rules[k] for k in ('questionnaireVersion','methodologyVersion','aggregationVersion')}
    result.update(indicators={'proof':copy.deepcopy(estimate)},components={v['id']:copy.deepcopy(estimate) for v in rules['components']},
        axes={v['id']:copy.deepcopy(estimate) for v in rules['axes']},appliedCaps=[])
    payload['report']['submission']['fact']={'answers':{'proof':4}}
    payload['report']['factAssessment']={'calculation':{'methodology':rules,'questionnaire':{'version':'q1','questions':['proof']},'result':result}}
    return payload

def test_canonical_archive_is_complete_immutable_and_locally_aggregated(diagnostic):
    payload=full_calculation();assert send(diagnostic,payload).status_code==200
    assert send(diagnostic,payload).json()['duplicate']
    changed=copy.deepcopy(payload);changed['kind']='prisma5.snapshot';changed['event_id']='prisma5-snapshot:'+payload['diagnostic_id']
    changed['report']['factAssessment']['calculation']['result']['axes']['axis-0']['value']=None
    assert send(diagnostic,changed).status_code==409
    for _ in range(4):assert send(diagnostic,full_calculation()).status_code==200
    base='/api/crm/projects/'+PROJECT+'/diagnostics/fact/'
    stats=diagnostic.client.get(base+'stats').json()
    assert stats['data_scope']=='crm_canonical_archive'
    assert stats['groups'][0]['count']==5
    assert stats['groups'][0]['axes']['axis-0']['mean']==4
    assert len(stats['groups'][0]['components'])==15
    exported=diagnostic.client.get(base+'export.csv')
    assert exported.status_code==200 and 'guest@example.invalid' not in exported.text and 'axis-0' in exported.text
    with diagnostic.db() as db:
        records=list(db.scalars(select(IntegrationInbox).where(IntegrationInbox.source=='crm_diagnostic_archive')))
        assert len(records)==5 and records[0].payload['report']['factAssessment']['calculation']['methodology']

def test_incomplete_calculation_rejected_small_group_suppressed(diagnostic):
    bad=full_calculation();del bad['report']['factAssessment']['calculation']['result']['components']['component-0']
    assert send(diagnostic,bad).status_code==422
    assert send(diagnostic,full_calculation()).status_code==200
    data=diagnostic.client.get('/api/crm/projects/'+PROJECT+'/diagnostics/fact/stats').json()
    assert data['groups'][0]['suppressed'] and 'count' not in data['groups'][0] and 'axes' not in data['groups'][0]


def test_legacy_self_assessed_fact_is_incomplete_and_retryable(diagnostic):
    payload=full_calculation()
    payload['report']['factAssessment']={'schemaVersion':'legacy-q1','calculatedScores':None,
        'confirmedScores':[4]*5,'scoringStatus':'self_assessed','questionnaire':{'version':'legacy-q1'}}
    first=send(diagnostic,payload);assert first.status_code==200,first.text
    assert send(diagnostic,payload).json()['duplicate']
    with diagnostic.db() as db:
        row=db.scalar(select(IntegrationInbox).where(IntegrationInbox.source=='crm_diagnostic_archive'))
        assert row.payload['fact_complete'] is False
        assert 'calculation' not in row.payload['report']['factAssessment']
    # An exact retry of a pre-upgrade inbox event backfills the canonical archive.
    with diagnostic.db.begin() as db:
        row=db.scalar(select(IntegrationInbox).where(IntegrationInbox.source=='crm_diagnostic_archive'))
        db.delete(row)
    assert send(diagnostic,payload).json()['duplicate']
    with diagnostic.db() as db:
        assert db.scalar(select(IntegrationInbox.id).where(IntegrationInbox.source=='crm_diagnostic_archive'))
    malformed=copy.deepcopy(payload)
    malformed['report']['factAssessment']['scoringStatus']='calculated'
    assert send(diagnostic,malformed).status_code==422


def test_owner_structured_export_has_facts_components_profiles_without_identifiers_or_free_text(diagnostic):
    import csv,io,uuid
    payload=full_calculation();calc=payload['report']['factAssessment']['calculation']
    calc['questionnaire']={'version':'q1','screens':[{'fields':[
        {'id':'proof','type':'numeric_slider'}, {'id':'employment_models','type':'multiselect','options':{'team':'Команда','solo':'Самостоятельно'}},
        {'id':'notes','type':'text'}]}]}
    payload['report']['submission']['fact']['answers'].update(employment_models=['team'],notes='Свободный ответ: личная история')
    assert send(diagnostic,payload).status_code==200
    base='/api/crm/projects/'+PROJECT+'/diagnostics/fact/export.csv?view='
    def rows(view):
        response=diagnostic.client.get(base+view);assert response.status_code==200,response.text
        assert 'не гарантируется' in response.text
        for private in ('guest@example.invalid','Guest','личная история',payload['diagnostic_id'],payload['completed_at']):
            assert private not in response.text
        return list(csv.DictReader(io.StringIO(response.content.decode('utf-8-sig'))))
    facts=rows('facts');assert {r['key'] for r in facts}=={'proof','employment_models'}
    assert len(rows('components'))==15
    assert len(rows('profiles'))==16
    exported=rows('all');assert len({r['export_id'] for r in exported})==1
    uuid.UUID(exported[0]['export_id'])
    assert rows('all')[0]['export_id']!=exported[0]['export_id']
    # A single record is exportable by its owner; aggregation suppression is separate.
    a=diagnostic.client.post('/api/crm/staff',json={'login':'export-manager','password':'export-manager-fixture','project_ids':['p']})
    assert a.status_code==200
    token=diagnostic.client.post('/api/crm/login',json={'login':'export-manager','password':'export-manager-fixture'}).json()['token']
    diagnostic.client.headers['Authorization']='Bearer '+token
    assert diagnostic.client.get(base+'all').status_code==403
