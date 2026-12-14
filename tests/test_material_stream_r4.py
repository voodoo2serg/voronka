import asyncio
import httpx
from app.private_material_stream import stream_original


def test_course_original_range_stream_checks_hash_and_never_uses_full_response(monkeypatch):
    monkeypatch.setenv('SIGNAL_INTERNAL_MEDIA_BASE_URL','https://signal.example.test/api/v1');monkeypatch.setenv('SIGNAL_INTERNAL_MEDIA_TOKEN','synthetic-stream-token')
    reference={'asset_id':'lesson-video','byte_size':80*1024*1024,'content_type':'video/mp4','sha256':'a'*64}
    original=httpx.Client
    def handle(request):
        assert request.url.path=='/api/v1/internal/media/catalog/lesson-video/content'
        assert request.headers['range']=='bytes=-8' and request.url.params['project_id']=='p'
        assert request.headers['x-signal-internal-token']=='synthetic-stream-token'
        size=reference['byte_size']
        return httpx.Response(206,content=b'R4-video',headers={'content-type':'video/mp4','content-length':'8','content-range':f'bytes {size-8}-{size-1}/{size}','x-media-sha256':'a'*64})
    monkeypatch.setattr('app.private_material_stream.httpx.Client',lambda **kw:original(transport=httpx.MockTransport(handle)))
    response=stream_original('p',reference,'bytes=-8')
    async def consume():return b''.join([chunk async for chunk in response.body_iterator])
    assert asyncio.run(consume())==b'R4-video'
    assert response.status_code==206 and response.headers['cache-control']=='private, no-store'
