"""Backup settings protect secrets, history, destination identity and concurrency."""
import copy,json
import io,urllib.parse
from datetime import datetime,timezone
import pytest
from fastapi import HTTPException
from cryptography.fernet import Fernet
from test_crm import crm
from test_operational import system
from app import backup_service as service,secret_box
from app import auth
from app.backup_models import BackupRun

@pytest.fixture(autouse=True)
def explicit_test_key(monkeypatch):
    monkeypatch.setenv('CRM_SECRETS_FERNET_KEY',Fernet.generate_key().decode());secret_box.reset_fernet_cache()
    yield
    secret_box.reset_fernet_cache()

def body(**changes):
    value={**copy.deepcopy(service.DEFAULTS),'revision':1,'credentials':{'access_token':'test-access-token-never-public','repo_password':'owner-keeps-this-password-off-server'}};value.update(changes);return value

def test_settings_redact_and_preserve_secrets_with_revision(crm):
    with crm.db.begin() as db:
        result=service.save_plan(db,body(),123)
        assert result['revision']==2 and result['has_credentials']['access_token']
        assert 'test-access-token' not in json.dumps(result)
        row=service.plan(db);assert 'test-access-token' not in row.secrets_blob
        with pytest.raises(HTTPException) as error:service.save_plan(db,body(),123)
        assert error.value.status_code==409
        result=service.save_plan(db,body(revision=2,credentials={'access_token':''}),123)
        assert service.credentials_for(row)['access_token']=='test-access-token-never-public'

@pytest.mark.parametrize('destination',[
 {'kind':'yandex_disk','folder':'../../other'},
 {'kind':'yandex_disk','folder':'/etc/secrets'},
 {'kind':'sftp','folder':'backups','host':'server;touch /bad','user':'backups','port':22,'host_key':'SHA256:'+'a'*43},
 {'kind':'sftp','folder':'backups','host':'backup.example','user':'root','port':22,'host_key':'SHA256:'+'a'*43},
 {'kind':'sftp','folder':'backups','host':'213.171.9.30','user':'backups','port':22,'host_key':'SHA256:'+'a'*43},
 {'kind':'sftp','folder':'backups','host':'backup.example','user':'backups','port':22,'host_key':''},
])
def test_dangerous_or_same_server_destinations_rejected(destination):
    with pytest.raises(HTTPException):service.normalized_settings({**service.DEFAULTS,'destination':destination})

def test_daily_schedule_once_and_immutable_result(crm):
    with crm.db.begin() as db:
        service.save_plan(db,body(enabled=True),123)
        assert service.schedule_due(db,datetime(2026,11,30,0,0,tzinfo=timezone.utc))
        assert service.schedule_due(db,datetime(2026,11,30,1,0,tzinfo=timezone.utc)) is None
        job=service.claim(db);assert job
        with pytest.raises(HTTPException):service.finish(db,job['run']['id'],'wrong','succeeded',{})
        done=service.finish(db,job['run']['id'],job['lease_id'],'succeeded',{'snapshot_id':'abcdef123456','restore_verified':False})
        assert done['state']=='succeeded'
        with pytest.raises(HTTPException):service.finish(db,job['run']['id'],job['lease_id'],'failed',{})

def test_queued_job_not_run_with_new_connection(crm):
    with crm.db.begin() as db:
        service.save_plan(db,body(),123)
        created=service.enqueue(db,'backup','request-12345678',123)
        assert service.enqueue(db,'backup','request-12345678',123)['id']==created['id']
        with pytest.raises(HTTPException):service.enqueue(db,'restore_test','request-12345678',123)
        service.save_plan(db,body(revision=2,daily_time='05:00'),123)
        assert service.claim(db) is None
        assert db.get(BackupRun,created['id']).state=='cancelled'

def test_owner_approval_cannot_enable_missing_external_connection(crm):
    with crm.db.begin() as db:
        with pytest.raises(HTTPException):service.save_plan(db,body(enabled=True,credentials={}),123)
        assert not service.public_plan(db)['external_verified']

def test_old_copy_does_not_verify_changed_plan(crm):
    with crm.db.begin() as db:
        service.save_plan(db,body(),123)
        service.enqueue(db,'backup','verified-request-1',123)
        job=service.claim(db)
        service.finish(db,job['run']['id'],job['lease_id'],'succeeded',{'snapshot_id':'abcdef123456'})
        assert service.public_plan(db)['external_verified']
        service.save_plan(db,body(revision=2,daily_time='05:00'),123)
        assert not service.public_plan(db)['external_verified']

def test_backups_are_owner_only_and_oauth_state_is_single_use(crm,monkeypatch):
    from app.crm_routers import backup_settings
    with crm.db.begin() as db:
        service.save_plan(db,body(credentials={'client_id':'fixture-client','client_secret':'fixture-secret','repo_password':'fixture-key-kept-outside-server'}),123)
    response=crm.client.get('/api/crm/backup/settings');assert response.status_code==200
    assert 'fixture-secret' not in response.text
    owner_header=crm.client.headers['Authorization']
    crm.client.headers['Authorization']='Bearer '+auth.issue_session(456)
    assert crm.client.get('/api/crm/backup/settings').status_code==403
    assert crm.client.post('/api/crm/backup/actions',json={'kind':'backup','request_key':'request-editor-0001'}).status_code==403
    crm.client.headers['Authorization']=owner_header
    response=crm.client.post('/api/crm/backup/yandex/authorize');assert response.status_code==200
    query=urllib.parse.parse_qs(urllib.parse.urlsplit(response.json()['url']).query);state=query['state'][0]
    assert query['client_id']==['fixture-client']
    calls=[]
    def exchange(request,timeout):
        assert request.full_url=='https://oauth.yandex.ru/token';calls.append(request.full_url)
        values=urllib.parse.parse_qs(request.data.decode());assert values['client_secret']==['fixture-secret']
        return io.BytesIO(json.dumps({'access_token':'fixture-access-token','refresh_token':'fixture-refresh'}).encode())
    monkeypatch.setattr(backup_settings.urllib.request,'urlopen',exchange)
    callback='/api/crm/backup/yandex/callback?'+urllib.parse.urlencode({'state':state,'code':'fixture-code'})
    # A top-level OAuth return carries the login cookie, not an API bearer header.
    crm.client.cookies.set(auth.CRM_SESSION_COOKIE,owner_header.removeprefix('Bearer '))
    crm.client.headers.pop('Authorization',None)
    response=crm.client.get(callback,follow_redirects=False);assert response.status_code==303
    assert response.headers['location']=='/crm/#backups'
    assert crm.client.get(callback,follow_redirects=False).status_code==400
    assert len(calls)==1
    response=crm.client.get('/api/crm/backup/settings');assert response.json()['has_credentials']['access_token']
    assert 'fixture-access-token' not in response.text and not response.json()['external_verified']
