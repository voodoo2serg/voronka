"""Business checks for scoped counts, preferences and reversible list cleanup."""
import os
os.environ.setdefault('DATABASE_URL','sqlite://')
os.environ.setdefault('REDIS_URL','redis://localhost:6379/0')
import pytest
from sqlalchemy import select
from test_crm import crm, contact, order, product
from test_operational import system
from app.crm_models import Profile, Person, Order
from app.db import Admin

@pytest.fixture
def workspace(crm,monkeypatch):
    from app.crm_routers import workspace as routes
    monkeypatch.setattr(routes,'Session',crm.db)
    return crm

def test_preferences_are_personal_versioned_and_never_roles(workspace):
    c=workspace.client
    value=c.get('/api/crm/workspace/preferences').json()
    assert value['revision']==0
    body={**value['value'],'revision':0,'theme':'night','assistant':'pinned','project_id':'p'}
    r=c.put('/api/crm/workspace/preferences',json=body)
    assert r.status_code==200,r.text
    assert r.json()['revision']==1
    assert c.get('/api/crm/workspace/preferences').json()['value']['theme']=='night'
    assert c.put('/api/crm/workspace/preferences',json=body).status_code==409
    assert c.put('/api/crm/workspace/preferences',json={**body,'role':'owner'}).status_code==422

def test_archive_keeps_order_person_and_other_project(workspace):
    a=contact(workspace,email='synthetic@example.test');o=order(workspace,a,product(workspace))
    with workspace.db.begin() as db:
        original=db.get(Profile,a['id']);person=original.person_id
        db.add(Profile(id='other-membership',project_id='secret',contact_id=original.contact_id,person_id=person,name='Та же участница',email='synthetic@example.test'))
    r=workspace.client.post('/api/crm/workspace/people/membership',json={'items':[{'id':a['id'],'revision':a['revision']}],'archived':True})
    assert r.status_code==200,r.text
    assert workspace.client.get('/api/crm/projects/p/contacts').json()['total']==0
    assert workspace.client.get('/api/crm/workspace/people?project_id=p&archived=true').json()['total']==1
    with workspace.db() as db:
        assert db.get(Order,o['id']) is not None
        assert db.get(Profile,'other-membership').extra.get('workspace_archived') is None
        assert db.get(Person,person) is not None
    assert workspace.client.post('/api/crm/workspace/people/membership',json={'items':[{'id':a['id'],'revision':a['revision']}]}).status_code==409

def test_unique_people_and_unassigned_cabinet_person(workspace):
    a=contact(workspace)
    with workspace.db.begin() as db:
        p=db.get(Profile,a['id'])
        db.add(Profile(id='second-profile',project_id='secret',contact_id=p.contact_id,person_id=p.person_id,name=p.name))
        db.add(Person(id='unassigned-person',display_name='Без проекта'))
    data=workspace.client.get('/api/crm/workspace/people').json()
    assert data['total']==2
    assert any(r['id'] is None and r['person_id']=='unassigned-person' for r in data['items'])
    counts=workspace.client.get('/api/crm/workspace/summary').json()
    assert counts['people']==2

def test_foreign_project_and_preferences_are_not_exposed(workspace):
    contact(workspace)
    c=workspace.client
    assert c.post('/api/crm/staff',json={'login':'limited-r2','password':'synthetic-password-123','project_ids':['secret']}).status_code==200
    login=c.post('/api/crm/login',json={'login':'limited-r2','password':'synthetic-password-123'})
    c.headers['Authorization']='Bearer '+login.json()['token']
    assert c.get('/api/crm/workspace/summary?project_id=p').status_code==404
    assert c.get('/api/crm/workspace/people?project_id=p').status_code==404
    assert c.get('/api/crm/workspace/preferences').json()['revision']==0
    assert c.get('/api/crm/workspace/people?unassigned=true').status_code==403


def test_import_batch_cleanup_preserves_preexisting_people(workspace):
    old=contact(workspace,email='before@example.test')
    new=contact(workspace,email='imported@example.test')
    with workspace.db.begin() as db:
        row=db.get(Profile,new['id']);row.extra={**(row.extra or {}),'import_batch':'batch-r2'}
    selected=workspace.client.get('/api/crm/workspace/people?project_id=p&batch_id=batch-r2').json()
    assert selected['total']==1 and selected['items'][0]['id']==new['id']
    assert workspace.client.get('/api/crm/projects/p/contacts?import_batch=batch-r2').json()['total']==1
    result=workspace.client.post('/api/crm/workspace/people/membership',json={'items':[{'id':new['id'],'revision':new['revision']}],'archived':True})
    assert result.status_code==200
    remaining=workspace.client.get('/api/crm/projects/p/contacts').json()
    assert remaining['total']==1 and remaining['items'][0]['id']==old['id']


def test_0023_frozen_schema_and_business_records_preserved(workspace):
    import importlib.util
    from sqlalchemy import inspect
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from app.workspace_models import WorkspacePreference,LearnerRead
    a=contact(workspace);o=order(workspace,a,product(workspace))
    with workspace.db.kw['bind'].begin() as connection:
        for model in [WorkspacePreference,LearnerRead]:model.__table__.drop(connection)
        spec=importlib.util.spec_from_file_location('r2_frozen_migration','migrations/versions/0023_workspace_preferences.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        with Operations.context(MigrationContext.configure(connection)):
            module.upgrade()
            for model in [WorkspacePreference,LearnerRead]:
                assert {c.name for c in model.__table__.columns}=={c['name'] for c in inspect(connection).get_columns(model.__tablename__)}
            module.downgrade()
            module.upgrade()
            connection.execute(WorkspacePreference.__table__.insert().values(staff_id=123,revision=1,value={'theme':'night'}))
            with pytest.raises(RuntimeError):module.downgrade()
    with workspace.db() as db:assert db.get(Order,o['id']) is not None
