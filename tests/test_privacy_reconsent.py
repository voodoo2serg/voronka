"""Synthetic signed proof exercises actual HTTP handlers, never a live email proof."""
import copy
import hashlib
import hmac
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import func,select

from test_crm import crm
from test_operational import system,signed
from test_peer_privacy_archive import privacy
from test_inbox_board import enabled,conversation,query,rows
from app import person_graph,privacy_reconsent as service
from app.crm_models import (
    ContactPoint,ContactVerification,Consent,IntegrationInbox,IntegrationOutbox,
    OidcLink,PersonLink,Profile,
)
from app.db import Outbox,now
from app.crm_routers.integrations import LeadBody,_apply_inbound_lead

SECRET='dedicated-reconsent-regression-fixture-32-bytes'
ISSUER='https://site.example.test/reconsent'


def seal(receipt):
    raw=json.dumps(receipt,ensure_ascii=False,separators=(',',':'))
    return {'receipt_json':raw,'signature':hmac.new(SECRET.encode(),('crm-reconsent/1\n'+raw).encode(),hashlib.sha256).hexdigest()}


def receipt_for(ch):
    text='Согласен на обработку данных и обслуживание только нового обращения.'
    return {
        **{k:ch[k] for k in ('challenge_nonce','new_request_id','new_subject','project_id','email_hash','revocation_generation')},
        'version':'crm-reconsent/1','issuer':ISSUER,'receipt_id':str(uuid4()),'challenge_id':ch['challenge_id'],
        'purpose':'service','verification_method':'email_link',
        'processing_consent':True,'service_consent':True,'marketing_consent':False,
        'consent_version':'service-v2','consent_text':text,'consent_text_hash':hashlib.sha256(text.encode()).hexdigest(),
        'verified_at':ch['issued_at']+1,'consented_at':ch['issued_at']+2,
        'issued_at':ch['issued_at']+3,'expires_at':ch['expires_at'],
    }


@pytest.fixture
def case(crm,monkeypatch):
    monkeypatch.setenv('CRM_RECONSENT_RECEIPT_SECRET',SECRET)
    monkeypatch.setenv('CRM_RECONSENT_RECEIPT_ISSUER',ISSUER)
    clock=[now().replace(microsecond=0)]
    monkeypatch.setattr(service,'now',lambda:clock[0])
    old=_apply_inbound_lead(LeadBody(event_id='old-request',email='again@example.test',source='solo_pr',
        project_id='p',consent=True,ads_consent=True))
    with crm.db.begin() as db:
        profile=db.get(Profile,old['profile_id'])
        db.add(OidcLink(id='old-identity',issuer='https://old.example.test',subject='late-sub',
            person_id=profile.person_id,profile_id=profile.id,contact_id=profile.contact_id))
    deletion=privacy(crm,monkeypatch,'again@example.test')
    root='/api/crm/integrations/privacy-requests/'+deletion
    assert crm.client.post(root+'/decision',json={'decision':'revoke'}).status_code==200
    request={'project_id':'p','email':'again@example.test','request_key':str(uuid4())}
    def challenge(body=None):
        r=crm.client.post(root+'/reconsent-challenges',json=body or request)
        assert r.status_code==200,r.text
        return r.json()
    def receipt(ch=None):
        ch=ch or challenge()
        clock[0]=clock[0]+timedelta(seconds=4)
        return receipt_for(ch)
    return SimpleNamespace(crm=crm,monkeypatch=monkeypatch,clock=clock,old=old,deletion=deletion,
        root=root,request=request,challenge=challenge,receipt=receipt,
        approve=lambda r:crm.client.post(root+'/reconsents',json=seal(r)))


