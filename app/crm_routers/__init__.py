"""CRM HTTP routers: auth/staff, contacts, commerce, campaigns, outreach, integrations, portal, m2m."""
from fastapi import APIRouter
from app.crm_routers.learner_cabinet import router as learner_cabinet_router
from app.crm_routers.workspace import router as workspace_router
from app.crm_routers.sales import router as sales_router
from app.crm_routers.course_calendar import router as course_calendar_router
from app.crm_routers.course_reminders import router as course_reminders_router
from app.crm_routers.certificate_preview import router as certificate_preview_router
from app.crm_routers.certificate_reissue import router as certificate_reissue_router
from app.crm_routers.course_codes import router as course_codes_router

from app.crm_routers.auth_staff import router as auth_staff_router
from app.crm_routers.oidc_staff import router as oidc_staff_router
from app.crm_routers.contacts import router as contacts_router
from app.crm_routers.commerce import router as commerce_router
from app.crm_routers.campaigns import router as campaigns_router
from app.crm_routers.outreach import router as outreach_router
from app.crm_routers.integrations import router as integrations_router
from app.crm_routers.connections_hub import router as connections_hub_router
from app.crm_routers.ai_config import router as ai_config_router
from app.crm_routers.llm_drafts import router as llm_drafts_router
from app.crm_routers.portal import router as portal_router
from app.crm_routers.m2m_communications import router as m2m_communications_router
from app.crm_routers.customer_graph import router as customer_graph_router
from app.crm_routers.audience_import import router as audience_import_router
from app.crm_routers.company_setup import router as company_setup_router
from app.crm_routers.reconcile import router as reconcile_router
from app.crm_routers.projects_board import router as projects_board_router
from app.crm_routers.action_chains import router as action_chains_router
from app.crm_routers.action_execution import router as action_execution_router
from app.crm_routers.research import router as research_router
from app.crm_routers.assistant_tools import router as assistant_tools_router
from app.crm_routers.course_workspace import router as course_workspace_router
from app.crm_routers.course_certificates import router as course_certificates_router
from app.crm_routers.payment_settings import router as payment_settings_router
from app.crm_routers.connection_vault import router as connection_vault_router
from app.crm_routers.signal_media_bff import router as signal_media_bff_router
from app.crm_routers.diagnostics import router as diagnostics_router
from app.crm_routers.catalog import router as catalog_router
from app.crm_routers.inbox_board import router as inbox_board_router

from app.crm_routers.yookassa_connections import router as yookassa_connections_router

from app.crm_routers.course_launch import router as course_launch_router

from app.crm_routers.solo_pr_staff import router as solo_pr_staff_router
from app.crm_routers.launch_readiness import router as launch_readiness_router
from app.crm_routers.backup_settings import router as backup_settings_router
from app.crm_routers.access_admin import router as access_admin_router

from app.crm_routers.telegram_capture import router as telegram_capture_router

def build_router() -> APIRouter:
    router = APIRouter(prefix="/api/crm", tags=["CRM"])
    router.include_router(auth_staff_router)
    router.include_router(access_admin_router)
    router.include_router(oidc_staff_router)
    router.include_router(projects_board_router)
    router.include_router(action_chains_router)
    router.include_router(action_execution_router)
    router.include_router(research_router)
    router.include_router(assistant_tools_router)
    router.include_router(course_workspace_router)
    router.include_router(course_certificates_router)
    router.include_router(payment_settings_router)
    router.include_router(yookassa_connections_router)
    router.include_router(course_launch_router)
    router.include_router(connection_vault_router)
    router.include_router(signal_media_bff_router)
    router.include_router(diagnostics_router)
    router.include_router(catalog_router)
    router.include_router(inbox_board_router)
    router.include_router(telegram_capture_router)
    router.include_router(contacts_router)
    router.include_router(commerce_router)
    router.include_router(campaigns_router)
    router.include_router(outreach_router)
    router.include_router(integrations_router)
    router.include_router(learner_cabinet_router)
    router.include_router(workspace_router)
    router.include_router(sales_router)
    router.include_router(course_calendar_router)
    router.include_router(course_reminders_router)
    router.include_router(certificate_preview_router)
    router.include_router(certificate_reissue_router)
    router.include_router(course_codes_router)
    router.include_router(reconcile_router)
    router.include_router(connections_hub_router)
    router.include_router(ai_config_router)
    router.include_router(llm_drafts_router)
    router.include_router(portal_router)
    router.include_router(customer_graph_router)
    router.include_router(audience_import_router)
    router.include_router(company_setup_router)
    router.include_router(m2m_communications_router)
    router.include_router(solo_pr_staff_router)
    router.include_router(launch_readiness_router)
    router.include_router(backup_settings_router)
    return router
