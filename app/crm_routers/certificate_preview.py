import base64,json
from fastapi import APIRouter,Depends,HTTPException
from fastapi.responses import Response
from pydantic import Field
from app import crm_deps as deps,course_workspace,course_launch,course_certificates,integrations
from app.crm_service import get_profile,project_access,uid
from app.crm_routers.course_workspace import require_editor
from app.db import now
import httpx

router=APIRouter()


class Preview(deps.Body):
    publication_id:str=Field(min_length=36,max_length=36)
    template_id:str=Field(min_length=1,max_length=64)
    profile_id:str=Field(min_length=1,max_length=36)
    full_name:str=Field(default='',max_length=150)
    grade:str=Field(default='',max_length=30,pattern=r'^[\d,. /%-]*$')
    use_lms_grade:bool=False


@router.post('/projects/{pid}/courses/{cid}/certificates/preview')
def preview(pid:str,cid:str,body:Preview,admin=Depends(deps.crm_actor)):
    require_editor(admin)
    with deps.Session() as db:
        project_access(db,admin,pid);profile=get_profile(db,admin,body.profile_id)
        if profile.project_id!=pid:raise HTTPException(404,'Участник другого проекта')
        publication=course_certificates.current_publication(db,pid,cid,body.publication_id)
        template=next((v for v in publication.content['templates'] if v['id']==body.template_id),None)
        if not template:raise HTTPException(404,'Шаблон не найден')
        name=course_certificates.full_name(body.full_name or profile.name)
        grade=body.grade or None
        if body.use_lms_grade:
            from app.certificate_grades import from_lms
            grade,_=from_lms(db,admin,pid,cid,profile,template)
        certificate={'certificate_id':uid(),'number':'ПРЕДПРОСМОТР','full_name':name,'course_id':cid,
            'course_title':template.get('course_title') or publication.content['title'],'issued_at':now().isoformat(),
            'template':{'headline':template['headline'],'hours':str(template['hours']) if template.get('hours') is not None else None,
                'has_background':bool(template.get('background')),'render_version':'certificate-pdf/2'}}
        if grade is not None:certificate['grade']=grade
        payload={'certificate':certificate}
        if template.get('background'):
            data,mime=course_workspace.fetch_original(pid,template['background'])
            if mime not in {'image/png','image/jpeg','image/webp'} or len(data)>8*1024*1024:raise HTTPException(422,'Выберите фон-изображение до 8 МБ')
            payload['background']=base64.b64encode(data).decode()
    url=integrations._url(integrations.DEST_SOLO);secret=integrations._secret(integrations.DEST_SOLO)
    if not url or len(secret)<32:raise HTTPException(503,'Сайт для предпросмотра пока не подключён')
    url=url.split('/api/')[0].rstrip('/')+'/api/integrations/certificates/preview';raw=json.dumps(payload,ensure_ascii=False,separators=(',',':')).encode()
    try:
        with httpx.Client(timeout=40,follow_redirects=False) as client,client.stream('POST',url,content=raw,headers=integrations.delivery_headers(integrations.DEST_SOLO,secret,raw,'certificate-preview:'+uid())) as response:
            if response.status_code!=200 or response.headers.get('content-type','').split(';')[0]!='application/pdf':raise HTTPException(503,'Предпросмотр временно недоступен')
            pdf=bytearray()
            for chunk in response.iter_bytes():
                pdf.extend(chunk)
                if len(pdf)>16*1024*1024:raise HTTPException(503,'Предпросмотр слишком большой')
    except httpx.HTTPError:raise HTTPException(503,'Сайт временно недоступен; сертификат не выдавался') from None
    return Response(bytes(pdf),media_type='application/pdf',headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff','Content-Disposition':'attachment; filename=certificate-preview.pdf'})