def test_fresh_receipt_admits_only_new_service_request_without_reviving_old_state(case):
    c=case;receipt=c.receipt()
    with c.crm.db.begin() as db:
        db.add(Outbox(id='old-delivery',connection_id='tg',chat_id='1',payload={'text':'старое сообщение'},status='cancelled',attempts=4))
    with c.crm.db() as db:
        old_points=list(db.scalars(select(ContactPoint).where(ContactPoint.person_id==c.old['person_id'])))
        old_point=old_points[0].id
        tombstones=[(r.id,copy.deepcopy(r.payload)) for r in db.scalars(select(IntegrationInbox).where(IntegrationInbox.source=='privacy_tombstone'))]
        counts=(db.scalar(select(func.count()).select_from(Outbox)),db.scalar(select(func.count()).select_from(IntegrationOutbox)))
    result=c.approve(receipt);assert result.status_code==200,result.text
    new=result.json()
    assert new['profile_id']!=c.old['profile_id'] and new['person_id']!=c.old['person_id']
    assert new['new_request_id']==receipt['new_request_id'] and new['new_subject']==receipt['new_subject']
    assert new['messages_queued']==0 and new['marketing'] is False
    with c.crm.db() as db:
        assert db.get(Profile,c.old['profile_id']).stopped
        assert db.get(OidcLink,'old-identity').provisioning_status=='revoked'
        assert db.get(Outbox,'old-delivery').status=='cancelled' and db.get(Outbox,'old-delivery').attempts==4
        assert counts==(db.scalar(select(func.count()).select_from(Outbox)),db.scalar(select(func.count()).select_from(IntegrationOutbox)))
        assert tombstones==[(r.id,r.payload) for r in db.scalars(select(IntegrationInbox).where(IntegrationInbox.source=='privacy_tombstone'))]
        assert person_graph.send_allowed(db,contact_point_id=old_point,channel='email',purpose='service',missing_policy='deny')[0] is False
        assert person_graph.send_allowed(db,contact_point_id=new['contact_point_id'],channel='email',purpose='service',missing_policy='deny')[0] is True
        for purpose in ('marketing','analytics','transactional'):
            assert person_graph.send_allowed(db,contact_point_id=new['contact_point_id'],channel='email',purpose=purpose,missing_policy='deny')[0] is False
        assert db.get(ContactPoint,new['contact_point_id']).verified
        assert db.scalar(select(ContactVerification).where(ContactVerification.contact_point_id==new['contact_point_id'])).method=='reconsent_email_link'
        assert not db.get(Profile,new['profile_id']).extra['email_allowed']
        stored=db.scalar(select(IntegrationInbox).where(IntegrationInbox.source==service.RECEIPTS))
        assert stored.payload['receipt_json']==seal(receipt)['receipt_json']
        assert stored.payload['signature']==seal(receipt)['signature']
    for sub in ('late-sub',receipt['new_subject']):
        with pytest.raises(HTTPException) as error:
            _apply_inbound_lead(LeadBody(event_id='late-'+sub,email='again@example.test',keycloak_sub=sub,project_id='p',consent=True,ads_consent=True))
        assert error.value.status_code==410
    from app.crm_routers.integrations import _attach_learner_oidc
    with c.crm.db.begin() as db:
        with pytest.raises(HTTPException) as error:
            _attach_learner_oidc(db,db.get(Profile,c.old['profile_id']),keycloak_sub='late-sub',email_hint='again@example.test')
        assert error.value.status_code==410


def test_exact_retry_is_idempotent_altered_receipt_or_reused_challenge_conflicts(case):
    receipt=case.receipt();first=case.approve(receipt)
    assert first.status_code==200,first.text
    second=case.approve(receipt)
    assert second.json()['profile_id']==first.json()['profile_id'] and second.json()['duplicate'] is True
    altered={**receipt,'consent_version':'different'}
    assert case.approve(altered).status_code==409
    reused={**receipt,'receipt_id':str(uuid4())}
    assert case.approve(reused).status_code==409
    with case.crm.db() as db:assert len(list(db.scalars(select(Profile).where(Profile.source=='privacy_reconsent'))))==1


@pytest.mark.parametrize('field,value,expected',[
    ('issuer','https://foreign.example.test',403),('project_id','secret',409),
    ('new_request_id',str(uuid4()),409),('new_subject',str(uuid4()),409),
    ('email_hash','a'*64,409),('revocation_generation','a'*64,409),('challenge_nonce','a'*43,409),
    ('purpose','marketing',422),('verification_method','cached_email',422),
    ('processing_consent',False,422),('service_consent',False,422),('marketing_consent',True,422),
    ('consent_text_hash','a'*64,422),('verified_at',0,409),('consented_at',0,409),
    ('processing_consent','true',422),('issued_at',True,422),
])
def test_wrong_or_stale_proof_never_creates_records(case,field,value,expected):
    receipt=case.receipt();receipt[field]=value
    assert case.approve(receipt).status_code==expected
    with case.crm.db() as db:assert not db.scalar(select(Profile.id).where(Profile.source=='privacy_reconsent'))


