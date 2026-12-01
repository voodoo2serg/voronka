"""Read-only launch checks and an explicit, owner-only import into CRM drafts."""
import json
from pathlib import Path
from sqlalchemy import select
from fastapi import HTTPException
from app import catalog
from app.catalog_models import CatalogRevision,CatalogPublication
from app.crm_models import Product,IntegrationOutbox,ProjectCourse,ConnectionVault
from app.db import Project
from app.crm_service import uid

def seed():
    return json.loads((Path(__file__).parent/"launch_bootstrap.json").read_text(encoding="utf8"))

def bootstrap(db,pid,actor,operation,expected_hash=""):
    source=seed()
    digest=catalog.digest(source)
    existing=list(db.scalars(select(Product).where(Product.project_id==pid)))
    missing=[item for item in source["items"] if not any(
        (p.config or {}).get("launch_bootstrap_key")==item["key"] or p.name==item["service"]["name"] for p in existing)]
    if operation=="commit":
        if expected_hash!=digest:
            raise HTTPException(409,"Источник изменился. Сначала откройте предварительный просмотр")
        db.scalar(select(Project).where(Project.id==pid).with_for_update())
        # Repeat under the project lock: concurrent clicks cannot duplicate drafts.
        existing=list(db.scalars(select(Product).where(Product.project_id==pid)))
        missing=[item for item in missing if not any(
            (p.config or {}).get("launch_bootstrap_key")==item["key"] or p.name==item["service"]["name"] for p in existing)]
        for item in missing:
            revision=catalog.save_revision(db,pid,actor,catalog.ServiceSpec(**item["service"]))
            product=db.get(Product,revision.product_id)
            product.config={**(product.config or {}),"launch_bootstrap_key":item["key"],"source":source["source"]}
    return {"source":source["source"],"source_hash":digest,"items":missing,
            "created":len(missing) if operation=="commit" else 0,"published":False}

def readiness(db,pid):
    revisions=list(db.scalars(select(CatalogRevision).where(CatalogRevision.project_id==pid).order_by(CatalogRevision.version.desc(),CatalogRevision.created_at.desc())))
    latest={}
    for row in revisions:latest.setdefault(row.product_id,row)
    rows=list(latest.values())
    active=db.scalar(select(CatalogPublication).where(CatalogPublication.project_id==pid,CatalogPublication.state=="active"))
    ack=db.scalar(select(IntegrationOutbox.id).where(IntegrationOutbox.event_id=="catalog:"+active.id,
        IntegrationOutbox.state=="sent")) if active else None
    services=bool(rows) and all(r.payload.get("description") and r.payload.get("duration") and
        (r.payload.get("price_type")=="free" or r.payload.get("price_minor",0)>0) for r in rows)
    course_specs=[r.payload for r in rows if r.payload.get("kind")=="course"]
    courses=bool(course_specs) and all(s.get("lms_course_id") and s.get("site_course_id") and s.get("starts_at") for s in course_specs)
    documents=[r.payload for r in rows if "документ" in r.payload.get("name","").lower()]
    folders=not documents or all(s.get("document_resource") for s in documents)
    shop=False
    try:
        from app.yookassa_connections import public
        for row in db.scalars(select(ConnectionVault).where(ConnectionVault.type=="yookassa")):
            info=public(row)
            if info["current"] and info["active"] and info["check"].get("state")=="ready":
                shop=True
    except HTTPException:
        pass
    def step(key,label,state,href):
        return {"key":key,"label":label,"state":state,"href":href}
    steps=[
        step("service","Услуги, цены и сроки","ready" if services else "missing","#products"),
        step("publication","Прайс и оферта на сайте","ready" if active and ack else "missing","#products"),
        step("shop","Проверка магазина","ready" if shop else "missing","#payments"),
        step("mail","Письмо после оплаты","unverified","https://signal.vodopetov.ru/app/?view=regulations"),
        step("course","Курс и дата начала","unverified" if courses else "missing","#overview"),
        step("documents","Выбранная папка документов","unverified" if documents and folders else "missing" if documents else "not_required","#products"),
        step("certificate","Условия выдачи сертификата","unverified","/crm/help/course-launch/#certificate")
    ]
    return {"ready":False,"steps":steps,"can_bootstrap":not rows,
        "note":"Проверки обучения, правила письма и выдачи сертификата требуют подтверждения в соответствующем сервисе."}
