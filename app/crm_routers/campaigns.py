"""CRM campaigns, overview and email connection helpers."""
import os
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field
from sqlalchemy import select, func

from app.capabilities import assert_sendable, platform_capabilities
from app.crm_deps import Body, Session, crm_actor, encode, must, staff_owner, robokassa_ready
from app.crm_models import Campaign, CampaignRecipient, Profile, Deal, Order, Product, IntegrationInbox
from app.crm_service import (
    uid, project_access, get_profile, audit, available_identity, balance,
    assigned_profile_filter, manager_scope,
)
from app.db import Connection, Outbox, Asset, Project
from app.communication_templates import render as render_personal
from app import ai_providers
from app.observability import queue_metrics

router = APIRouter()


class CampaignBody(Body):
    connection_id: str
    title: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=4000)
    profile_ids: list[str] = Field(default_factory=list, max_length=1000)
    identity_ids: list[str] = Field(default_factory=list, max_length=1000)
    asset_id: str | None = None
    material_id: str | None = Field(default=None, max_length=36)
    material_revision: int | None = Field(default=None, ge=0)
    request_id: str | None = Field(default=None, pattern=r'^[a-f0-9-]{36}$')
    goal: str = Field(default='', max_length=1000)
    event_name: str = Field(default='', max_length=200)
    course: str = Field(default='', max_length=200)
    scheduled_at: str | None = Field(default=None, max_length=40)
    attachment_id: str | None = Field(default=None, max_length=36)
    attachment_revision: int | None = Field(default=None, ge=0)


def _schedule(value):
    if not value:
        return None
    try:
        result=datetime.fromisoformat(value.replace('Z','+00:00'))
        if result.tzinfo is None or result.utcoffset() is None:raise ValueError()
        return result.astimezone(timezone.utc)
    except (ValueError,TypeError):
        raise HTTPException(422,'Укажите время отправки с часовым поясом') from None


@router.get('/campaigns/{cid}/preview')
def preview_campaign(cid: str, offset: int = 0, limit: int = 50, admin=Depends(crm_actor)):
    """No transport, queue writes or media import. Render the exact selected audience."""
    if offset < 0 or not 1 <= limit <= 200:
        raise HTTPException(422,'Выберите страницу до 200 получателей')
    from app.crm_models import ContactPoint, Consent
    with Session() as db:
        campaign=must(db.get(Campaign,cid));project_access(db,admin,campaign.project_id)
        connection=must(db.get(Connection,campaign.connection_id))
        if admin.role!='owner' and connection.id not in admin.connection_ids:
            raise HTTPException(403,'Подключение недоступно')
        blocker = _asset_blocker(db, connection, campaign.asset_id)
        attachment=campaign.report.get('preparation',{}).get('attachment')
        if attachment and not campaign.asset_id:
            ok,note=assert_sendable(connection.platform,attachment['kind'])
            if not ok:blocker=note
        from app.lead_invite import bot_start_url
        invitation = bot_start_url(connection) if connection.platform=='telegram' else None
        rows=[]
        for profile_id in dict.fromkeys(campaign.profile_ids):
            try:profile=get_profile(db,admin,profile_id)
            except HTTPException:continue
            recipient,reason=available_identity(db,profile,connection.id)
            facts=[]
            if profile.person_id:
                for point in db.scalars(select(ContactPoint).where(ContactPoint.person_id==profile.person_id,ContactPoint.channel==connection.platform)):
                    for consent in db.scalars(select(Consent).where(Consent.contact_point_id==point.id,Consent.purpose=='marketing')):
                        facts.append({'status':consent.status,'source':consent.evidence,'verified':point.verified})
            rows.append({'profile_id':profile.id,'person_id':profile.person_id,'name':profile.name,
                'email':profile.email,
                'channel':connection.platform,'address':recipient.chat_id if recipient else profile.email if connection.platform=='email' else None,
                'eligible':bool(recipient) and not blocker,'reason':blocker or reason,'consents':facts,
                'bot_invitation':invitation if not recipient else None,
                'subject':render_personal(campaign.title,name=profile.name,course=campaign.report.get('preparation',{}).get('course','')),'text':render_personal(campaign.text,name=profile.name,course=campaign.report.get('preparation',{}).get('course',''))})
        return {'campaign_id':cid,'title':campaign.title,'state':campaign.state,'total':len(rows),
            'eligible':sum(r['eligible'] for r in rows),'items':rows[offset:offset+limit],
            'offset':offset,'limit':limit,'preparation':campaign.report.get('preparation',{}),'sent':False}


