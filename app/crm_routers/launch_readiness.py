from typing import Literal
from fastapi import APIRouter,Depends
from app import crm_deps as deps,launch_readiness as service
from app.crm_service import project_access,audit

router=APIRouter()

@router.get("/projects/{pid}/launch-readiness")
def readiness(pid:str,admin=Depends(deps.crm_actor)):
    with deps.Session() as db:
        project_access(db,admin,pid)
        return service.readiness(db,pid)

class Bootstrap(deps.Body):
    operation:Literal["preview","commit"]="preview"
    source_hash:str=""

@router.post("/projects/{pid}/launch/bootstrap")
def bootstrap(pid:str,body:Bootstrap,admin=Depends(deps.crm_actor)):
    deps.staff_owner(admin)
    with deps.Session.begin() as db:
        project_access(db,admin,pid)
        result=service.bootstrap(db,pid,admin.telegram_id,body.operation,body.source_hash)
        if body.operation=="commit":audit(db,admin,"launch.drafts_imported",project_id=pid,source_hash=result["source_hash"],created=result["created"])
        return result
