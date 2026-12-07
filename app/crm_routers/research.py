"""One project view of immutable questionnaire intake; existing CMS remains editor."""
import csv
import io
import json
from typing import Literal

from fastapi import APIRouter,Depends,HTTPException,Query
from fastapi.responses import Response
from sqlalchemy import select

from app.crm_deps import Session,crm_actor
from app.crm_models import IntegrationInbox,Profile
from app.crm_service import project_access,manager_scope,assigned_profile_filter

router=APIRouter()


def answers(db,admin,pid,kind,study,q):
    visible=list(db.scalars(select(Profile).where(Profile.project_id==pid,assigned_profile_filter(admin))))
    by_person={p.person_id:p for p in visible if p.person_id}
    query=select(IntegrationInbox).where(IntegrationInbox.source.in_(['solo_pr_survey','crm_diagnostic_archive']),IntegrationInbox.payload['project_id'].as_string()==pid).order_by(IntegrationInbox.created_at.desc(),IntegrationInbox.id.desc()).limit(10001)
    source=list(db.scalars(query))
    if len(source)>10000:raise HTTPException(422,'Выборка слишком велика; требуется постраничная обработка архива')
    result=[]
    from app.diagnostic_archive import digest
    from app.research_display import prizma_answers
    from app.privacy_guard import assert_allowed
    for row in source:
        value=row.payload
        if value.get('project_id')!=pid:continue
        person=value.get('person_id');profile=by_person.get(person)
        if manager_scope(admin) and not profile:continue
        if row.source=='solo_pr_survey':
            if row.kind!='survey.completed' or kind=='prizma5':continue
            data={'id':value.get('response_id',row.event_key),'type':'survey','study_id':value.get('survey_id'),
                'title':value.get('survey',{}).get('title','Опрос'),'revision':value.get('revision'),
                'completed_at':value.get('completed_at'),'contact':value.get('contact',{}),
                'answers':value.get('answers',{}),'questions':value.get('survey',{}).get('questions',[]),
                'consent':{'status':'self_report','marketing':value.get('consents',{}).get('marketing')},
                'source':value.get('source',''),'versions':{}}
        else:
            if kind=='survey':continue
            report=value.get('report',{})
            if digest(report)!=value.get('sha256'):raise HTTPException(503,'Не удалось подтвердить целостность архива')
            deleted=db.scalar(select(IntegrationInbox.id).where(IntegrationInbox.source=='solo_pr_prisma',IntegrationInbox.event_key=='prisma5-delete:'+str(value.get('diagnostic_id'))))
            if deleted:continue
            submission=report.get('submission',{});fact=report.get('factAssessment') or {};calculation=(fact.get('calculation') or {}).get('result',{})
            data={'id':value.get('diagnostic_id'),'type':'prizma5','study_id':(report.get('study') or {}).get('code',''),
                'title':((report.get('study') or {}).get('content') or {}).get('title','ПРИЗМА 5'),'revision':(report.get('study') or {}).get('revision',''),
                'completed_at':value.get('completed_at'),'contact':submission.get('contact',{}),
                'answers':{k:v for k,v in submission.items() if k not in {'contact','consents'}},
                'source':value.get('cohort',''),'versions':{k:calculation.get(k) for k in ['questionnaireVersion','methodologyVersion','aggregationVersion']},
                'experimental':bool(calculation),'assessment':'fact' if calculation else 'self_assessment','display_answers':prizma_answers(report)}
        if study and data['study_id']!=study:continue
        email=(data['contact'].get('email') or '').strip()
        if email:
            try:assert_allowed(db,email=email)
            except HTTPException as exc:
                if exc.status_code==410:continue
                raise
        if q and q.lower() not in json.dumps([data['title'],data['contact']],ensure_ascii=False).lower():continue
        data.update(person_id=person,profile_id=profile.id if profile else None)
        result.append(data)
    return result


@router.get('/projects/{pid}/research/responses')
def research_responses(pid:str,kind:Literal['all','prizma5','survey']='all',study:str=Query(default='',max_length=100),q:str=Query(default='',max_length=200),offset:int=Query(default=0,ge=0),limit:int=Query(default=50,ge=1,le=200),admin=Depends(crm_actor)):
    with Session() as db:
        project_access(db,admin,pid);rows=answers(db,admin,pid,kind,study,q)
        return {'project_id':pid,'total':len(rows),'items':rows[offset:offset+limit],'offset':offset,'limit':limit}


@router.get('/projects/{pid}/research/export.csv')
def research_export(pid:str,kind:Literal['all','prizma5','survey']='all',study:str=Query(default='',max_length=100),q:str=Query(default='',max_length=200),admin=Depends(crm_actor)):
    with Session() as db:
        project_access(db,admin,pid);rows=answers(db,admin,pid,kind,study,q)
    output=io.StringIO();writer=csv.writer(output);writer.writerow(['Тип','Исследование','Версия','Дата','Имя','Email','Источник','Ответы','Версии методики'])
    def safe(v):
        value=str(v or '')
        return "'"+value if value.lstrip().startswith(('=','+','-','@')) or value.startswith(('\t','\r','\n')) else value
    for row in rows:
        writer.writerow([safe(v) for v in [row['type'],row['title'],row['revision'],row['completed_at'],row['contact'].get('name',''),row['contact'].get('email',''),row['source'],json.dumps(row['answers'],ensure_ascii=False),json.dumps(row['versions'],ensure_ascii=False)]])
    return Response(('\ufeff'+output.getvalue()).encode(),media_type='text/csv; charset=utf-8',headers={'Content-Disposition':'attachment; filename=research-responses.csv','Cache-Control':'private, no-store'})
