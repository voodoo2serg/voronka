import asyncio,io
import pytest
from starlette.datastructures import UploadFile,Headers
from fastapi import HTTPException
from test_crm import crm  # noqa:F401
from test_operational import system  # noqa:F401
from app.db import Admin
from app.crm_routers.signal_media_bff import upload_signal_media


def test_video_over_half_gb_rejected_before_body_read_or_forwarding(crm,monkeypatch):
    class Forbidden(io.BytesIO):
        def read(self,*args):raise AssertionError('Oversized upload must not be read')
    file=UploadFile(Forbidden(),size=500_000_001,filename='lesson.mp4',headers=Headers({'content-type':'video/mp4'}))
    with pytest.raises(HTTPException) as result:
        asyncio.run(upload_signal_media('p',content_kind='file',title='Урок',body_text=None,brand_id=None,file=file,admin=Admin(telegram_id=123,role='owner',active=True)))
    assert result.value.status_code==413


def test_large_video_forwarded_from_spooled_handle_not_copied_into_crm_memory(crm,monkeypatch):
    file=UploadFile(io.BytesIO(b'synthetic-spooled-file'),size=80*1024*1024,filename='lesson.mp4',headers=Headers({'content-type':'video/mp4'}))
    def forward(**kw):
        assert kw['data'] is file.file and kw['data'].tell()==0
        return {'id':'video-fixture','content_kind':'file','voronka_project_id':'p','kind':'video','status':'pending'}
    monkeypatch.setattr('app.signal_media.upload_project_asset',forward)
    result=asyncio.run(upload_signal_media('p',content_kind='file',title='Урок',body_text=None,brand_id=None,file=file,admin=Admin(telegram_id=123,role='owner',active=True)))
    assert result['asset_id']=='video-fixture'