def test_unsigned_tampered_duplicate_json_and_missing_trust_are_rejected(case):
    receipt=case.receipt();envelope=seal(receipt)
    assert case.crm.client.post(case.root+'/reconsents',json={'receipt_json':envelope['receipt_json'],'signature':'0'*64}).status_code==401
    altered={**envelope,'receipt_json':envelope['receipt_json'].replace('service-v2','service-v3')}
    assert case.crm.client.post(case.root+'/reconsents',json=altered).status_code==401
    raw=envelope['receipt_json'][:-1]+',"purpose":"service"}'
    duplicate={'receipt_json':raw,'signature':hmac.new(SECRET.encode(),('crm-reconsent/1\n'+raw).encode(),hashlib.sha256).hexdigest()}
    assert case.crm.client.post(case.root+'/reconsents',json=duplicate).status_code==422
    case.monkeypatch.delenv('CRM_RECONSENT_RECEIPT_SECRET')
    case.monkeypatch.setenv('STAFF_PROVISION_SECRET',SECRET)
    case.monkeypatch.setenv('SOLO_PR_WEBHOOK_SECRET',SECRET)
    assert case.approve(receipt).status_code==503


def test_expiry_and_new_deletion_hold_invalidate_receipt(case):
    receipt=case.receipt();case.clock[0]+=timedelta(seconds=901)
    assert case.approve(receipt).status_code==409
    case.clock[0]-=timedelta(seconds=901)
    with case.crm.db.begin() as db:
        db.add(IntegrationInbox(id='new-hold',source='solo_pr',event_key='subject.delete:new',kind='subject.delete',
            state='pending_review',payload={'data':{'email':'again@example.test','user_id':'new-user'}}))
    assert case.approve(receipt).status_code==409
    assert case.crm.client.post(case.root+'/reconsent-challenges',json={**case.request,'request_key':str(uuid4())}).status_code==409
    with case.crm.db.begin() as db:db.get(IntegrationInbox,'new-hold').state='retained'
    assert case.approve(receipt).status_code==409 # generation still changed after hold is retained


def test_subject_collision_does_not_restore_existing_identity(case):
    receipt=case.receipt()
    with case.crm.db.begin() as db:
        db.add(OidcLink(id='collision',issuer='https://old.example.test',subject=receipt['new_subject'],
            person_id=case.old['person_id'],provisioning_status='revoked'))
    assert case.approve(receipt).status_code==409


def test_owner_only_and_challenge_scope_is_immutable(case):
    ch=case.challenge();assert case.challenge()==ch
    receipt=case.receipt(ch)
    for changes in ({'email':'different@example.test'},{'project_id':'secret'}):
        assert case.crm.client.post(case.root+'/reconsent-challenges',json={**case.request,**changes}).status_code==409
    token=case.crm.client.post('/auth',json={'init_data':signed(456)}).json()['token']
    case.crm.client.headers['Authorization']='Bearer '+token
    assert case.crm.client.post(case.root+'/reconsent-challenges',json=case.request).status_code==403
    assert case.approve(receipt).status_code==403


def test_later_subject_only_revocation_stops_fresh_request(case):
    receipt=case.receipt();r=case.approve(receipt);assert r.status_code==200,r.text
    with case.crm.db.begin() as db:
        db.add(IntegrationInbox(id='new-revoke',source='solo_pr',event_key='subject.delete:new-subject',kind='subject.delete',
            state='pending_review',payload={'data':{'user_id':receipt['new_subject']}}))
    r=case.crm.client.post('/api/crm/integrations/privacy-requests/new-revoke/decision',json={'decision':'revoke'})
    assert r.status_code==200,r.text
    assert case.approve(receipt).status_code==409
    with case.crm.db() as db:
        profile=db.scalar(select(Profile).where(Profile.source=='privacy_reconsent'))
        assert profile.stopped
        assert all(c.status=='revoked' for c in db.scalars(select(Consent).join(ContactPoint).where(ContactPoint.person_id==profile.person_id)))


