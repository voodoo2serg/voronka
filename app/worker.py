import os, time
from datetime import timedelta, timezone
from sqlalchemy import select, exists, and_
from sqlalchemy.orm import aliased
from app.db import Session, Inbox, Connection, Identity, Run, Version, Outbox, Asset, now
from app.runtime import consume, advance, event, AwaitDelivery
from app.channels import send, DeliveryRejected, RateLimited
from app.auth import cache

def incoming():
    earlier = aliased(Inbox)
    with Session.begin() as db:
        prior = exists(select(earlier.id).where(earlier.connection_id == Inbox.connection_id,
            earlier.payload["user_id"].as_string() == Inbox.payload["user_id"].as_string(),
            earlier.status == "pending", earlier.created_at < Inbox.created_at))
        row = db.scalar(select(Inbox).where(Inbox.status == "pending", Inbox.available_at <= now(), ~prior)
            .order_by(Inbox.created_at, Inbox.id).with_for_update(skip_locked=True).limit(1))
        if not row:
            return False
        try:
            with db.begin_nested():
                connection = db.get(Connection, row.connection_id)
                if connection and connection.active:
                    consume(db, connection, row.payload)
                db.flush()
            row.status = "done"
        except AwaitDelivery:
            row.available_at = now() + timedelta(seconds=1)
        except Exception as error:
            row.status, row.error = "failed", type(error).__name__
        return True

def timers():
    with Session.begin() as db:
        runs = db.scalars(select(Run).where(Run.status == "delayed")
            .order_by(Run.due_at).with_for_update(skip_locked=True).limit(100)).all()
        for run in runs:
            identity = db.get(Identity, run.identity_id)
            connection = db.get(Connection, identity.connection_id)
            if not connection.active:
                continue
            outstanding = db.scalar(select(Outbox.id).where(Outbox.run_id == run.id,
                Outbox.status.notin_(["sent", "cancelled"])).limit(1))
            if outstanding:
                continue
            node = db.get(Version, run.version_id).graph["nodes"][run.current]
            if run.due_at is None:
                run.due_at = now() + timedelta(seconds=node["seconds"])
                return True
            if (run.due_at if run.due_at.tzinfo else run.due_at.replace(tzinfo=timezone.utc)) > now():
                continue
            try:
                with db.begin_nested():
                    run.current, run.status, run.due_at = node["next"], "active", None
                    advance(db, run, identity)
                    db.flush()
            except Exception as error:
                run.status = "blocked"
                event(db, "run.error", identity.connection_id, identity.contact_id, run.id,
                    error=type(error).__name__)
            return True
    return False

def resolved_payload(db, connection, payload):
    if not payload.get("asset_id"):
        return payload
    asset = db.get(Asset, payload["asset_id"])
    if not asset or connection.id not in asset.connection_ids:
        raise DeliveryRejected("asset_unavailable")
    result = dict(payload)
    if connection.platform == "telegram":
        result["_file_id"] = asset.telegram_refs.get(connection.id)
        if asset.local_path and not result["_file_id"]:
            from app.media import local_file
            result["_local_path"] = str(local_file(asset.local_path))
            result["_mime"] = asset.mime
        if not result.get("_file_id") and not result.get("_local_path"):
            raise DeliveryRejected("asset_not_prepared_for_bot")
    elif not result.get("media"):
        raise DeliveryRejected("asset_fallback_missing")
    return result

