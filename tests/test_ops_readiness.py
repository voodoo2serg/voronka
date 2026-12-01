import json
import os
from pathlib import Path
from types import SimpleNamespace
import subprocess
import time
import pytest
from fastapi.testclient import TestClient

os.environ.setdefault('DATABASE_URL','sqlite://')
os.environ.setdefault('REDIS_URL','redis://localhost:6379/0')
from app import main, observability


@pytest.fixture
def alert(monkeypatch):
    for name in os.environ:
        if name.startswith('VORONKA_ALERT_') or name == 'VORONKA_METRICS_FILE':
            monkeypatch.delenv(name)
    source=(Path(__file__).parents[1]/'deploy/voronka-alert-stale.sh').read_text(encoding='utf8')
    ns={'__name__':'watchdog_test'}
    exec(compile(source.split("<<'PY'\n",1)[1].rsplit('\nPY',1)[0], 'watchdog', 'exec'),ns)
    return ns


def healthy():
    value={'collected_at':time.time(),'worker_heartbeat_age_seconds':1,'worker_stale':False,
           'media_free_bytes':10**11,'media_total_bytes':2*10**11,
           'outbox_pending':0,'outbox_oldest_pending_age_seconds':None,
           'outbox_failed':0,'outbox_unknown':0,'integration_outbox_dead':0,
           'entitlement_jobs_pending':0,'entitlement_jobs_failed':0}
    for dest in ('solo_pr','lms_end','signal'):
        value['integration_'+dest+'_pending']=0
        value['integration_'+dest+'_oldest_pending_age_seconds']=None
    return value


def test_thresholds_health_unknown_and_delivery_exit_codes(alert, monkeypatch, capsys):
    ns=alert; metrics=healthy()
    ns['collect']=lambda cfg:metrics
    ns['host_disks']=lambda:[(10**11,2*10**11,70)]*2
    ns['curl']=lambda *args:True
    assert ns['main']()==0
    metrics['outbox_pending']=1;metrics['outbox_oldest_pending_age_seconds']=901
    assert ns['main']()==1
    assert json.loads(capsys.readouterr().out.splitlines()[-1])['delivery']=='not_configured'
    monkeypatch.setenv('VORONKA_ALERT_HOOK','https://notify.invalid/private-token')
    assert ns['main']()==1
    assert json.loads(capsys.readouterr().out.splitlines()[-1])['delivery']=='accepted'
    ns['curl']=lambda url,cfg,payload=None:payload is None
    assert ns['main']()==2
    assert json.loads(capsys.readouterr().out.splitlines()[-1])['delivery']=='failed'
    monkeypatch.delenv('VORONKA_ALERT_HOOK')
    ns['collect']=lambda cfg:{}
    assert ns['main']()==3
    assert json.loads(capsys.readouterr().out.splitlines()[-1])['status']=='unknown'
    ns['curl']=lambda *args:False
    assert ns['main']()==1


@pytest.mark.parametrize('key,value,alarm', [('media_free_bytes',1,'media_low_space'),('outbox_failed',1,'outbox_failed'),('integration_outbox_dead',1,'integration_outbox_dead'),('worker_heartbeat_age_seconds',201,'worker_stale'),('entitlement_jobs_pending',1001,'entitlement_jobs_pending')])
def test_metric_thresholds(alert,key,value,alarm):
    metrics=healthy();metrics[key]=value
    alarms,_=alert['assess'](metrics,alert['config'](),time.time(),[(10**11,2*10**11,70)]*2)
    assert alarm in alarms


def test_percentage_inode_staleness_and_invalid_numbers(alert):
    metrics=healthy(); cfg=alert['config']()
    alarms,unknown=alert['assess'](metrics,cfg,time.time(),[(3*10**9,10**11,1),None])
    assert {'host_disk_0_low_space','host_disk_0_low_inodes'} <= set(alarms)
    assert 'host_disk_1_unknown' in unknown
    for value in (float('nan'),True,-1,None):
        metrics['collected_at']=value
        assert 'metrics_not_fresh' in alert['assess'](metrics,cfg,time.time(),[])[1]
    metrics['collected_at']=time.time()-181
    assert 'metrics_not_fresh' in alert['assess'](metrics,cfg,time.time(),[])[1]


def test_collector_fixed_command_missing_file_and_timeouts(alert,monkeypatch,tmp_path):
    calls=[]
    def run(args,**kw):
        calls.append((args,kw));return SimpleNamespace(returncode=0,stdout=json.dumps(healthy()))
    monkeypatch.setattr(subprocess,'run',run)
    assert alert['collect'](alert['config']())['worker_stale'] is False
    assert calls[0][0]==['docker','exec','voronka-api-1','python','-m','app.observability']
    assert calls[0][1]['timeout']==20
    monkeypatch.setenv('VORONKA_METRICS_FILE',str(tmp_path/'missing.json'))
    with pytest.raises(OSError):alert['collect'](alert['config']())
    assert len(calls)==1
    monkeypatch.delenv('VORONKA_METRICS_FILE')
    def timeout(*args,**kwargs):raise subprocess.TimeoutExpired('fixture',1)
    monkeypatch.setattr(subprocess,'run',timeout)
    with pytest.raises(subprocess.TimeoutExpired):alert['collect'](alert['config']())


def test_curl_secrets_only_in_stdin_flags_and_failure(alert,monkeypatch):
    calls=[]
    def run(args,**kw):
        calls.append((args,kw));return SimpleNamespace(returncode=0,stdout='204')
    monkeypatch.setattr(subprocess,'run',run)
    url='https://notify.invalid/private-token';payload=json.dumps({'text':'fixture'})
    assert alert['curl'](url,alert['config'](),payload)
    args,kw=calls[0]
    assert '--fail' in args and '--max-time' in args and '--connect-timeout' in args
    assert args[-2:]==['--config','-']
    assert 'private-token' not in ' '.join(args) and payload not in ' '.join(args)
    assert url in kw['input'] and 'data-binary' in kw['input'] and kw['timeout'] <= 62
    monkeypatch.setattr(subprocess,'run',lambda *a,**kw:SimpleNamespace(returncode=22,stdout='500'))
    assert not alert['curl'](url,alert['config'](),payload)


def test_observability_cli_has_timestamp_and_hides_failure(monkeypatch,capsys):
    monkeypatch.setattr(observability,'queue_metrics',lambda:healthy())
    assert observability.main()==0
    assert abs(json.loads(capsys.readouterr().out)['collected_at']-time.time())<5
    def fail():raise RuntimeError('private-database-url')
    monkeypatch.setattr(observability,'queue_metrics',fail)
    assert observability.main()==3
    assert capsys.readouterr().out.strip()=='{"status": "unavailable"}'


@pytest.mark.parametrize('scheme,flag,hsts',[('http','1',False),('https','0',False),('https','1',True)])
def test_crm_root_redirect_and_auth_responses_have_headers(monkeypatch,scheme,flag,hsts):
    monkeypatch.setenv('CRM_HSTS_ENABLED',flag)
    with TestClient(main.app,base_url=scheme+'://crm.solo-pr.ru') as client:
        response=client.get('/',follow_redirects=False)
        assert response.status_code==302 and response.headers['location']=='/crm/'
        assert response.headers['content-security-policy']=="base-uri 'self'; object-src 'none'; frame-ancestors 'self'"
        assert response.headers['x-frame-options']=='SAMEORIGIN'
        assert ('strict-transport-security' in response.headers) is hsts
        denied=client.get('/api/crm/portals')
        assert denied.status_code==401
        assert denied.headers['x-content-type-options']=='nosniff'
        assert 'content-security-policy' in denied.headers
