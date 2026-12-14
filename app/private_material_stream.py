"""Private course original streaming with a fresh grant check in the caller."""
import re
from urllib.parse import urlsplit
import httpx
from fastapi import HTTPException
from fastapi.responses import StreamingResponse,Response
from starlette.background import BackgroundTask
from app import signal_media


def stream_original(pid,reference,byte_range):
    size=reference['byte_size'];mime=reference['content_type'];sha=reference['sha256']
    start,end=0,size-1
    if byte_range:
        match=re.fullmatch(r'bytes=(\d*)-(\d*)',byte_range) if len(byte_range)<=100 else None
        if not match or not any(match.groups()) or size<=0:raise HTTPException(416,'Недоступный диапазон',headers={'Content-Range':f'bytes */{size}'})
        a,b=match.groups();start=int(a) if a else max(0,size-int(b));end=min(int(b),size-1) if a and b else size-1
        if start>=size or start>end or not a and int(b)==0:raise HTTPException(416,'Недоступный диапазон',headers={'Content-Range':f'bytes */{size}'})
    headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff','Cross-Origin-Resource-Policy':'same-origin','Accept-Ranges':'bytes','Content-Length':str(max(0,end-start+1)),
        'Content-Disposition':'inline' if mime.startswith(('video/','audio/','image/')) else 'attachment'}
    if byte_range:headers['Content-Range']=f'bytes {start}-{end}/{size}'
    if not signal_media._signal_internal_configured():raise HTTPException(503,'Медиатека пока не подключена')
    base=signal_media._signal_api_base();parts=urlsplit(base)
    if parts.scheme not in {'http','https'} or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:raise HTTPException(503,'Медиатека настроена некорректно')
    aid=reference['asset_id']
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',aid):raise HTTPException(422,'Некорректный материал')
    client=httpx.Client(timeout=httpx.Timeout(60,connect=10),follow_redirects=False)
    try:
        request=client.build_request('GET',base+'/internal/media/catalog/'+aid+'/content',params={'project_id':pid,'expected_sha256':sha},
            headers={**signal_media._signal_internal_headers(),'Accept-Encoding':'identity',**({'Range':byte_range} if byte_range else {})})
        upstream=client.send(request,stream=True)
        if upstream.headers.get('content-encoding') or upstream.status_code not in {200,206} or upstream.status_code!=(206 if byte_range else 200) or upstream.headers.get('x-media-sha256')!=sha or upstream.headers.get('content-length')!=headers['Content-Length'] or upstream.headers.get('content-type','').split(';')[0]!=mime or (byte_range and upstream.headers.get('content-range')!=headers['Content-Range']):
            upstream.close();client.close();raise HTTPException(503,'Не удалось подтвердить опубликованный оригинал')
    except httpx.HTTPError:
        client.close();raise HTTPException(503,'Материал временно недоступен') from None
    def close():upstream.close();client.close()
    def chunks():
        try:yield from upstream.iter_bytes(chunk_size=65536)
        finally:close()
    return StreamingResponse(chunks(),status_code=206 if byte_range else 200,media_type=mime,headers=headers,background=BackgroundTask(close))