@router.get('/campaigns/{cid}/results')
def campaign_results(cid: str, offset: int = 0, limit: int = 50, admin=Depends(crm_actor)):
    if offset < 0 or not 1 <= limit <= 200:raise HTTPException(422,'Выберите страницу до 200 получателей')
    with Session() as db:
        campaign=must(db.get(Campaign,cid));project_access(db,admin,campaign.project_id)
        rows=[]
        for recipient in db.scalars(select(CampaignRecipient).where(CampaignRecipient.campaign_id==cid).order_by(CampaignRecipient.id)):
            try:profile=get_profile(db,admin,recipient.profile_id)
            except HTTPException:continue
            out=db.get(Outbox,recipient.outbox_id)
            status={'pending':'queued','sending':'unknown','sent':'accepted','held':'paused'}.get(out.status,out.status) if out else 'unknown'
            rows.append({'profile_id':profile.id,'person_id':profile.person_id,'name':profile.name,'status':status,
                'error':out.error if out else None,'outbox_id':out.id if out else None})
        counts={}
        for row in rows:counts[row['status']]=counts.get(row['status'],0)+1
        return {'campaign_id':cid,'counts':counts,'total':len(rows),'items':rows[offset:offset+limit],
            'offset':offset,'limit':limit,'excluded':campaign.report.get('excluded',[])}


def _resolve_profile_ids(db, admin, pid: str, body: CampaignBody) -> list[str]:
    """Ops may pass identity_ids; CRM keeps profile_ids. At least one audience required."""
    from app.db import Identity
    from app.crm_service import ensure_profile

    ids = list(body.profile_ids or [])
    for iid in body.identity_ids or []:
        identity = db.get(Identity, iid)
        if not identity:
            raise HTTPException(404, f"Identity не найден: {iid}")
        if identity.connection_id != body.connection_id:
            raise HTTPException(422, "Identity другого подключения")
        profile = ensure_profile(db, identity, pid)
        ids.append(profile.id)
    unique = list(dict.fromkeys(ids))
    if not unique:
        raise HTTPException(422, "Укажите profile_ids или identity_ids")
    if len(unique) > 1000:
        raise HTTPException(422, "Аудитория: не больше 1000")
    return unique


def _asset_blocker(db, connection: Connection, asset_id: str | None) -> str | None:
    if not asset_id:
        return None
    asset = db.get(Asset, asset_id)
    if not asset:
        return "Медиафайл не найден"
    if connection.id not in (asset.connection_ids or []) and connection.platform == "telegram":
        # Allow if local file exists to re-upload to this bot.
        if not asset.local_path:
            return "Кружок/файл привязан к другому боту без локальной копии"
    ok, note = assert_sendable(connection.platform, asset.kind)
    if not ok:
        return note
    if connection.platform == "telegram":
        has_ref = bool((asset.telegram_refs or {}).get(connection.id))
        if not asset.local_path and not has_ref:
            return "Нет локального файла и нет file_id для этого бота — рассылка заблокирована"
    elif connection.platform in {"max", "vk"}:
        return f"{connection.platform}: video_note/native media недоступны — не маскируем успехом"
    return None


