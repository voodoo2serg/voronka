"""Scoped staff bridge; schedule remains owned by the independent LMS database."""
import json,os
from uuid import uuid4
from urllib.parse import urlsplit
import httpx
from fastapi import APIRouter,Depends,HTTPException
from pydantic import Field
from app import crm_deps as deps, integrations, course_workspace
from app.crm_models import OidcLink,Account
from app.crm_service import project_access
from sqlalchemy import select

router=APIRouter()


def bridge(admin,pid,cid,operation,payload=None):
    with deps.Session() as db:
        project_access(db,admin,pid);course_workspace.binding(db,pid,cid)
        links=list(db.scalars(select(OidcLink).join(Account,Account.id==OidcLink.account_id).where(
            Account.admin_id==admin.telegram_id,OidcLink.provisioning_status=='linked')))
        issuer=(os.getenv('ACCESS_ADMIN_ISSUER') or os.getenv('OIDC_ISSUER') or os.getenv('KEYCLOAK_ISSUER') or '').rstrip('/')
        links=[row for row in links if row.issuer==issuer] if issuer else []
        if len(links)!=1:raise HTTPException(403,'Для управления расписанием войдите через единый аккаунт')
        identity={'issuer':links[0].issuer,'subject':links[0].subject}
    url=integrations._url(integrations.DEST_LMS);secret=integrations._secret(integrations.DEST_LMS)
    base=urlsplit(url)
    if not base.hostname or base.scheme not in {'http','https'} or base.username or base.password or len(secret)<32:
        raise HTTPException(503,'Учебный сервис пока не подключён')
    raw=json.dumps({'actor':identity,'project_id':pid,'course_id':cid,'operation':operation,'payload':payload or {}},separators=(',',':')).encode()
    headers=integrations.delivery_headers(integrations.DEST_LMS,secret,raw,'calendar:'+str(uuid4()))
    try:
        with httpx.Client(timeout=15,follow_redirects=False) as client:
            response=client.post(base.scheme+'://'+base.netloc+'/api/internal/course-calendar',content=raw,headers=headers)
    except httpx.HTTPError:raise HTTPException(503,'Расписание временно недоступно') from None
    if len(response.content)>1_000_000:raise HTTPException(503,'Ответ расписания слишком большой')
    try:value=response.json()
    except ValueError:raise HTTPException(503,'Не удалось получить расписание') from None
    if not isinstance(value,dict):raise HTTPException(503,'Не удалось получить расписание')
    if response.status_code>=400:
        raise HTTPException(response.status_code if response.status_code in {403,404,409,422} else 503,
            value.get('detail') if isinstance(value.get('detail'),str) else 'Не удалось сохранить расписание')
    return value


@router.get('/projects/{pid}/courses/{cid}/calendar')
def calendar(pid:str,cid:str,admin=Depends(deps.crm_actor)):
    return bridge(admin,pid,cid,'list')


@router.post('/projects/{pid}/courses/{cid}/calendar')
def create(pid:str,cid:str,body:dict,admin=Depends(deps.crm_actor)):
    deps.staff_owner(admin)
    if len(json.dumps(body))>10000:raise HTTPException(413,'Запрос слишком большой')
    return bridge(admin,pid,cid,'create',body)


@router.put('/projects/{pid}/courses/{cid}/calendar/{sid}')
def update(pid:str,cid:str,sid:str,body:dict,admin=Depends(deps.crm_actor)):
    deps.staff_owner(admin)
    if len(json.dumps(body))>10000 or len(sid)>36:raise HTTPException(422,'Проверьте занятие')
    return bridge(admin,pid,cid,'update',{'session_id':sid,'value':body})


@router.put('/projects/{pid}/courses/{cid}/video-provider')
def video(pid:str,cid:str,body:dict,admin=Depends(deps.crm_actor)):
    deps.staff_owner(admin)
    if len(json.dumps(body))>2000:raise HTTPException(413,'Запрос слишком большой')
    return bridge(admin,pid,cid,'provider',body)


@router.put('/projects/{pid}/courses/{cid}/video-jaas')
def jaas(pid:str,cid:str,body:dict,admin=Depends(deps.crm_actor)):
    deps.staff_owner(admin)
    if len(json.dumps(body))>30000:raise HTTPException(413,'Настройка слишком большая')
    return bridge(admin,pid,cid,'jaas_settings',body)


class RefreshResults(deps.Body):
    profile_ids:list[str]=Field(min_length=1,max_length=200)


@router.get('/projects/{pid}/courses/{cid}/links')
def course_links(pid:str,cid:str,admin=Depends(deps.crm_actor)):
    from app.catalog_models import CatalogPublication
    with deps.Session() as db:
        project_access(db,admin,pid);binding=course_workspace.binding(db,pid,cid)
        publication=db.scalar(select(CatalogPublication).where(CatalogPublication.project_id==pid,CatalogPublication.state=='active').order_by(CatalogPublication.version.desc()).limit(1))
        services=[]
        for item in publication.payload['items'] if publication else []:
            service=item['service']
            if service.get('lms_course_id')!=cid:continue
            services.append({'revision_id':item['id'],'name':service['name'],'price_minor':service.get('price_minor'),'currency':service.get('currency','RUB'),
                'price_type':service['price_type'],'site_course_id':service.get('site_course_id'),'publication_version':publication.version})
        title=binding.label or 'Курс'
    try:lms={'available':True,**bridge(admin,pid,cid,'course_links')}
    except HTTPException as exc:
        if exc.status_code not in {403,404,409,503}:raise
        lms={'available':False,'reason':str(exc.detail)}
    return {'course_id':cid,'title':title,'services':services,'lms':lms}


@router.post('/projects/{pid}/courses/{cid}/results/refresh')
def refresh_results(pid:str,cid:str,body:RefreshResults,admin=Depends(deps.crm_actor)):
    deps.staff_owner(admin)
    from app.certificate_grades import subject_for
    from app.crm_service import get_profile
    subjects={};items={}
    with deps.Session() as db:
        project_access(db,admin,pid);course_workspace.binding(db,pid,cid)
        for profile_id in set(body.profile_ids):
            profile=get_profile(db,admin,profile_id)
            if profile.project_id!=pid:raise HTTPException(404,'Человек относится к другому проекту')
            try:subjects[profile_id]=subject_for(db,profile)
            except HTTPException as exc:
                if exc.status_code!=409:raise
                items[profile_id]={'queued':False,'reason':str(exc.detail)}
    result=bridge(admin,pid,cid,'academic_refresh_batch',{'subjects':list(set(subjects.values()))}) if subjects else {'items':{}}
    for profile_id,subject in subjects.items():items[profile_id]=result['items'].get(subject,{'queued':False,'reason':'Результат запроса не получен'})
    return {'queued':sum(item.get('queued') is True for item in items.values()),'items':items}
