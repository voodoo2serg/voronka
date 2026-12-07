"""Deterministic host tools. Model proposals never supply identity, roles or arbitrary URLs."""
from fastapi import APIRouter,Depends
from pydantic import Field

from app.crm_deps import Body,Session,crm_actor
from app.crm_service import project_access
from app.crm_routers.campaigns import CampaignBody,add_campaign,preview_campaign

router=APIRouter()


class PrepareCampaign(Body):
    request_id:str=Field(pattern=r'^[a-f0-9-]{36}$')
    title:str=Field(default='',max_length=200)
    text:str=Field(default='',max_length=4000)
    connection_id:str|None=Field(default=None,max_length=36)
    profile_ids:list[str]=Field(default_factory=list,max_length=500)


@router.post('/projects/{pid}/assistant/prepare-campaign')
def prepare_campaign(pid:str,body:PrepareCampaign,admin=Depends(crm_actor)):
    with Session() as db:project_access(db,admin,pid)
    missing=[]
    if not body.profile_ids:missing.append({'field':'profile_ids','label':'Выберите получателей','section':'contacts'})
    if not body.connection_id:missing.append({'field':'connection_id','label':'Выберите подключение для отправки','section':'campaigns'})
    if not body.title.strip():missing.append({'field':'title','label':'Укажите тему','section':'campaigns'})
    if not body.text.strip():missing.append({'field':'text','label':'Подготовьте текст','section':'campaigns'})
    if missing:return {'state':'needs_input','missing':missing,'object':None,'sent':False,'path':'/crm/?project='+pid+'#campaigns'}
    row=add_campaign(pid,CampaignBody(**body.model_dump()),admin)
    preview=preview_campaign(row['id'],admin=admin)
    return {'state':'prepared','object':{'id':row['id'],'kind':'campaign','path':'/crm/?project='+pid+'&campaign='+row['id']+'#campaigns'},
        'preview':{'total':preview['total'],'eligible':preview['eligible']},'sent':False,'executed':False}
