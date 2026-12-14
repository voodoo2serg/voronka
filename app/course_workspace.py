"""Course materials use native project bindings and native paid-access decisions."""
import copy
import hashlib
import json
from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import select
from app.crm_deps import Body
from app.crm_models import AccessGrant,ProjectCourse
from app.crm_service import uid,balance
from app.learning_workspace_models import CoursePublication,CourseWorkspace


class MaterialRef(Body):
    asset_id:str=Field(min_length=1,max_length=36,pattern=r'^[A-Za-z0-9-]+$')
    revision:int=Field(ge=0)
    title:str|None=Field(default=None,max_length=255)


class Lesson(Body):
    id:str=Field(min_length=1,max_length=64,pattern=r'^[A-Za-z0-9_-]+$')
    title:str=Field(min_length=1,max_length=200)
    text:str=Field(default='',max_length=20000)
    resources:list[MaterialRef]=Field(default_factory=list,max_length=20)


class CertificateGradePolicy(Body):
    source:str=Field(default='openolat_total',pattern=r'^openolat_total$')
    scale:int=Field(default=100,ge=1,le=1000)
    decimals:int=Field(default=1,ge=0,le=3)
    rounding:str=Field(default='half_up',pattern=r'^(half_up|down)$')


class CertificateTemplate(Body):
    id:str=Field(min_length=1,max_length=64,pattern=r'^[A-Za-z0-9_-]+$')
    name:str=Field(min_length=1,max_length=200)
    headline:str=Field(default='СЕРТИФИКАТ УЧАСТИЯ',min_length=1,max_length=150)
    course_title:str=Field(default='',max_length=200)
    hours:float|None=Field(default=None,ge=0,le=10000,allow_inf_nan=False)
    background:MaterialRef|None=None
    grade_policy:CertificateGradePolicy|None=None


class CourseContent(Body):
    title:str=Field(min_length=1,max_length=200)
    introduction:str=Field(default='',max_length=10000)
    lessons:list[Lesson]=Field(default_factory=list,max_length=100)
    templates:list[CertificateTemplate]=Field(default_factory=list,max_length=20)


def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def binding(db,pid,course_id):
    row=db.scalar(select(ProjectCourse).where(ProjectCourse.project_id==pid,ProjectCourse.course_id==course_id))
    if not row:raise HTTPException(404,'Курс не привязан к выбранному проекту')
    return row


def serialize(db,row,default_title='Курс'):
    publication=db.get(CoursePublication,row.published_id) if row and row.published_id else None
    return {'id':row.id if row else None,'revision':row.revision if row else 0,
        'draft':row.draft if row else {'title':default_title,'introduction':'','lessons':[],'templates':[]},
        'published':{'id':publication.id,'revision':publication.revision,'created_at':publication.created_at.isoformat(),'templates':publication.content.get('templates',[]),'course_title':publication.content['title']} if publication else None}


def resolve_material(pid,ref,*,background=False):
    from app import signal_media
    try:value=signal_media.catalog_request(pid,asset_id=ref['asset_id'])
    except signal_media.SignalMediaError as exc:
        raise HTTPException(exc.status_code if exc.status_code in {404,409} else 503,'Не удалось проверить выбранный материал') from exc
    if value.get('project_id')!=pid or value.get('asset_id')!=ref['asset_id']:raise HTTPException(404,'Материал другого проекта')
    if value.get('status')!='ready' or value.get('revision')!=ref['revision']:raise HTTPException(409,'Материал изменился или недоступен. Выберите его заново.')
    if not value.get('has_bytes'):raise HTTPException(422,'Выберите загруженный файл; текст урока вводится в редакторе')
    mime=value.get('content_type','')
    if background and mime not in {'image/png','image/jpeg','image/webp'}:raise HTTPException(422,'Фон сертификата: PNG, JPEG или WebP')
    if not background and mime not in {'image/png','image/jpeg','image/webp','image/gif','application/pdf','video/mp4','audio/mpeg','audio/mp4','audio/ogg'}:
        raise HTTPException(422,'Для урока выберите изображение, PDF, MP4 или аудиофайл')
    if not isinstance(value.get('sha256'),str) or len(value['sha256'])!=64:raise HTTPException(409,'Не удалось подтвердить оригинал файла')
    return {**ref,'title':value['title'],'content_type':mime,'byte_size':value.get('byte_size',0),'sha256':value['sha256']}