@pytest.mark.parametrize('legacy_channel_without_point',[False,True])
def test_old_pending_service_and_marketing_are_not_released_after_new_reconsent(enabled,monkeypatch,legacy_channel_without_point):
    from app import runtime,worker
    from app.crm_models import Person
    monkeypatch.setenv('CRM_RECONSENT_RECEIPT_SECRET',SECRET)
    monkeypatch.setenv('CRM_RECONSENT_RECEIPT_ISSUER',ISSUER)
    clock=[now().replace(microsecond=0)];monkeypatch.setattr(service,'now',lambda:clock[0])
    old=conversation(enabled);ticket=rows(query(enabled))[0]
    with enabled.db.begin() as db:
        cp=person_graph.upsert_contact_point(db,db.get(Person,old['person_id']),channel='telegram',value='1',
            verified=True,connection_id='tg',identity_id=ticket['identity_id'])
        person_graph.set_consent(db,cp.id,purpose='marketing',status='granted',evidence='Explicit old permission')
    queued=[]
    for purpose in ('service','marketing'):
        r=enabled.client.post('/api/crm/inbox-board/tickets/'+ticket['id']+'/commands',json={
            'kind':'reply','text':'Старое сообщение '+purpose,'identity_id':ticket['identity_id'],
            'purpose':purpose,'request_key':'old-queued-'+purpose})
        assert r.status_code==200,r.text;queued.append(r.json()['outbox_id'])
    if legacy_channel_without_point:
        # Model a legacy queued identity that predates ContactPoint/Consent rows.
        with enabled.db.begin() as db:
            point=db.scalar(select(ContactPoint).where(ContactPoint.person_id==old['person_id'],ContactPoint.channel=='telegram'))
            for consent in db.scalars(select(Consent).where(Consent.contact_point_id==point.id)):db.delete(consent)
            db.flush();db.delete(point)
    deletion=privacy(enabled,monkeypatch,'person-1@example.test')
    root='/api/crm/integrations/privacy-requests/'+deletion
    assert enabled.client.post(root+'/decision',json={'decision':'revoke'}).status_code==200
    with enabled.db() as db:
        before=[(o.id,o.status,o.payload,o.attempts) for o in db.scalars(select(Outbox).order_by(Outbox.id))]
    ch=enabled.client.post(root+'/reconsent-challenges',json={'project_id':'p','email':'person-1@example.test','request_key':str(uuid4())})
    assert ch.status_code==200,ch.text
    receipt=receipt_for(ch.json());clock[0]+=timedelta(seconds=4)
    r=enabled.client.post(root+'/reconsents',json=seal(receipt));assert r.status_code==200,r.text
    with enabled.db() as db:
        assert before==[(o.id,o.status,o.payload,o.attempts) for o in db.scalars(select(Outbox).order_by(Outbox.id))]
        assert not db.get(Profile,old['id']).id==r.json()['profile_id']
    with patch('app.worker.send',side_effect=AssertionError('Old service/marketing must NOT be sent')):
        for _ in queued:
            enabled.cache.delete('send-rate:tg:1') # advance the per-chat throttle without sleeping
            assert worker.outgoing()
    with enabled.db() as db:assert all(db.get(Outbox,ident).status=='cancelled' for ident in queued)


def test_simultaneous_approval_creates_at_most_one_fresh_request(case,tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.db import Base,Admin
    receipt=case.receipt();body=service.ApprovalRequest(**seal(receipt))
    engine=create_engine('sqlite:///'+str(tmp_path/'reconsent-race.db'),connect_args={'check_same_thread':False,'timeout':15})
    Base.metadata.create_all(engine)
    with case.crm.db.kw['bind'].connect() as source,engine.begin() as target:
        for table in Base.metadata.sorted_tables:
            data=list(source.execute(table.select()).mappings())
            if data:target.execute(table.insert(),data)
    factory=sessionmaker(engine,expire_on_commit=False);barrier=Barrier(2)
    def call():
        try:
            with factory.begin() as db:
                actor=db.get(Admin,123);barrier.wait(timeout=10)
                return service.approve(db,case.deletion,body,actor)
        except HTTPException as error:
            assert error.status_code==409
            return None
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(lambda _:call(),range(2)))
        admitted=[r for r in results if r]
        assert admitted and len({r['profile_id'] for r in admitted})==1
        with factory() as db:
            assert len(list(db.scalars(select(Profile).where(Profile.source=='privacy_reconsent'))))==1
            assert len(list(db.scalars(select(IntegrationInbox).where(IntegrationInbox.source==service.RECEIPTS))))==1
    finally:engine.dispose()


def resolve_invite(case,invite,*,timestamp=None,issuer=ISSUER,signature=None):
    raw=json.dumps({'token':invite['invite_url'].split('#invite=')[1]},separators=(',',':'))
    ts=str(timestamp if timestamp is not None else int(case.clock[0].timestamp()))
    sig=signature or hmac.new(SECRET.encode(),('crm-reconsent-resolve/1\n'+ts+'\n'+raw).encode(),hashlib.sha256).hexdigest()
    return case.crm.client.post('/api/crm/integrations/privacy-reconsent/resolve',content=raw,headers={
        'Authorization':'','content-type':'application/json','x-reconsent-issuer':issuer,
        'x-reconsent-timestamp':ts,'x-reconsent-signature':sig})