@router.post("/projects/{pid}/campaigns")
def add_campaign(pid: str, body: CampaignBody, admin=Depends(crm_actor)):
    schedule=_schedule(body.scheduled_at)
    if '\r' in body.title or '\n' in body.title:raise HTTPException(422,'Тема вводится одной строкой')
    with Session.begin() as db:
        project_access(db, admin, pid)
        db.scalar(select(Project).where(Project.id == pid).with_for_update())
        import hashlib, json
        request_key=f'{admin.telegram_id}:{pid}:{body.request_id}' if body.request_id else None
        digest=hashlib.sha256(json.dumps(body.model_dump(),sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        if request_key:
            previous=db.scalar(select(IntegrationInbox).where(IntegrationInbox.source=='crm-campaign',IntegrationInbox.event_key==request_key))
            if previous:
                if previous.payload['hash']!=digest:raise HTTPException(409,'Этот запрос уже использован для другого сообщения')
                return encode(must(db.get(Campaign,previous.payload['campaign_id'])))
        connection = must(db.get(Connection, body.connection_id))
        if connection.project_id != pid or (admin.role != "owner" and connection.id not in admin.connection_ids):
            raise HTTPException(404, "Подключение недоступно")
        if body.asset_id:
            native=db.get(Asset,body.asset_id)
            if not native or connection.id not in (native.connection_ids or []):
                raise HTTPException(404,'Выберите файл этого подключения через медиатеку')
        # Instant messenger blasts live on voronka ops; email stays on CRM.
        profile_ids = _resolve_profile_ids(db, admin, pid, body)
        blocker = _asset_blocker(db, connection, body.asset_id)
        report = []
        for profile_id in profile_ids:
            profile = get_profile(db, admin, profile_id)
            if profile.project_id != pid: raise HTTPException(404, "Клиент другого проекта")
            identity, reason = available_identity(db, profile, connection.id)
            report.append({"profile_id": profile_id, "eligible": identity is not None and not blocker, "reason": blocker or reason})
        try:
            render_personal(body.text);render_personal(body.title)
        except ValueError as exc:
            raise HTTPException(422,str(exc)) from exc
        preparation={'goal':body.goal,'event_name':body.event_name,'course':body.course,'scheduled_at':schedule.isoformat() if schedule else None}
        if body.attachment_id:
            from app import signal_media
            try:attachment=signal_media.catalog_request(pid,asset_id=body.attachment_id)
            except signal_media.SignalMediaError as exc:raise HTTPException(503,'Не удалось подтвердить вложение') from exc
            if attachment.get('asset_id')!=body.attachment_id or attachment.get('project_id')!=pid or attachment.get('status')!='ready':raise HTTPException(409,'Вложение недоступно проекту')
            if body.attachment_revision is None or attachment.get('revision')!=body.attachment_revision:raise HTTPException(409,'Вложение изменилось — выберите актуальную версию')
            kind={'image':'photo','tg_cover':'photo','file':'document','tg_circle':'video_note','vk_video':'video'}.get(attachment.get('kind'))
            if not kind or not attachment.get('has_bytes'):raise HTTPException(422,'Выберите файл; сохранённый текст вставляется отдельно')
            if attachment.get('media_kind') in {'photo','document','video','video_note','voice'}:kind=attachment['media_kind']
            ok,note=assert_sendable(connection.platform,kind)
            if not ok:raise HTTPException(422,note)
            if len(body.text.encode('utf-16-le'))//2>1000:raise HTTPException(422,'Сообщение с вложением: не более 1000 знаков')
            preparation['attachment']={'asset_id':body.attachment_id,'revision':body.attachment_revision,'title':attachment.get('title'),'kind':kind,'sha256':attachment.get('sha256')}
        if body.material_id:
            from app import signal_media
            try:material=signal_media.catalog_request(pid,asset_id=body.material_id)
            except signal_media.SignalMediaError as exc:raise HTTPException(503,'Не удалось подтвердить материал') from exc
            if material.get('asset_id')!=body.material_id or material.get('project_id')!=pid or material.get('status')!='ready':raise HTTPException(409,'Материал недоступен проекту')
            if body.material_revision is None or material.get('revision')!=body.material_revision:raise HTTPException(409,'Материал изменился — выберите актуальную версию')
            preparation.update(material_id=body.material_id,material_revision=body.material_revision,material_title=material.get('title'))
        payload = body.model_dump(exclude={'material_id','material_revision','request_id','goal','event_name','course','scheduled_at','attachment_id','attachment_revision'})
        payload["profile_ids"] = profile_ids
        payload.pop("identity_ids", None)
        row = Campaign(id=uid(), project_id=pid, **payload, report={"recipients": report, "asset_blocker": blocker,'preparation':preparation})
        db.add(row); db.flush()
        if body.material_id:
            try:signal_media.catalog_request(pid,asset_id=body.material_id,operation='uses',payload={
                'consumer':'campaign','reference':row.id,'label':row.title,'revision':body.material_revision})
            except signal_media.SignalMediaError as exc:raise HTTPException(exc.status_code if exc.status_code in {404,409} else 503,'Не удалось закрепить материал за кампанией') from exc
        if body.attachment_id:
            try:signal_media.catalog_request(pid,asset_id=body.attachment_id,operation='uses',payload={'consumer':'campaign','reference':row.id,'label':row.title,'revision':body.attachment_revision})
            except signal_media.SignalMediaError as exc:raise HTTPException(503,'Не удалось закрепить вложение за кампанией') from exc
        if request_key:
            db.add(IntegrationInbox(id=uid(),source='crm-campaign',event_key=request_key,kind='campaign.draft',payload={'hash':digest,'campaign_id':row.id},state='applied'))
        return encode(row)


@router.post("/campaigns/{cid}/preflight")
def preflight_campaign(cid: str, admin=Depends(crm_actor)):
    from app import media_bridge
    from app import media as media_mod
    import shutil

    with Session.begin() as db:
        campaign = must(db.get(Campaign, cid))
        project_access(db, admin, campaign.project_id)
        connection = must(db.get(Connection, campaign.connection_id))
        resolved_id, ensure_blocker, rewritten = media_bridge.ensure_campaign_asset(
            db, connection, campaign.asset_id
        )
        if rewritten and resolved_id:
            campaign.asset_id = resolved_id
        blocker = ensure_blocker or _asset_blocker(db, connection, campaign.asset_id)
        media_mod.ROOT.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(media_mod.ROOT).free
        recipients = []
        for profile_id in set(campaign.profile_ids):
            try:
                profile = get_profile(db, admin, profile_id)
            except HTTPException:
                recipients.append({"profile_id": profile_id, "ok": False, "reason": "Клиент недоступен"})
                continue
            identity, reason = available_identity(db, profile, connection.id)
            recipients.append({
                "profile_id": profile_id,
                "ok": identity is not None and not blocker and not profile.stopped,
                "reason": blocker or reason,
                "stopped": profile.stopped,
            })
        return {
            "connection_alive": bool(connection.active),
            "credentials_present": connection.platform == "email" or bool(os.environ.get(connection.token_env)),
            "asset_blocker": blocker,
            "asset_id": campaign.asset_id,
            "asset_rewritten": rewritten,
            "media_free_bytes": free,
            "capabilities": platform_capabilities(connection.platform),
            "rate_limit_per_second": int(os.getenv("BOT_MESSAGES_PER_SECOND", "20")),
            "recipients": recipients,
            "ready": connection.active and not blocker and any(r["ok"] for r in recipients),
        }


@router.post("/campaigns/{cid}/launch")
def launch_campaign(cid: str, admin=Depends(crm_actor)):
    from app import media_bridge

    with Session.begin() as db:
        campaign = must(db.scalar(select(Campaign).where(Campaign.id == cid).with_for_update()))
        project_access(db, admin, campaign.project_id)
        if admin.role != "owner" and campaign.connection_id not in admin.connection_ids:
            raise HTTPException(403, "Подключение недоступно")
        if campaign.state != "draft":
            return {"state": campaign.state, **campaign.report}
        connection = must(db.get(Connection, campaign.connection_id))
        if not connection.active:
            raise HTTPException(409, "Подключение выключено")
        attachment=campaign.report.get('preparation',{}).get('attachment')
        if attachment and not campaign.asset_id:
            from app import signal_media
            try:
                value=signal_media.catalog_request(campaign.project_id,asset_id=attachment['asset_id'])
                if value.get('project_id')!=campaign.project_id or value.get('asset_id')!=attachment['asset_id'] or value.get('status')!='ready' or value.get('revision')!=attachment['revision']:
                    raise HTTPException(409,'Вложение изменилось или стало недоступно. Подготовьте новый черновик.')
                asset,_=media_bridge.ensure_voronka_asset_from_signal(db,signal_asset_id=attachment['asset_id'],connection_ids=[connection.id],name=attachment['title'],kind=attachment['kind'],communication_ref='campaign:'+cid)
                campaign.asset_id=asset.id
            except signal_media.SignalMediaError as exc:raise HTTPException(503,'Не удалось подтвердить вложение') from exc
            except media_bridge.MediaBridgeError as exc:raise media_bridge.bridge_http_error(exc) from exc
        resolved_id, ensure_blocker, rewritten = media_bridge.ensure_campaign_asset(
            db, connection, campaign.asset_id
        )
        if rewritten and resolved_id:
            campaign.asset_id = resolved_id
        blocker = ensure_blocker or _asset_blocker(db, connection, campaign.asset_id)
        if blocker:
            raise HTTPException(409, blocker)
        asset = db.get(Asset, campaign.asset_id) if campaign.asset_id else None
        sent, excluded = 0, []
        for profile_id in set(campaign.profile_ids):
            try:
                profile = get_profile(db, admin, profile_id)
            except HTTPException:
                excluded.append({"profile_id": profile_id, "reason": "Клиент недоступен"}); continue
            identity, reason = available_identity(db, profile, campaign.connection_id)
            if not identity:
                excluded.append({"profile_id": profile_id, "reason": reason}); continue
            payload = {
                "type": asset.kind if asset else "text",
                "subject": render_personal(campaign.title,name=profile.name,course=campaign.report.get('preparation',{}).get('course','')),
                "text": render_personal(campaign.text,name=profile.name,course=campaign.report.get('preparation',{}).get('course','')),
                "crm_campaign_id": cid,
                "crm_profile_id": profile.id,
            }
            if asset:
                payload["asset_id"] = asset.id
            if campaign.report.get('preparation',{}).get('session_guard'):
                payload['session_guard']=campaign.report['preparation']['session_guard']
            out = Outbox(
                id=uid(),
                connection_id=identity.connection_id,
                identity_id=identity.id,
                chat_id=identity.chat_id,
                payload=payload,
                **({'due_at':_schedule(campaign.report.get('preparation',{}).get('scheduled_at'))} if campaign.report.get('preparation',{}).get('scheduled_at') else {}),
            )
            db.add(out); db.flush()
            db.add(CampaignRecipient(id=uid(), campaign_id=cid, profile_id=profile_id, outbox_id=out.id))
            sent += 1
        campaign.state, campaign.report = "queued", {**(campaign.report or {}),"queued": sent, "excluded": excluded, "asset_id": campaign.asset_id,
            'frozen_audience':list(dict.fromkeys(campaign.profile_ids)), 'frozen_text':campaign.text,'frozen_title':campaign.title}
        audit(db, admin, "campaign.launched", campaign_id=cid, queued=sent)
        return campaign.report


@router.post("/campaigns/{cid}/cancel")
def cancel_campaign(cid: str, admin=Depends(crm_actor)):
    with Session.begin() as db:
        row = must(db.scalar(select(Campaign).where(Campaign.id == cid).with_for_update()))
        project_access(db, admin, row.project_id)
        row.state = "cancelled"
        for recipient in db.scalars(select(CampaignRecipient).where(CampaignRecipient.campaign_id == cid)):
            out = db.get(Outbox, recipient.outbox_id)
            if out.status == "pending": out.status = "cancelled"
        return {"state": row.state}


class CampaignControl(Body):
    action: Literal["pause", "resume"]


@router.post("/campaigns/{cid}/control")
def control_campaign(cid: str, body: CampaignControl, admin=Depends(crm_actor)):
    with Session.begin() as db:
        row = must(db.scalar(select(Campaign).where(Campaign.id == cid).with_for_update()))
        project_access(db, admin, row.project_id)
        if row.state not in {"queued", "paused"}:
            raise HTTPException(409, "Кампания ещё не запущена или уже остановлена")
        row.state = "paused" if body.action == "pause" else "queued"
        for recipient in db.scalars(select(CampaignRecipient).where(CampaignRecipient.campaign_id == cid)):
            out = db.get(Outbox, recipient.outbox_id)
            if body.action == "pause" and out.status == "pending": out.status = "held"
            if body.action == "resume" and out.status == "held": out.status = "pending"
        audit(db, admin, "campaign." + body.action, campaign_id=cid)
        return {"state": row.state}


class RetryBody(Body):
    profile_ids: list[str] | None = None
    acknowledge_duplicate_risk: bool = False


@router.post("/campaigns/{cid}/retry")
def retry_campaign(cid: str, body: RetryBody, admin=Depends(crm_actor)):
    """Manual retry for failed/unknown recipients with explicit duplicate-risk ack."""
    if not body.acknowledge_duplicate_risk:
        raise HTTPException(422, "Подтвердите риск дубликата (acknowledge_duplicate_risk)")
    with Session.begin() as db:
        campaign = must(db.scalar(select(Campaign).where(Campaign.id == cid).with_for_update()))
        project_access(db, admin, campaign.project_id)
        if campaign.state == "cancelled":
            raise HTTPException(409, "Кампания отменена")
        connection = must(db.get(Connection, campaign.connection_id))
        blocker = _asset_blocker(db, connection, campaign.asset_id)
        if blocker:
            raise HTTPException(409, blocker)
        retried, skipped = [], []
        for recipient in db.scalars(select(CampaignRecipient).where(CampaignRecipient.campaign_id == cid)):
            if body.profile_ids and recipient.profile_id not in body.profile_ids:
                continue
            out = db.get(Outbox, recipient.outbox_id)
            if out.status not in {"failed", "unknown"}:
                skipped.append({"profile_id": recipient.profile_id, "status": out.status})
                continue
            profile = get_profile(db, admin, recipient.profile_id)
            if profile.stopped:
                skipped.append({"profile_id": recipient.profile_id, "status": "stopped"})
                continue
            identity, reason = available_identity(db, profile, campaign.connection_id)
            if not identity:
                skipped.append({"profile_id": recipient.profile_id, "reason": reason})
                continue
            out.status = "pending"
            out.error = None
            out.due_at = out.due_at
            out.attempts = out.attempts
            retried.append(recipient.profile_id)
        audit(db, admin, "campaign.retry", campaign_id=cid, retried=len(retried), duplicate_risk_ack=True)
        return {"retried": retried, "skipped": skipped, "duplicate_risk_acknowledged": True}


@router.get("/projects/{pid}/campaigns")
def campaigns(pid: str, admin=Depends(crm_actor)):
    with Session() as db:
        project_access(db, admin, pid)
        result = []
        for campaign in db.scalars(select(Campaign).where(Campaign.project_id == pid)):
            states = {}
            problem = []
            for recipient, status, error in db.execute(
                select(CampaignRecipient.profile_id, Outbox.status, Outbox.error)
                .join(Outbox, CampaignRecipient.outbox_id == Outbox.id)
                .where(CampaignRecipient.campaign_id == campaign.id)
            ):
                states[status] = states.get(status, 0) + 1
                if status in {"failed", "unknown"}:
                    problem.append({"profile_id": recipient, "status": status, "error": error})
            result.append({**encode(campaign), "delivery": states, "problems": problem})
        return result


@router.get("/projects/{pid}/overview")
def overview(pid: str, admin=Depends(crm_actor)):
    with Session() as db:
        project_access(db, admin, pid)
        profile_filter = assigned_profile_filter(admin)
        contact_count = db.scalar(select(func.count()).select_from(Profile).where(Profile.project_id == pid, profile_filter))
        if manager_scope(admin):
            deal_q = select(func.count()).select_from(Deal).join(Profile, Profile.id == Deal.profile_id).where(
                Deal.project_id == pid, (Deal.owner_id == admin.telegram_id) | (Profile.owner_id == admin.telegram_id))
            pipeline_q = select(func.coalesce(func.sum(Deal.amount_minor), 0)).join(Profile, Profile.id == Deal.profile_id).where(
                Deal.project_id == pid, Deal.stage.notin_(["won", "lost"]),
                (Deal.owner_id == admin.telegram_id) | (Profile.owner_id == admin.telegram_id))
            orders = list(db.scalars(select(Order).join(Profile, Profile.id == Order.profile_id).where(
                Order.project_id == pid, Profile.owner_id == admin.telegram_id)))
        else:
            deal_q = select(func.count()).select_from(Deal).where(Deal.project_id == pid)
            pipeline_q = select(func.coalesce(func.sum(Deal.amount_minor), 0)).where(Deal.project_id == pid, Deal.stage.notin_(["won", "lost"]))
            orders = list(db.scalars(select(Order).where(Order.project_id == pid)))
        ai = ai_providers.env_status()
        return {"contacts": contact_count,
                "deals": db.scalar(deal_q),
                "pipeline_minor": db.scalar(pipeline_q),
                "received_minor": sum(balance(db, o)["paid_minor"] for o in orders),
                "connections": [{"id": c.id, "name": c.name, "platform": c.platform, "active": c.active, "role": c.role,
                                 "capabilities": platform_capabilities(c.platform)} for c in db.scalars(select(Connection).where(Connection.project_id == pid))],
                "integrations": {"robokassa": robokassa_ready(),
                                 "email": bool(os.getenv("SMTP_HOST") and os.getenv("SMTP_FROM")),
                                 "raga": ai["raga"]["configured"],
                                 "openrouter": ai["openrouter"]["configured"],
                                 "ollama": ai["ollama"]["configured"],
                                 "openai_compatible": ai["openai_compatible"]["configured"],
                                 "solo_pr": bool(os.getenv("SOLO_PR_EVENTS_URL") and os.getenv("SOLO_PR_WEBHOOK_SECRET")),
                                 "lms_end": bool(os.getenv("LMS_END_ENROLLMENT_URL") and (os.getenv("LMS_END_WEBHOOK_SECRET") or os.getenv("LMS_M2M_TOKEN"))),
                                 "chamilo": "not_implemented"},
                "queue": queue_metrics(db)}


@router.post("/projects/{pid}/email-connection")
def email_connection(pid: str, admin=Depends(crm_actor)):
    staff_owner(admin)
    with Session.begin() as db:
        project_access(db, admin, pid)
        row = db.scalar(select(Connection).where(Connection.project_id == pid, Connection.platform == "email"))
        if not row:
            row = Connection(id=uid(), project_id=pid, name="Email-рассылка", platform="email", token_env="", secret_env="", config={})
            db.add(row); db.flush()
        return {"id": row.id, "configured": bool(os.getenv("SMTP_HOST") and os.getenv("SMTP_FROM"))}