def freeze_materials(pid,content,publication_id):
    from app import signal_media
    frozen=copy.deepcopy(content);cache={}
    for collection,kind in [('lessons','lesson'),('templates','certificate')]:
        for item in frozen[collection]:
            refs=item['resources'] if kind=='lesson' else ([item['background']] if item.get('background') else [])
            resolved=[]
            for ref in refs:
                key=(ref['asset_id'],ref['revision'],kind)
                if key not in cache:cache[key]=resolve_material(pid,ref,background=kind=='certificate')
                resolved.append(copy.deepcopy(cache[key]))
            if kind=='lesson':item['resources']=resolved
            elif resolved:item['background']=resolved[0]
    if len(json.dumps(frozen,ensure_ascii=False,separators=(',',':')).encode())>850000:raise HTTPException(422,'В программе слишком много материалов. Разделите её на несколько курсов.')
    for collection,kind in [('lessons','lesson'),('templates','certificate')]:
        for item in frozen[collection]:
            refs=item['resources'] if kind=='lesson' else ([item['background']] if item.get('background') else [])
            for ref in refs:
                try:signal_media.catalog_request(pid,asset_id=ref['asset_id'],operation='uses',payload={
                    'consumer':kind,'reference':publication_id+':'+item['id'],'label':item.get('title') or item['name'],'revision':ref['revision']})
                except signal_media.SignalMediaError as exc:raise HTTPException(503,'Не удалось закрепить материал за публикацией') from exc
    return frozen


def authorized_workspaces(db,value,*,site_course_id=None,workspace_id=None):
    from app import learner_cabinet as cabinet
    from app.access_policy import access_reasons
    person=cabinet.person_for(db,value)
    orders=list(db.scalars(cabinet.owned_order_query(value,person)))
    result={}
    for order in orders:
        if site_course_id:
            data=cabinet.order_payloads(db,[order])[0]
            if data['course_id']!=site_course_id:continue
        financial=balance(db,order)
        for grant in db.scalars(select(AccessGrant).where(AccessGrant.order_id==order.id,AccessGrant.capability.in_(['course.view','course.enter','video.play']))):
            if access_reasons(order,grant,financial):continue
            query=select(CourseWorkspace).where(CourseWorkspace.project_id==order.project_id,CourseWorkspace.course_id==grant.resource,CourseWorkspace.published_id.is_not(None))
            if workspace_id:query=query.where(CourseWorkspace.id==workspace_id)
            for row in db.scalars(query):result[row.id]=row
    return list(result.values())


def learner_materials(db,value,course_id):
    rows=[]
    for workspace in authorized_workspaces(db,value,site_course_id=course_id):
        publication=db.get(CoursePublication,workspace.published_id)
        if not publication or publication.sha256!=digest(publication.content):raise HTTPException(503,'Не удалось проверить публикацию уроков')
        # A soft reference or object key never becomes a public delivery URL.
        lessons=[{'id':lesson['id'],'title':lesson['title'],'text':lesson['text'],'resources':[
            {'asset_id':resource['asset_id'],'title':resource['title'],'content_type':resource['content_type'],'byte_size':resource['byte_size']} for resource in lesson['resources']]} for lesson in publication.content['lessons']]
        rows.append({'workspace_id':workspace.id,'publication_id':publication.id,'title':publication.content['title'],'introduction':publication.content['introduction'],'lessons':lessons})
        from app.lesson_bookmarks import get as bookmark
        for lesson in lessons:
            for resource in lesson['resources']:
                if resource['content_type'].startswith(('video/','audio/')):
                    resource['bookmark']=bookmark(db,value,workspace.id,publication.id,lesson['id'],resource['asset_id'])
    return {'items':rows}


def learner_resource(db,value,workspace_id,publication_id,lesson_id,asset_id):
    workspace=next(iter(authorized_workspaces(db,value,workspace_id=workspace_id)),None)
    if not workspace:raise HTTPException(404,'Материал курса недоступен')
    publication=db.get(CoursePublication,publication_id)
    if not publication or publication.workspace_id!=workspace.id or publication.sha256!=digest(publication.content):raise HTTPException(404,'Публикация не найдена')
    reference=next((ref for lesson in publication.content['lessons'] if lesson['id']==lesson_id for ref in lesson['resources'] if ref['asset_id']==asset_id),None)
    if not reference:raise HTTPException(404,'Материал урока не найден')
    return workspace.project_id,reference


def fetch_original(pid,reference):
    from app import signal_media
    try:
        metadata=signal_media.catalog_request(pid,asset_id=reference['asset_id'])
        if metadata.get('status') not in {'ready','archived'}:raise HTTPException(409,'Материал больше недоступен для выдачи')
        if metadata.get('project_id')!=pid or metadata.get('asset_id')!=reference['asset_id'] or metadata.get('sha256')!=reference['sha256']:
            raise HTTPException(409,'Оригинал материала не совпадает с опубликованным')
        result=signal_media.fetch_asset_bytes(reference['asset_id'],profile='original')
    except signal_media.SignalMediaError as exc:raise HTTPException(503,'Материал временно недоступен') from exc
    if len(result.data)>64*1024*1024 or hashlib.sha256(result.data).hexdigest()!=reference['sha256']:raise HTTPException(503,'Не удалось подтвердить содержимое материала')
    return result.data,reference['content_type']
