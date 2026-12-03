import os
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from sqlalchemy import select

from app import ai_hub_bridge as bridge, crm_deps
from app.auth import CRM_SESSION_COOKIE
from app.crm_deps import crm_actor
from app.crm_models import Account, OidcLink
from app.crm_service import project_ids
from app.db import Project

router = APIRouter(prefix="/api/crm/ai", tags=["AI Hub"])


def identity(request, admin):
    actor = bridge.actor_id("voronka", admin.telegram_id)
    with crm_deps.Session() as db:
        accounts = select(Account.id).where(Account.admin_id == admin.telegram_id)
        links = list(db.scalars(select(OidcLink).where(OidcLink.account_id.in_(accounts), OidcLink.provisioning_status == "linked", OidcLink.issuer == os.getenv("AI_HUB_IDENTITY_ISSUER", ""))))
        if len(links) == 1:
            actor = bridge.actor_id("voronka", admin.telegram_id, links[0].issuer, links[0].subject)
        scopes = [{"id": p.id, "name": p.name} for p in db.scalars(select(Project).where(Project.id.in_(project_ids(db, admin))))]
    credential = request.headers.get("authorization") or request.cookies.get(CRM_SESSION_COOKIE, "")
    return actor, credential, scopes


def capabilities(admin):
    if admin.role == "owner":
        return bridge.ADMIN_CAPS
    if admin.role == "manager":
        return (*bridge.BASE_CAPS, "memory.review")
    return bridge.BASE_CAPS


@router.get("/meta")
def metadata(request: Request, response: Response, admin=Depends(crm_actor)):
    response.headers["Cache-Control"] = "no-store"
    return {**bridge.metadata(*identity(request, admin), capabilities=capabilities(admin)), "management_url": "/api/crm/ai/admin"}


@router.post("/request")
async def proxy(request: Request, response: Response, admin=Depends(crm_actor)):
    response.headers["Cache-Control"] = "no-store"
    actor, credential, scopes = identity(request, admin)
    return await bridge.proxy(request, await bridge.read_command(request), "voronka", actor, credential, scopes, capabilities(admin))


@router.get("/widget.js", include_in_schema=False)
def widget():
    return FileResponse(Path(__file__).resolve().parents[1] / "copilot.js", media_type="text/javascript", headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"})


@router.get("/control.js", include_in_schema=False)
def control_script():
    return FileResponse(Path(__file__).resolve().parents[1] / "control.js", media_type="text/javascript", headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"})


@router.get("/admin", include_in_schema=False)
def admin_page(admin=Depends(crm_actor)):
    return HTMLResponse(bridge.admin_html("/api/crm/ai", "/crm/"), headers={"Cache-Control": "no-store"})


@router.post("/files", include_in_schema=False)
async def upload_file(request: Request, scope_id: str, admin=Depends(crm_actor)):
    actor, credential, scopes = identity(request, admin)
    result = await bridge.file_proxy(request, scope_id, None, "voronka", actor, credential, scopes, capabilities(admin))
    return JSONResponse(result.json(), headers={"Cache-Control": "no-store"})


@router.get("/files/{fid}", include_in_schema=False)
async def download_file(request: Request, fid: uuid.UUID, scope_id: str, admin=Depends(crm_actor)):
    actor, credential, scopes = identity(request, admin)
    result = await bridge.file_proxy(request, scope_id, fid, "voronka", actor, credential, scopes, capabilities(admin))
    return Response(result.content, media_type="application/octet-stream", headers={"Cache-Control": "no-store", "Content-Disposition": result.headers.get("content-disposition", "attachment"), "X-Content-Type-Options": "nosniff"})
