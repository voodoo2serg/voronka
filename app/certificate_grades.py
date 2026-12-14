"""Format the authoritative OpenOlat course total; no parallel gradebook."""
from decimal import Decimal,ROUND_HALF_UP,ROUND_DOWN,InvalidOperation
import os
from fastapi import HTTPException
from sqlalchemy import select
from app.crm_models import OidcLink
from app.crm_routers.course_calendar import bridge


def subject_for(db,profile):
    issuer=(os.getenv('ACCESS_ADMIN_ISSUER') or os.getenv('OIDC_ISSUER') or os.getenv('KEYCLOAK_ISSUER') or '').rstrip('/')
    if not issuer:raise HTTPException(503,'Не настроен единый учебный вход')
    links=list(db.scalars(select(OidcLink).where(OidcLink.person_id==profile.person_id,OidcLink.provisioning_status=='linked',OidcLink.issuer==issuer)))
    subjects={row.subject for row in links}
    if not profile.person_id or len(subjects)!=1:raise HTTPException(409,'Сначала свяжите участника с единым учебным аккаунтом')
    return next(iter(subjects))


def from_lms(db,admin,pid,cid,profile,template):
    policy=template.get('grade_policy')
    if not policy:raise HTTPException(409,'В шаблоне не настроен итоговый балл из LMS')
    value=bridge(admin,pid,cid,'academic',{'subject':subject_for(db,profile)})
    return format_grade(value,policy)


def format_grade(value,policy):
    if not policy:raise HTTPException(409,'В шаблоне не настроена шкала итогового балла')
    if value.get('available') is not True:raise HTTPException(409,value.get('reason') or 'Оценка из LMS пока недоступна')
    if value.get('completed') is not True:raise HTTPException(409,'Итог курса ещё не подтверждён в LMS')
    if value.get('source')!='openolat_rest' or not isinstance(value.get('source_revision'),str):raise HTTPException(503,'Не удалось подтвердить источник оценки')
    try:score=Decimal(str(value.get('score_percent')))
    except (InvalidOperation,ValueError,TypeError):raise HTTPException(503,'Некорректная шкала LMS') from None
    if not score.is_finite() or not 0<=score<=100:raise HTTPException(503,'Некорректная шкала LMS')
    rounding=ROUND_HALF_UP if policy['rounding']=='half_up' else ROUND_DOWN
    grade=(score*Decimal(policy['scale'])/100).quantize(Decimal(1).scaleb(-policy['decimals']),rounding=rounding)
    text=format(grade,'f')+' / '+str(policy['scale'])
    evidence={'source':'openolat_rest','source_revision':value['source_revision'],'fetched_at':value['fetched_at'],
        'score_percent':str(score),'policy':policy,'formula':'OpenOlat course total → output scale; certificate-grade/1'}
    return text,evidence


def collect(db,admin,pid,cid,profile_ids):
    from app.crm_service import get_profile
    subjects={};errors={}
    for profile_id in set(profile_ids):
        try:
            profile=get_profile(db,admin,profile_id)
            if profile.project_id!=pid:raise HTTPException(404,'Человек относится к другому проекту')
            subjects[profile_id]=subject_for(db,profile)
        except HTTPException as exc:errors[profile_id]=str(exc.detail)
    values=bridge(admin,pid,cid,'academic_batch',{'subjects':list(set(subjects.values()))}) if subjects else {'items':{}}
    return {pid:values['items'].get(subject,{'available':False,'reason':'Результат из LMS не найден'}) for pid,subject in subjects.items()}|{pid:{'available':False,'reason':reason} for pid,reason in errors.items()}
