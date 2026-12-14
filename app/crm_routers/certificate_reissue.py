"""An explicit new certificate record; neither the old payload nor its PDF changes."""
import copy
from fastapi import APIRouter,Depends,HTTPException
from pydantic import Field
from sqlalchemy import select
from app import crm_deps as deps,course_certificates as service,course_workspace,course_launch
from app.crm_models import IntegrationInbox,Profile
from app.crm_service import get_profile,project_access,uid,audit
from app.db import Project,now
from app.crm_routers.course_workspace import require_editor

router=APIRouter()


class Reissue(deps.Body):
    request_id:str=Field(pattern=r'^[a-f0-9-]{36}$')
    publication_id:str=Field(min_length=36,max_length=36)
    template_id:str=Field(min_length=1,max_length=64)
    full_name:str=Field(min_length=3,max_length=150)
    reason:str=Field(min_length=10,max_length=2000)
    grade:str|None=Field(default=None,max_length=30,pattern=r'^[\d,. /%-]*$')
    use_lms_grade:bool=False
    send_email:bool=False


@router.post('/projects/{pid}/courses/{cid}/certificates/{certificate_id}/reissue')
def reissue(pid:str,cid:str,certificate_id:str,body:Reissue,admin=Depends(deps.crm_actor)):
    require_editor(admin);digest=course_workspace.digest(body.model_dump());key='certificate-reissue:'+certificate_id+':'+body.request_id
    with deps.Session.begin() as db:
        project_access(db,admin,pid);db.scalar(select(Project).where(Project.id==pid).with_for_update())
        old=db.get(IntegrationInbox,certificate_id)
        if not old or old.source!='certificates' or old.payload.get('project_id')!=pid or old.payload.get('course_id')!=cid:raise HTTPException(404,'Сертификат не найден')
        profile=get_profile(db,admin,old.profile_id)
        if not course_launch.certificate_available(db,old):raise HTTPException(409,'Право на сертификат изменилось; переиздание недоступно')
        from app.privacy_guard import assert_allowed
        if profile.email:assert_allowed(db,email=profile.email)
        prior=db.scalar(select(IntegrationInbox).where(IntegrationInbox.source=='certificates',IntegrationInbox.event_key==key))
        if prior:
            if prior.payload.get('reissue_request_digest')!=digest:raise HTTPException(409,'Ключ уже использован для другого исправления')
            return {'certificate':course_launch.certificate_public(prior),'duplicate':True,'delivery_state':service.delivery_state(db,prior)}
        latest=service.prior_certificate(db,profile.person_id,cid)
        if not latest or latest.id!=old.id:raise HTTPException(409,'Уже есть более новое издание. Откройте актуальный сертификат.')
        publication=service.current_publication(db,pid,cid,body.publication_id)
        template=next((v for v in publication.content['templates'] if v['id']==body.template_id),None)
        if not template:raise HTTPException(404,'Шаблон не найден')
        grade=old.payload.get('grade') if body.grade is None else body.grade or None
        evidence=old.payload.get('grade_evidence') if body.grade is None else None
        if body.use_lms_grade:
            from app.certificate_grades import from_lms
            grade,evidence=from_lms(db,admin,pid,cid,profile,template)
        ident=uid();payload=copy.deepcopy(old.payload)
        for field in ['grade','grade_source','grade_evidence']:payload.pop(field,None)
        payload.update(certificate_id=ident,number='SOLO-'+ident[:8].upper(),full_name=service.full_name(body.full_name),
            issued_at=now().isoformat(),course_title=template.get('course_title') or publication.content['title'],
            template_snapshot={'publication_id':publication.id,'template_id':template['id'],'definition':copy.deepcopy(template)},
            actor_id=admin.telegram_id,reissued_from=old.id,reissue_reason=body.reason,reissue_request_digest=digest)
        if grade is not None:payload.update(grade=grade,grade_source='openolat_rest' if evidence else 'staff')
        if evidence:payload['grade_evidence']=evidence
        row=IntegrationInbox(id=ident,source='certificates',event_key=key,kind='certificate.reissued',state='issued',profile_id=profile.id,correlation_id=old.correlation_id,payload=payload)
        db.add(row);db.flush()
        from app.person_graph import record_interaction
        record_interaction(db,person_id=profile.person_id,project_id=pid,kind='certificate.reissued',direction='system',channel='document',source_service='solo_pr',external_event_key='certificate:'+ident,payload=course_launch.certificate_public(row))
        if body.send_email:service.queue_email(db,row)
        audit(db,admin,'certificate.reissued',previous_id=old.id,certificate_id=ident,reason=body.reason)
        return {'certificate':course_launch.certificate_public(row),'duplicate':False,'delivery_state':service.delivery_state(db,row)}
