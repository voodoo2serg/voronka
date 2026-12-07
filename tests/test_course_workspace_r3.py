import hashlib
from types import SimpleNamespace
from uuid import uuid4
from sqlalchemy import select

from test_crm import crm,contact,order,product  # noqa:F401
from test_operational import system  # noqa:F401
from test_learner_cabinet import cabinet,send,OTHER  # noqa:F401
from app.crm_models import AccessGrant,Order,ProjectCourse
from app.learning_workspace_models import CoursePublication
import pytest

BASE='/api/crm/projects/p/courses/native-course/workspace'
FILE=b'%PDF-1.4\n% synthetic fixture only\n%%EOF'


def setup_course(crm,monkeypatch):
    with crm.db.begin() as db:
        db.add(ProjectCourse(id=str(uuid4()),project_id='p',course_id='native-course',label='Учебный курс'))
    calls=[]
    metadata={'asset_id':'lesson-file','project_id':'p','revision':0,'status':'ready','has_bytes':True,'content_type':'application/pdf','title':'Материал урока','byte_size':len(FILE),'sha256':hashlib.sha256(FILE).hexdigest()}
    def catalog(pid,*,asset_id,operation=None,**kwargs):
        calls.append((operation,asset_id))
        return {'id':'use'} if operation=='uses' else dict(metadata)
    monkeypatch.setattr('app.signal_media.catalog_request',catalog)
    monkeypatch.setattr('app.signal_media.fetch_asset_bytes',lambda *a,**kw:SimpleNamespace(data=FILE,content_type='application/pdf'))
    return metadata,calls


def content(text='Первый текст'):
    return {'title':'Практикум','introduction':'Как проходить обучение','lessons':[{'id':'one','title':'Первый урок','text':text,'resources':[{'asset_id':'lesson-file','revision':0}]}],'templates':[]}


def test_draft_conflict_publication_noop_and_immutable_history(crm,monkeypatch):
    metadata,calls=setup_course(crm,monkeypatch)
    assert crm.client.get(BASE).json()['revision']==0
    saved=crm.client.put(BASE,json={'expected_revision':0,'content':content()});assert saved.status_code==200,saved.text
    assert saved.json()['revision']==1 and saved.json()['published'] is None
    assert crm.client.put(BASE,json={'expected_revision':0,'content':content('Потерянный текст')}).status_code==409
    same=crm.client.put(BASE,json={'expected_revision':1,'content':content()});assert same.json()['revision']==1
    published=crm.client.post(BASE+'/publish',json={'expected_revision':1});assert published.status_code==200,published.text
    pid=published.json()['published']['id'];count=len(calls)
    assert crm.client.post(BASE+'/publish',json={'expected_revision':1}).json()['published']['id']==pid and len(calls)==count
    assert crm.client.put(BASE,json={'expected_revision':1,'content':content('Второй текст')}).status_code==200
    with crm.db() as db:
        rows=list(db.scalars(select(CoursePublication)));assert len(rows)==1 and rows[0].content['lessons'][0]['text']=='Первый текст'
    assert crm.client.get(BASE).json()['published']['id']==pid
    metadata['project_id']='secret'
    assert crm.client.post(BASE+'/publish',json={'expected_revision':2}).status_code==404
    assert crm.client.get('/api/crm/projects/secret/courses/native-course/workspace').status_code==404


def test_private_lesson_requires_native_grant_and_supports_ranges(cabinet,monkeypatch):
    metadata,_=setup_course(cabinet,monkeypatch)
    assert cabinet.client.put(BASE,json={'expected_revision':0,'content':content()}).status_code==200
    assert cabinet.client.post(BASE+'/publish',json={'expected_revision':1}).status_code==200
    student=contact(cabinet,name='Слушатель Тестовый',email='learner@example.test')
    purchase=order(cabinet,student,product(cabinet,amount=0,kind='course',config={'course_id':'native-course','site_course_id':'public-course'}))
    with cabinet.db.begin() as db:db.add(AccessGrant(id=str(uuid4()),order_id=purchase['id'],resource='native-course',capability='course.view',min_paid_percent=100))
    assert send(cabinet,'course_materials',course_id='public-course').json()['items']==[]
    assert send(cabinet,'claim_orders').status_code==200
    response=send(cabinet,'course_materials',course_id='public-course');assert response.status_code==200,response.text
    plan=response.json()['items'][0];assert plan['lessons'][0]['resources'][0]['title']=='Материал урока'
    fields={'workspace_id':plan['workspace_id'],'publication_id':plan['publication_id'],'lesson_id':'one','asset_id':'lesson-file'}
    assert send(cabinet,'course_material',subject=OTHER,**fields).status_code==404
    assert send(cabinet,'course_material',**{**fields,'asset_id':'foreign-file'}).status_code==404
    data=send(cabinet,'course_material',range='bytes=0-7',**fields)
    assert data.status_code==206 and data.content==FILE[:8]
    assert data.headers['content-range']==f'bytes 0-7/{len(FILE)}' and data.headers['cache-control']=='private, no-store'
    assert send(cabinet,'course_material',range='bytes=9999-',**fields).status_code==416
    assert send(cabinet,'course_material',range='bytes=0-1,4-5',**fields).status_code==416
    metadata['status']='archived'
    assert send(cabinet,'course_material',**fields).content==FILE
    metadata['status']='failed'
    assert send(cabinet,'course_material',**fields).status_code==409
    metadata['status']='archived'
    metadata['sha256']='0'*64
    assert send(cabinet,'course_material',**fields).status_code==409
    with cabinet.db.begin() as db:db.get(Order,purchase['id']).state='cancelled'
    assert send(cabinet,'course_material',**fields).status_code==404


def test_frozen_0024_preserves_business_data_and_refuses_destructive_downgrade(crm):
    import importlib.util
    from sqlalchemy import inspect
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from app.learning_workspace_models import CourseWorkspace
    from app.db import now
    purchase=order(crm,contact(crm),product(crm))
    with crm.db.kw['bind'].begin() as connection:
        for model in [CoursePublication,CourseWorkspace]:model.__table__.drop(connection)
        spec=importlib.util.spec_from_file_location('r3_course_migration','migrations/versions/0024_course_workspace.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        with Operations.context(MigrationContext.configure(connection)):
            module.upgrade()
            for model in [CourseWorkspace,CoursePublication]:assert {c.name for c in model.__table__.columns}=={c['name'] for c in inspect(connection).get_columns(model.__tablename__)}
            module.downgrade();module.upgrade()
            connection.execute(CourseWorkspace.__table__.insert().values(id='saved-course',project_id='p',course_id='native-course',revision=1,draft=content(),updated_at=now()))
            with pytest.raises(RuntimeError):module.downgrade()
    with crm.db() as db:assert db.get(Order,purchase['id']) is not None
