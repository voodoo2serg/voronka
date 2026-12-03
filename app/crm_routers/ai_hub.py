import os
from pathlib import Path
from fastapi import APIRouter,Depends,Request,Response
from fastapi.responses import FileResponse
from sqlalchemy import select
from app.crm_deps import crm_actor
from app.crm_models import Account,OidcLink
from app.crm_service import project_ids
from app.db import Project
from app import crm_deps
from app.auth import CRM_SESSION_COOKIE
from app import ai_hub_bridge as bridge
router=APIRouter(prefix='/api/crm/ai',tags=['AI Hub'])
def identity(request,admin):
 actor=bridge.actor_id('voronka',admin.telegram_id)
 with crm_deps.Session() as db:
  accounts=select(Account.id).where(Account.admin_id==admin.telegram_id)
  links=list(db.scalars(select(OidcLink).where(OidcLink.account_id.in_(accounts),OidcLink.provisioning_status=='linked',OidcLink.issuer==os.getenv('AI_HUB_IDENTITY_ISSUER',''))))
  if len(links)==1:actor=bridge.actor_id('voronka',admin.telegram_id,links[0].issuer,links[0].subject)
  scopes=[{'id':p.id,'name':p.name} for p in db.scalars(select(Project).where(Project.id.in_(project_ids(db,admin))))]
 credential=request.headers.get('authorization') or request.cookies.get(CRM_SESSION_COOKIE,'')
 return actor,credential,scopes
@router.get('/meta')
def metadata(request:Request,response:Response,admin=Depends(crm_actor)):
 response.headers['Cache-Control']='no-store'
 return bridge.metadata(*identity(request,admin))
@router.post('/request')
async def proxy(request:Request,response:Response,admin=Depends(crm_actor)):
 response.headers['Cache-Control']='no-store'
 actor,credential,scopes=identity(request,admin)
 return await bridge.proxy(request,await bridge.read_command(request),'voronka',actor,credential,scopes)
@router.get('/widget.js',include_in_schema=False)
def widget():return FileResponse(Path(__file__).resolve().parents[1]/'copilot.js',media_type='text/javascript',headers={'Cache-Control':'no-cache','X-Content-Type-Options':'nosniff'})
