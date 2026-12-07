"""Single byte ranges for authenticated video/audio; no public object-store URL."""
import re
from fastapi import HTTPException
from fastapi.responses import Response


def private_file(data,mime,byte_range=None):
    size=len(data);headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff',
        'Accept-Ranges':'bytes','Cross-Origin-Resource-Policy':'same-origin',
        'Content-Disposition':'inline' if mime.startswith(('video/','audio/','image/')) else 'attachment'}
    if not byte_range:return Response(data,media_type=mime,headers=headers)
    match=re.fullmatch(r'bytes=(\d*)-(\d*)',byte_range)
    if not match or not any(match.groups()) or not size:
        raise HTTPException(416,'Недоступный диапазон',headers={'Content-Range':f'bytes */{size}'})
    a,b=match.groups()
    start=int(a) if a else max(0,size-int(b))
    end=min(int(b),size-1) if a and b else size-1
    if start>=size or end<start or not a and int(b)==0:
        raise HTTPException(416,'Недоступный диапазон',headers={'Content-Range':f'bytes */{size}'})
    headers['Content-Range']=f'bytes {start}-{end}/{size}'
    return Response(data[start:end+1],status_code=206,media_type=mime,headers=headers)
