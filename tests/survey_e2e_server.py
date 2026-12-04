"""Local-only survey receiver fixture; never imported by the production app."""
import os

os.environ["DATABASE_URL"] = "sqlite://"
os.environ["REDIS_URL"] = "redis://127.0.0.1:1/0"
os.environ["PRISMA_CRM_SECRET"] = "survey-e2e-fixture-secret"
os.environ["PRISMA_PROJECT_IDS"] = "11111111-1111-1111-1111-111111111111"

from fastapi import FastAPI
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.crm_models import IntegrationInbox
from app.crm_routers import surveys
from app.db import Base, Project

engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
Base.metadata.create_all(engine)
factory = sessionmaker(engine, expire_on_commit=False)
surveys.Session = factory
with factory.begin() as db:
    db.add(Project(id=os.environ["PRISMA_PROJECT_IDS"], name="Survey E2E", goal="Test only"))
app = FastAPI()
app.include_router(surveys.router, prefix="/api/crm")


@app.get("/test/state")
def state():
    with factory() as db:
        return {"responses": db.scalar(select(func.count()).select_from(IntegrationInbox).where(IntegrationInbox.source == "solo_pr_survey"))}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=3197, log_level="warning")