def outgoing():
    with Session.begin() as db:
        rows = db.scalars(select(Outbox).where(Outbox.status == "pending", Outbox.due_at <= now())
            .order_by(Outbox.created_at, Outbox.position).with_for_update(skip_locked=True).limit(100)).all()
        row = None
        for candidate in rows:
            if candidate.run_id:
                run = db.get(Run, candidate.run_id)
                if run.status == "paused":
                    candidate.status = "held"
                    continue
                if run.status == "stopped":
                    candidate.status = "cancelled"
                    continue
                predecessor = db.scalar(select(Outbox.id).where(Outbox.run_id == candidate.run_id,
                    Outbox.position < candidate.position, Outbox.status.notin_(["sent", "cancelled"])).limit(1))
                if predecessor:
                    continue
            # One message per second per conversation; explicit platform 429 is persisted below.
            if candidate.payload.get("type") != "ack" and not cache.set(
                f"send-rate:{candidate.connection_id}:{candidate.chat_id}", "1", nx=True, ex=1):
                continue
            row = candidate
            break
        if row is None:
            return False
        connection = db.get(Connection, row.connection_id)
        if not connection or not connection.active:
            row.status, row.error = "failed", "connection_disabled"
            return True
        from app.telegram_capture.worker import validate_staff_send
        if not validate_staff_send(db, row):
            row.status, row.error = "cancelled", "staff_access_revoked"
            return True
        from app.inbox_service import validate_board_send
        board_allowed,board_reason=validate_board_send(db,row)
        if not board_allowed:
            row.status,row.error='cancelled',board_reason
            return True
        if row.payload.get('_r3_profile_id'):
            from app.crm_models import Profile
            from app.db import Admin
            from app.crm_service import available_identity,project_access
            profile=db.get(Profile,row.payload['_r3_profile_id']);actor=db.get(Admin,row.payload.get('_r3_actor_id'))
            allowed=bool(profile and actor and actor.active and profile.project_id==connection.project_id)
            if allowed:
                try:project_access(db,actor,connection.project_id)
                except Exception:allowed=False
                if actor.role!='owner' and connection.id not in actor.connection_ids:allowed=False
                recipient,_=available_identity(db,profile,connection.id)
                if not recipient or str(recipient.chat_id)!=str(row.chat_id):allowed=False
            if not allowed:
                row.status,row.error='cancelled','chain_permission_or_recipient_changed'
                return True
        if row.payload.get("crm_campaign_id"):
            from app.crm_models import Campaign, Profile
            campaign = db.get(Campaign, row.payload["crm_campaign_id"])
            profile = db.get(Profile, row.payload.get("crm_profile_id"))
            if not campaign or campaign.state == "cancelled" or not profile or profile.stopped or connection.project_id != profile.project_id:
                row.status, row.error = "cancelled", "campaign_or_contact_stopped"
                return True
            if campaign.state == "paused":
                row.status = "held"
                return True
            from app.crm_service import available_identity
            recipient, reason = available_identity(db, profile, connection.id)
            if not recipient or str(recipient.chat_id) != str(row.chat_id):
                row.status, row.error = "cancelled", "recipient_permission_or_address_changed"
                return True
        if row.payload.get('session_guard'):
            from app.crm_routers.course_reminders import check_guard
            guard=check_guard(db,row.payload['session_guard'])
            if guard is False:
                row.status,row.error='cancelled','session_changed_or_access_revoked'
                return True
            if guard is None:
                row.due_at=now()+timedelta(seconds=60)
                row.error='session_verification_unavailable'
                return True
        from app.certificate_delivery import validate as validate_certificate_delivery
        if not validate_certificate_delivery(db,row):
            row.status,row.error='cancelled','certificate_or_recipient_access_changed'
            return True
        from app.course_code_delivery import allowed as code_delivery_allowed
        if not code_delivery_allowed(db,row):
            row.status,row.error='cancelled','code_or_recipient_access_changed'
            return True
        # Per-bot cap complements the existing per-chat cap; platform 429 still wins.
        bucket = f"bot-rate:{connection.id}:{int(time.time())}"
        count = cache.incr(bucket)
        if count == 1:
            cache.expire(bucket, 3)
        if count > int(os.getenv("BOT_MESSAGES_PER_SECOND", "20")):
            return False
        try:
            payload = resolved_payload(db, connection, row.payload)
            from app.course_code_delivery import resolve as resolve_code
            payload=resolve_code(db,payload)
        except DeliveryRejected as error:
            row.status, row.error = "failed", str(error)
            return True
        row.status, row.updated_at = "sending", now()
        row.attempts += 1
        rid, chat_id = row.id, row.chat_id
    status, external_id, error, retry_seconds = "sent", None, None, None
    try:
        external_id = send(connection, chat_id, payload, rid)
    except RateLimited as limited:
        status, error, retry_seconds = "pending", "rate_limited", limited.seconds
    except DeliveryRejected as rejection:
        status, error = "failed", str(rejection)
    except Exception as exception:
        status, error = "unknown", type(exception).__name__
    with Session.begin() as db:
        row = db.get(Outbox, rid)
        if status == "pending" and row.attempts >= 8:
            status, error = "failed", "rate_limit_retries_exhausted"
        row.status, row.external_message_id, row.error, row.updated_at = status, str(external_id) if external_id else None, error, now()
        if retry_seconds:
            row.due_at = now() + timedelta(seconds=retry_seconds)
        if status == "sent" and row.payload.get("asset_id") and getattr(external_id, "file_id", None):
            asset = db.get(Asset, row.payload["asset_id"])
            asset.telegram_refs = {**asset.telegram_refs, row.connection_id: external_id.file_id}
        contact_id = db.get(Identity, row.identity_id).contact_id if row.identity_id else None
        event(db, "message." + status, row.connection_id, contact_id, row.run_id,
            outbox_id=rid, external_message_id=row.external_message_id)
        if row.payload.get('_course_code_id'):
            from app.inbox_service import on_outbox
            on_outbox(db,row)
        if status in {"failed", "unknown"} and contact_id:
            try:
                from sqlalchemy import select as sa_select
                from app.crm_models import Profile
                from app import person_timeline

                profile = db.scalar(sa_select(Profile).where(Profile.contact_id == contact_id).limit(1))
                if profile and profile.person_id:
                    person_timeline.record_timeline_event(
                        db,
                        person_id=profile.person_id,
                        kind="outbox.failed",
                        external_key=f"outbox.failed:{rid}",
                        source="voronka",
                        channel="system",
                        category="technical",
                        title="Сбой доставки",
                        summary=(error or status or "")[:800],
                        project_id=profile.project_id,
                        branch_id=profile.branch_id,
                        payload_ref={"outbox_id": rid, "status": status, "error": error},
                    )
            except Exception:
                pass
    return True

