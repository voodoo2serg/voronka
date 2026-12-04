import json
import httpx
import pytest
from app import ai_hub_bridge as bridge
from app.auth import issue_session
pytest_plugins=('test_operational','test_crm')

@pytest.fixture
def hub_config(monkeypatch,tmp_path):
 key=tmp_path/'key';key.write_text('fixture-dedicated-hub-bridge-key-'+'x'*32)
 bindings=tmp_path/'bindings';bindings.write_text(json.dumps({'p':'fixture-workspace','secret':'fixture-workspace'}))
 for name,value in {'AI_HUB_ENABLED':'1','AI_HUB_BRIDGE_KEY_FILE':str(key),'AI_HUB_BINDINGS_FILE':str(bindings),'AI_HUB_URL':'http://hub-api:8090','AI_HUB_BROWSER_ORIGINS':'https://crm.example.test'}.items():monkeypatch.setenv(name,value)
 calls=[]
 async def fake(url,method,path,body,headers):
  calls.append((method,path,json.loads(body) if body else None,headers))
  return httpx.Response(200,json={'id':'00000000-0000-4000-8000-000000000001','version':0})
 monkeypatch.setattr(bridge,'forward',fake)
 return calls

def test_hub_rechecks_native_project_and_csrf(crm,hub_config):
 crm.client.headers['Authorization']='Bearer '+issue_session(456)
 meta=crm.client.get('/api/crm/ai/meta').json()
 assert meta['enabled']
 assert [x['id'] for x in meta['scopes']]==['p']
 body={'action':'create','scope_id':'p'}
 headers={'Origin':'https://crm.example.test','X-Hub-CSRF':meta['csrf']}
 assert crm.client.post('/api/crm/ai/request',json=body).status_code==403
 assert crm.client.post('/api/crm/ai/request',json=body,headers=headers).status_code==200
 assert hub_config[0][3]['x-hub-host']=='voronka'
 assert crm.client.post('/api/crm/ai/request',json={**body,'scope_id':'secret'},headers=headers).status_code==403
 assert crm.client.post('/api/crm/ai/request',json={**body,'actor':'spoof'},headers=headers).status_code==422
 assert len(hub_config)==1

def test_disabled_and_unauthenticated_hub(crm,monkeypatch,hub_config):
 monkeypatch.setenv('AI_HUB_ENABLED','0')
 assert crm.client.get('/api/crm/ai/meta').json()['enabled'] is False
 crm.client.headers.pop('Authorization',None);crm.client.cookies.clear()
 assert crm.client.get('/api/crm/ai/meta').status_code==401
 assert not hub_config

def test_widget_is_static_not_a_privileged_session(crm):
 response=crm.client.get('/api/crm/ai/widget.js')
 assert response.status_code==200
 assert 'solo-copilot' in response.text

def test_working_project_uses_server_policy_and_preserves_native_acl(crm,hub_config,monkeypatch,tmp_path):
 import base64
 working=tmp_path/'working-bindings';working.write_text(json.dumps({'p':'fixture-workspace'}))
 monkeypatch.setenv('AI_HUB_WORKING_BINDINGS_FILE',str(working))
 crm.client.headers['Authorization']='Bearer '+issue_session(456)
 meta=crm.client.get('/api/crm/ai/meta').json()
 assert meta['scopes'][0]['data_class']=='production'
 headers={'Origin':'https://crm.example.test','X-Hub-CSRF':meta['csrf']}
 body={'action':'create','scope_id':'p'}
 assert crm.client.post('/api/crm/ai/request',json=body,headers=headers).status_code==200
 packed=hub_config[-1][3]['x-hub-principal']
 principal=json.loads(base64.urlsafe_b64decode(packed+'='*(-len(packed)%4)))
 assert principal['data_class']=='production' and principal['scope']=='p'
 assert crm.client.post('/api/crm/ai/request',json={**body,'scope_id':'secret'},headers=headers).status_code==403
 working.write_text('{broken')
 assert crm.client.get('/api/crm/ai/meta').json()['scopes'][0]['data_class']=='synthetic'
