"""Staff course/lesson editor; publishing pins existing private originals."""
from fastapi import APIRouter,Depends,HTTPException
import json
from sqlalchemy import select
from pydantic import Field
from app.crm_deps import Body,Session,crm_actor
from app.crm_service import project_access,audit,uid
from app.db import Project,now
from app import course_workspace as service
from app.learning_workspace_models import CourseWorkspace,CoursePublication

router=APIRouter()


class Save(Body):
    expected_revision:int=Field(ge=0)
    content:service.CourseContent


class Publish(Body):
    expected_revision:int=Field(ge=1)


def require_editor(admin):
    if admin.role not in {'owner','editor'}:raise HTTPException(403,'Для изменения курса нужны права администратора')


@router.get('/projects/{pid}/courses/{course_id}/workspace')
def get_workspace(pid:str,course_id:str,admin=Depends(crm_actor)):
    with Session() as db:
        project_access(db,admin,pid);binding=service.binding(db,pid,course_id)
        row=db.scalar(select(CourseWorkspace).where(CourseWorkspace.project_id==pid,CourseWorkspace.course_id==course_id))
        return service.serialize(db,row,binding.label or 'Курс')


@router.put('/projects/{pid}/courses/{course_id}/workspace')
def save_workspace(pid:str,course_id:str,body:Save,admin=Depends(crm_actor)):
    require_editor(admin)
    content=body.content.model_dump()
    if len(json.dumps(content,ensure_ascii=False,separators=(',',':')).encode())>600000:raise HTTPException(422,'Слишком много текста в одной программе. Сократите текст или вынесите подробности в файлы уроков.')
    for collection in ['lessons','templates']:
        if len({item['id'] for item in content[collection]})!=len(content[collection]):raise HTTPException(422,'Названия разделов должны иметь разные идентификаторы')
    with Session.begin() as db:
        project_access(db,admin,pid);service.binding(db,pid,course_id)
        db.scalar(select(Project).where(Project.id==pid).with_for_update())
        row=db.scalar(select(CourseWorkspace).where(CourseWorkspace.project_id==pid,CourseWorkspace.course_id==course_id).with_for_update())
        if (row.revision if row else 0)!=body.expected_revision:raise HTTPException(409,'Курс уже изменён. Сохраните свой текст и откройте актуальную версию.')
        if row and service.digest(row.draft)==service.digest(content):return service.serialize(db,row)
        if not row:row=CourseWorkspace(id=uid(),project_id=pid,course_id=course_id,revision=1,draft=content);db.add(row)
        else:row.draft=content;row.revision+=1;row.updated_at=now()
        db.flush();audit(db,admin,'course_workspace.saved',workspace_id=row.id,revision=row.revision)
        return service.serialize(db,row)


@router.post('/projects/{pid}/courses/{course_id}/workspace/publish')
def publish_workspace(pid:str,course_id:str,body:Publish,admin=Depends(crm_actor)):
    require_editor(admin)
    with Session.begin() as db:
        project_access(db,admin,pid);service.binding(db,pid,course_id)
        row=db.scalar(select(CourseWorkspace).where(CourseWorkspace.project_id==pid,CourseWorkspace.course_id==course_id).with_for_update())
        if not row or row.revision!=body.expected_revision:raise HTTPException(409,'Сначала сохраните актуальную версию курса')
        existing=db.scalar(select(CoursePublication).where(CoursePublication.workspace_id==row.id,CoursePublication.revision==row.revision))
        if existing:return service.serialize(db,row)
        if not row.draft['lessons'] and not row.draft['templates']:raise HTTPException(422,'Добавьте урок или шаблон сертификата')
        for lesson in row.draft['lessons']:
            if not lesson['text'].strip() and not lesson['resources']:raise HTTPException(422,'Добавьте текст или файл в урок «'+lesson['title']+'»')
        ident=uid();content=service.freeze_materials(pid,row.draft,ident)
        publication=CoursePublication(id=ident,workspace_id=row.id,revision=row.revision,content=content,sha256=service.digest(content),actor_id=admin.telegram_id)
        db.add(publication);db.flush();row.published_id=ident
        audit(db,admin,'course_workspace.published',workspace_id=row.id,publication_id=ident,revision=row.revision)
        return service.serialize(db,row)