def sweep():
    with Session.begin() as db:
        for row in db.scalars(select(Outbox).where(Outbox.status == "sending",
            Outbox.updated_at < now() - timedelta(minutes=10)).with_for_update(skip_locked=True)):
            row.status, row.error = "unknown", "worker_interrupted"
            event(db, "message.unknown", row.connection_id, run_id=row.run_id, outbox_id=row.id)

def integrations_tick():
    """Commit entitlement decisions independently of remote delivery."""
    from app.entitlement import process_pending
    from app.observability import queue_metrics, metrics_log_line
    with Session.begin() as db:
        did = process_pending(db) > 0
        # Periodic structured metrics line (no secrets).
        if int(time.time()) % 60 < 2:
            print(metrics_log_line(queue_metrics(db)), flush=True)
    return did


def main():
    # PostgreSQL advisory lock prevents accidental deployment of two worker processes.
    lock = None
    if Session.kw.get("bind").dialect.name == "postgresql":
        from sqlalchemy import text
        lock = Session.kw["bind"].connect()
        if not lock.execute(text("SELECT pg_try_advisory_lock(730191)")).scalar():
            raise SystemExit("Another worker is already running")
        lock.commit()
    inbox_poll_at = 0
    while True:
        if lock is not None:
            # Exit on a lost DB session: its advisory lock may have been released.
            lock.execute(text("SELECT 1"))
            lock.commit()
        try:
            cache.setex("worker:heartbeat", 240, str(time.time()))
            sweep()
            from app.telegram_capture.worker import tick as capture_tick, media_tick as capture_media_tick
            did_work = capture_tick(Session)
            did_work = incoming() or did_work
            did_work = outgoing() or did_work
            did_work = capture_media_tick(Session) or did_work
            did_work = timers() or did_work
            did_work = integrations_tick() or did_work
            if time.time()-inbox_poll_at>=10:
                from app.inbox_service import sync
                with Session.begin() as db:sync(db,200,recent=False)
                inbox_poll_at=time.time()
            time.sleep(0.05 if did_work else 0.5)
        except Exception as error:
            print("worker_error", type(error).__name__, flush=True)
            time.sleep(2)

if __name__ == "__main__":
    main()
