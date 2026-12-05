import json,os,socket,threading
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from types import SimpleNamespace
import httpx,pytest,httpcore
from httpcore._backends.sync import SyncBackend
from app.telegram_http import request,stream
from app import channels


@pytest.fixture
def endpoint():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            self.rfile.read(int(self.headers.get('Content-Length','0')));self.server.received+=1
            if self.server.mode=='drop':
                self.connection.shutdown(socket.SHUT_RDWR);self.connection.close();return
            body=json.dumps({'ok':True,'result':{'message_id':456}}).encode()
            self.send_response(200);self.send_header('Content-Length',str(len(body)+10 if self.server.mode=='short' else len(body)));self.end_headers();self.wfile.write(body)
            self.close_connection=True
        do_GET=do_POST
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);server.mode='ok';server.received=0
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    yield server,'http://127.0.0.1:'+str(server.server_port)
    server.shutdown();server.server_close();thread.join(timeout=2)


def fail_connections(monkeypatch,number):
    original=SyncBackend.connect_tcp;counts={'connections':0}
    def connect(self,*args,**kwargs):
        counts['connections']+=1
        if counts['connections']<=number:raise httpcore.ConnectError('synthetic pre-connection failure')
        return original(self,*args,**kwargs)
    monkeypatch.setattr(SyncBackend,'connect_tcp',connect)
    monkeypatch.setattr('app.telegram_http.time.sleep',lambda _:None)
    return counts


def test_native_telegram_send_retries_connection_but_delivers_one_post(endpoint,monkeypatch):
    server,url=endpoint;counts=fail_connections(monkeypatch,2);original=httpx.Client.post
    monkeypatch.setattr(channels,'credential',lambda _: 'synthetic-only-token')
    def redirect(self,target,*args,**kwargs):
        assert target.startswith('https://api.telegram.org/bot')
        return original(self,url,*args,**kwargs)
    monkeypatch.setattr(httpx.Client,'post',redirect)
    receipt=channels.send(SimpleNamespace(platform='telegram',token_env='TEST_ONLY'), '123',{'type':'text','text':'Synthetic connection test'},'synthetic-key')
    assert str(receipt)=='456' and counts['connections']==3 and server.received==1


def test_ambiguous_post_is_never_replayed(endpoint,monkeypatch):
    server,url=endpoint;server.mode='drop';counts=fail_connections(monkeypatch,0)
    with httpx.Client(timeout=2,trust_env=False) as client:
        with pytest.raises(httpx.RemoteProtocolError):request(client.post,url,json={'text':'one attempt'})
    assert counts['connections']==1 and server.received==1


def test_stream_read_failure_is_not_replayed(endpoint,monkeypatch):
    server,url=endpoint;server.mode='short';counts=fail_connections(monkeypatch,0)
    with httpx.Client(timeout=2,trust_env=False) as client:
        with pytest.raises(httpx.RemoteProtocolError):
            with stream(client,'GET',url) as response:list(response.iter_bytes())
    assert counts['connections']==1 and server.received==1


def test_stream_connection_failure_retries_before_any_read(endpoint,monkeypatch):
    server,url=endpoint;counts=fail_connections(monkeypatch,2)
    with httpx.Client(timeout=2,trust_env=False) as client:
        with stream(client,'GET',url) as response:assert json.loads(response.read())['ok']
    assert counts['connections']==3 and server.received==1


def test_retry_limit_can_be_disabled(endpoint,monkeypatch):
    server,url=endpoint;counts=fail_connections(monkeypatch,1);monkeypatch.setenv('TELEGRAM_CONNECT_RETRIES','0')
    with httpx.Client(timeout=2,trust_env=False) as client:
        with pytest.raises(httpx.ConnectError):request(client.post,url,json={})
    assert counts['connections']==1 and server.received==0
