"""G3 stores an immutable inactive native Funnel/Version, never an Entry or Run."""

import html
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from app import crm_deps
from app.crm_deps import crm_actor
from app.crm_service import project_ids
from app.db import Admin, Funnel, Project, Version
from app.graph import validate_graph
from app.hub_builder_auth import authenticate
from app.hub_builder_models import (
    HubBuilderNonce as Nonce,
)
from app.hub_builder_models import (
    HubBuilderReceipt as Receipt,
)
from app.hub_builder_spec import compile_graph, digest, validate

router = APIRouter(tags=["AI Hub test Builder"])


def objects(db, r):
    f = db.get(Funnel, r.resource_id)
    v = db.get(Version, r.objects["version_id"])
    if not f or not v:
        raise HTTPException(409, "native_object_missing")
    return (
        f,
        v,
        digest(
            {
                "id": f.id,
                "name": f.name,
                "revision": f.revision,
                "draft": f.draft,
                "published": f.published_version_id,
                "connections": f.connection_ids,
                "version": v.graph,
            }
        ),
    )


def output(r):
    return {
        "operation_key": r.operation_key,
        "plan_hash": r.plan_hash,
        "state": r.state,
        "objects": r.objects,
        "fingerprint": r.fingerprint,
        "path": "/api/crm/ai-builder/objects/" + r.operation_key,
    }


@router.post("/internal/ai-hub/builder", include_in_schema=False)
async def effect(request: Request):
    with crm_deps.Session.begin() as db:
        body, native = await authenticate(request, db, Nonce)
        admin = db.get(Admin, int(native))
        if (
            not admin
            or not admin.active
            or admin.role not in {"owner", "editor"}
            or body["scope"] not in project_ids(db, admin)
        ):
            raise HTTPException(403, "native_actor_denied")
        project = db.scalar(
            select(Project).where(Project.id == body["scope"]).with_for_update()
        )
        if not project or project.status != "ai_hub_test":
            raise HTTPException(403, "synthetic_project_required")
        if body["operation"] == "capabilities":
            return {
                "contract": "g3-inactive-email-1",
                "create": True,
                "lookup": True,
                "compensate": True,
                "activate": False,
                "send": False,
            }
        r = db.get(Receipt, body["operation_key"])
        if r and (
            r.workspace != body["workspace"]
            or r.scope != project.id
            or r.actor != body["actor"]
            or r.plan_hash != body["plan_hash"]
        ):
            raise HTTPException(409, "receipt_scope_conflict")
        if body["operation"] == "lookup":
            if not r:
                raise HTTPException(404, "receipt_not_found")
            if objects(db, r)[2] != r.fingerprint:
                raise HTTPException(409, "native_version_changed")
            return output(r)
        if body["operation"] == "compensate":
            if not r:
                raise HTTPException(404, "receipt_not_found")
            f, v, current = objects(db, r)
            if current != r.fingerprint:
                raise HTTPException(409, "native_version_changed")
            if r.state != "compensated":
                f.name = "[Отменён] " + f.name[:140]
                f.revision += 1
                r.state = "compensated"
                db.flush()
                r.fingerprint = objects(db, r)[2]
            return output(r)
        try:
            payload = body["payload"]
            if set(payload) != {"spec", "signal"}:
                raise ValueError("signal_references_required")
            spec = validate(payload["spec"])
            source = payload["signal"]
            if (
                set(source) != {"set_id", "documents", "snapshots", "title"}
                or len(source["documents"]) != len(spec["steps"])
                or len(source["snapshots"]) != len(spec["steps"])
            ):
                raise ValueError("invalid_signal_references")
            for value in [source["set_id"], *source["documents"], *source["snapshots"]]:
                if str(uuid.UUID(value)) != value:
                    raise ValueError("invalid_native_reference")
            graph = compile_graph(spec)
            graph["hub_signal_set_id"] = source["set_id"]
            for i, step in enumerate(spec["steps"]):
                graph["nodes"][step["key"]].update(
                    signal_document_id=source["documents"][i],
                    signal_revision_id=source["snapshots"][i],
                    delivery_owner="signal",
                    runtime_supported=False,
                )
            validate_graph(graph)
        except (ValueError, TypeError, KeyError):
            raise HTTPException(422, "invalid_inactive_email_spec") from None
        if r:
            if r.payload_hash != digest(payload):
                raise HTTPException(409, "idempotency_conflict")
            if objects(db, r)[2] != r.fingerprint:
                raise HTTPException(409, "native_version_changed")
            return output(r)
        fid = str(uuid.uuid4())
        vid = str(uuid.uuid4())
        f = Funnel(
            id=fid,
            name=spec["title"],
            project_id=project.id,
            connection_ids=[],
            draft=graph,
            revision=1,
            published_version_id=None,
        )
        v = Version(id=vid, funnel_id=fid, graph=graph)
        db.add(f)
        db.flush()
        db.add(v)
        db.flush()
        r = Receipt(
            operation_key=body["operation_key"],
            workspace=body["workspace"],
            scope=project.id,
            actor=body["actor"],
            plan_hash=body["plan_hash"],
            payload_hash=digest(payload),
            resource_id=fid,
            objects={"funnel_id": fid, "version_id": vid, "title": spec["title"]},
            fingerprint="",
            state="draft",
            created=time.time(),
        )
        r.fingerprint = objects(db, r)[2]
        db.add(r)
        return output(r)


@router.get("/api/crm/ai-builder/objects/{key}", include_in_schema=False)
def inspect_object(key: str, admin=Depends(crm_actor)):
    with crm_deps.Session() as db:
        r = db.get(Receipt, key)
        if not r or r.scope not in project_ids(db, admin):
            raise HTTPException(404, "not_found")
        f, v, _ = objects(db, r)
        texts = [n["text"] for n in v.graph["nodes"].values() if n["type"] == "text"]
        body = "".join("<p>" + html.escape(x) + "</p>" for x in texts)
        return HTMLResponse(
            '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Учебная воронка</title><main style="max-width:760px;margin:32px auto;font:18px/1.6 system-ui;padding:16px"><h1>'
            + html.escape(f.name)
            + "</h1><p>Тестовая версия сохранена. Запуск отключён.</p>"
            + body
            + "</main>",
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )
