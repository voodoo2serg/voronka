from fastapi import APIRouter,Depends,HTTPException,Query
from pydantic import Field
from sqlalchemy import select,or_,func
from app.crm_deps import Body,Session,crm_actor
from app.crm_service import project_access,assigned_profile_filter,audit,uid
from app.crm_models import Profile,IntegrationInbox
from app.db import Project
from app import course_workspace,course_certificates as service,course_launch
from app import certificate_delivery
from app.crm_routers.course_workspace import require_editor
import json
import httpx
from fastapi.responses import Response

router=APIRouter()


@router.get('/projects/{pid}/courses/{course_id}/certificates/{certificate_id}/pdf')
def certificate_pdf(pid:str,course_id:str,certificate_id:str,admin=Depends(crm_actor)):
    with Session() as db:
        project_access(db,admin,pid);course_workspace.binding(db,pid,course_id)
        row=db.get(IntegrationInbox,certificate_id)
        if not row or row.source!='certificates' or row.state!='issued' or row.payload.get('project_id')!=pid or row.payload.get('course_id')!=course_id:raise HTTPException(404,'Сертификат не найден')
        from app.crm_service import get_profile
        get_profile(db,admin,row.profile_id)
        from app.privacy_guard import assert_allowed
        if row.payload.get('email'):assert_allowed(db,email=row.payload['email'])
        body={'certificate':course_launch.certificate_public(row),'email':row.payload.get('email','')}
    from app import integrations
    url=integrations._url(integrations.DEST_SOLO);secret=integrations._secret(integrations.DEST_SOLO)
    if not url or len(secret or '')<32:raise HTTPException(503,'Сайт для подготовки PDF пока не подключён')
    url=url.split('/api/')[0].rstrip('/')+'/api/integrations/certificates/render'
    raw=json.dumps(body,ensure_ascii=False,separators=(',',':')).encode()
    try:
        with httpx.Client(timeout=30,follow_redirects=False) as client,client.stream('POST',url,content=raw,headers=integrations.delivery_headers(integrations.DEST_SOLO,secret,raw,'certificate-pdf:'+certificate_id)) as response:
            if response.status_code!=200 or response.headers.get('content-type','').split(';')[0]!='application/pdf':raise HTTPException(503,'Не удалось подготовить PDF; повторите позже')
            data=bytearray()
            for chunk in response.iter_bytes():
                data.extend(chunk)
                if len(data)>16*1024*1024:raise HTTPException(503,'PDF превышает допустимый размер')
    except httpx.HTTPError:raise HTTPException(503,'Сайт временно недоступен; сертификат сохранён') from None
    return Response(bytes(data),media_type='application/pdf',headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff','Content-Disposition':'attachment; filename=solo-pr-certificate.pdf'})


class Batch(Body):
    request_id:str=Field(pattern=r'^[a-f0-9-]{36}$')
    publication_id:str=Field(min_length=1,max_length=36)
    template_id:str=Field(min_length=1,max_length=64)
    profile_ids:list[str]=Field(min_length=1,max_length=200)
    full_names:dict[str,str]=Field(default_factory=dict,max_length=200)
    grades:dict[str,str]=Field(default_factory=dict,max_length=200)
    confirm_completion:bool=False
    send_email:bool=False
    use_lms_grade:bool=False
    telegram_connection_id:str=Field(default='',max_length=36)


@router.get('/projects/{pid}/courses/{course_id}/certificate-candidates')
def candidates(pid:str,course_id:str,q:str=Query(default='',max_length=200),offset:int=Query(default=0,ge=0),limit:int=Query(default=50,ge=1,le=100),admin=Depends(crm_actor)):
    with Session() as db:
        project_access(db,admin,pid);course_workspace.binding(db,pid,course_id)
        query=select(Profile).where(Profile.project_id==pid,assigned_profile_filter(admin))
        if q:
            escaped=q.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')
            query=query.where(or_(Profile.name.ilike('%'+escaped+'%',escape='\\'),Profile.email.ilike('%'+escaped+'%',escape='\\')))
        total=db.scalar(select(func.count()).select_from(query.subquery()))
        rows=list(db.scalars(query.order_by(Profile.name,Profile.id).offset(offset).limit(limit)))
        items=[]
        for profile in rows:
            prior=service.prior_certificate(db,profile.person_id,course_id) if profile.person_id else None
            visible=prior and prior.payload.get('project_id')==pid
            items.append({'profile_id':profile.id,'name':profile.name,'email':profile.email,'full_name':prior.payload['full_name'] if visible else profile.name,
                'grade':prior.payload.get('grade') if visible else None,
                'native_eligible':service.native_eligible(db,profile,course_id),'certificate_id':prior.id if visible else None,
                'certificate_state':prior.state if visible else None,'delivery_state':service.delivery_state(db,prior) if visible else 'not_requested',
                'telegram_deliveries':certificate_delivery.state(db,prior) if visible else []})
        return {'total':total,'items':items,'offset':offset,'limit':limit}


@router.post('/projects/{pid}/courses/{course_id}/certificates/issue')
def issue_batch(pid:str,course_id:str,body:Batch,admin=Depends(crm_actor)):
    require_editor(admin)
    if body.use_lms_grade and body.grades:raise HTTPException(422,'Выберите либо баллы LMS, либо ручные оценки')
    for key,value in body.full_names.items():
        if key not in body.profile_ids or len(value)>150:raise HTTPException(422,'Проверьте ФИО выбранных людей')
    for key,value in body.grades.items():
        if key not in body.profile_ids or len(value)>30 or any(not(c.isdigit() or c in ',. /%-') for c in value):raise HTTPException(422,'Проверьте указанные баллы')
    excluded=({'use_lms_grade'} if not body.use_lms_grade else set())|({'telegram_connection_id'} if not body.telegram_connection_id else set())
    digest=course_workspace.digest(body.model_dump(exclude=excluded));key=str(admin.telegram_id)+':'+pid+':'+body.request_id
    grade_records={}
    if body.use_lms_grade:
        from app.certificate_grades import collect
        with Session() as db:
            project_access(db,admin,pid)
            previous=db.scalar(select(IntegrationInbox).where(IntegrationInbox.source=='course-certificate-batch',IntegrationInbox.event_key==key))
            if previous:
                if previous.payload['sha256']!=digest:raise HTTPException(409,'Этот запрос уже использован для другой выдачи')
                return previous.payload['result']
            publication=service.current_publication(db,pid,course_id,body.publication_id)
            template=next((t for t in publication.content['templates'] if t['id']==body.template_id),None)
            if not template or not template.get('grade_policy'):raise HTTPException(409,'В шаблоне не настроен итоговый балл из LMS')
            missing=[]
            for profile_id in body.profile_ids:
                profile=db.get(Profile,profile_id)
                if not profile or profile.project_id!=pid or not profile.person_id or not service.prior_certificate(db,profile.person_id,course_id):missing.append(profile_id)
            grade_records=collect(db,admin,pid,course_id,missing) if missing else {}
    with Session.begin() as db:
        project_access(db,admin,pid);db.scalar(select(Project).where(Project.id==pid).with_for_update())
        previous=db.scalar(select(IntegrationInbox).where(IntegrationInbox.source=='course-certificate-batch',IntegrationInbox.event_key==key))
        if previous:
            if previous.payload['sha256']!=digest:raise HTTPException(409,'Этот запрос уже использован для другой выдачи')
            return previous.payload['result']
        publication=service.current_publication(db,pid,course_id,body.publication_id)
        template=next((t for t in publication.content['templates'] if t['id']==body.template_id),None)
        if not template:raise HTTPException(404,'Шаблон не найден в опубликованной редакции')
        results=[]
        for profile_id in dict.fromkeys(body.profile_ids):
            try:
                with db.begin_nested():
                    grade=body.grades.get(profile_id) or None;grade_evidence=None
                    profile=db.get(Profile,profile_id)
                    existing=service.prior_certificate(db,profile.person_id,course_id) if profile and profile.person_id else None
                    if body.use_lms_grade and not existing:
                        from app.certificate_grades import format_grade
                        grade,grade_evidence=format_grade(grade_records.get(profile_id,{'available':False}),template['grade_policy'])
                    row,duplicate=service.issue_one(db,admin,pid,course_id,publication,template,profile_id,
                        body.full_names.get(profile_id),grade,body.confirm_completion,grade_evidence=grade_evidence)
                    delivery_error=None
                    if body.send_email:
                        try:service.queue_email(db,row)
                        except HTTPException as exc:delivery_error=exc.detail
                    telegram=None
                    if body.telegram_connection_id:
                        from app.certificate_delivery import queue_telegram
                        try:telegram=queue_telegram(db,admin,row,body.telegram_connection_id)
                        except HTTPException as exc:delivery_error=(str(delivery_error)+'; ' if delivery_error else '')+str(exc.detail)
                    results.append({'profile_id':profile_id,'certificate_id':row.id,'number':row.payload['number'],'state':'issued','duplicate':duplicate,
                        'delivery_state':service.delivery_state(db,row),'delivery_error':delivery_error,'telegram_delivery':telegram})
            except HTTPException as exc:results.append({'profile_id':profile_id,'state':'not_issued','reason':exc.detail})
        result={'items':results,'issued':sum(row['state']=='issued' for row in results),'not_issued':sum(row['state']!='issued' for row in results),'sent':False}
        db.add(IntegrationInbox(id=uid(),source='course-certificate-batch',event_key=key,kind='certificate.batch',payload={'sha256':digest,'result':result}))
        audit(db,admin,'course_certificates.issued',course_id=course_id,publication_id=publication.id,count=result['issued'],manual_confirmation=body.confirm_completion,email_requested=body.send_email)
        return result