def test_opaque_invite_receipt_staging_requires_separate_owner_approval(case):
    case.monkeypatch.setenv('CRM_RECONSENT_SITE_URL','https://site.example.test/reconsent/')
    r=case.crm.client.post(case.root+'/reconsent-invites',json=case.request);assert r.status_code==200,r.text
    invite=r.json();token=invite['invite_url'].split('#invite=')[1]
    assert len(token)==43 and 'again' not in invite['invite_url']
    assert case.crm.client.post(case.root+'/reconsent-invites',json=case.request).json()['invite_url']==invite['invite_url']
    assert resolve_invite(case,invite,issuer='wrong').status_code==401
    assert resolve_invite(case,invite,signature='0'*64).status_code==401
    assert resolve_invite(case,invite,timestamp=int(case.clock[0].timestamp())-301).status_code==401
    resolved=resolve_invite(case,invite);assert resolved.status_code==200,resolved.text
    assert resolved.json()['email']=='again@example.test' and resolved.headers['cache-control']=='no-store'
    with case.crm.db() as db:
        stored=db.get(IntegrationInbox,invite['challenge_id'])
        assert token not in json.dumps(stored.payload)
    receipt=case.receipt(invite);sealed=seal(receipt)
    path='/api/crm/integrations/privacy-reconsent/receipts'
    stage=case.crm.client.post(path,json=sealed,headers={'Authorization':''})
    assert stage.status_code==200,stage.text
    review=stage.json();assert review['status']=='pending_review'
    assert case.crm.client.post(path,json=sealed,headers={'Authorization':''}).json()['review_id']==review['review_id']
    assert resolve_invite(case,invite).status_code==410
    with case.crm.db() as db:
        assert not db.scalar(select(Profile.id).where(Profile.source=='privacy_reconsent'))
        assert not db.scalar(select(Outbox.id)) and not db.scalar(select(IntegrationOutbox.id))
    listing=case.crm.client.get('/api/crm/integrations/privacy-requests?state=all')
    assert listing.status_code==200,listing.text
    assert 'receipt_json' not in listing.text and 'signature' not in listing.text
    item=next(i for i in listing.json()['items'] if i['id']==case.deletion)
    assert item['reconsents'][0]['state']=='pending_review'
    url=case.root+'/reconsents/'+review['review_id']+'/approve'
    assert case.crm.client.post(url,json={},headers={'Authorization':''}).status_code==401
    result=case.crm.client.post(url,json={});assert result.status_code==200,result.text
    assert result.json()['profile_id']!=case.old['profile_id'] and result.json()['messages_queued']==0
    with case.crm.db() as db:assert db.get(IntegrationInbox,review['review_id']).state=='approved'


def test_expired_invite_and_later_hold_cannot_be_approved_through_inbox(case):
    case.monkeypatch.setenv('CRM_RECONSENT_SITE_URL','https://site.example.test/reconsent/')
    invite=case.crm.client.post(case.root+'/reconsent-invites',json=case.request).json()
    receipt=case.receipt(invite)
    staged=case.crm.client.post('/api/crm/integrations/privacy-reconsent/receipts',json=seal(receipt)).json()
    with case.crm.db.begin() as db:
        db.add(IntegrationInbox(id='later-invite-hold',source='solo_pr',event_key='later-invite-hold',kind='subject.delete',
            state='pending_review',payload={'data':{'email':'again@example.test','user_id':'later-user'}}))
    assert case.crm.client.post(case.root+'/reconsents/'+staged['review_id']+'/approve',json={}).status_code==409
    items=case.crm.client.get('/api/crm/integrations/privacy-requests?state=all').json()['items']
    assert next(i for i in items if i['id']==case.deletion)['reconsents'][0]['state']=='needs_new_invite'
    with case.crm.db() as db:assert not db.scalar(select(Profile.id).where(Profile.source=='privacy_reconsent'))


def test_invitation_requires_owner_and_explicit_https_site(case):
    assert case.crm.client.post(case.root+'/reconsent-invites',json=case.request).status_code==503
    case.monkeypatch.setenv('CRM_RECONSENT_SITE_URL','https://site.example.test/reconsent/?token=bad')
    assert case.crm.client.post(case.root+'/reconsent-invites',json=case.request).status_code==503
    case.monkeypatch.setenv('CRM_RECONSENT_SITE_URL','https://site.example.test/reconsent/')
    token=case.crm.client.post('/auth',json={'init_data':signed(456)}).json()['token']
    assert case.crm.client.post(case.root+'/reconsent-invites',json=case.request,headers={'Authorization':'Bearer '+token}).status_code==403
