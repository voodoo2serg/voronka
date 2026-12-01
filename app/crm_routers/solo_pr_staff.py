"""Dedicated staff provisioning: a mailbox never proves an account binding."""
import json
import os
import secrets
from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import select, func
from app import crm_deps as deps
from app.crm_models import Account, Membership, OidcLink
from app.crm_oidc_cutover import UNUSABLE_PASSWORD_HASH
from app.crm_service import normalize_email, uid, audit
from app.db import Admin, Project, now
from app.integrations import verify_signed_request

router = APIRouter()

@router.post("/integrations/solo_pr/staff")
async def provision_staff(request: Request):
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > 16384:
            raise HTTPException(413, "Запрос слишком большой")
    secret = os.getenv("STAFF_PROVISION_SECRET", "").strip()
    if not secret:
        raise HTTPException(503, "Создание сотрудников не настроено")
    if not verify_signed_request(secret, bytes(raw),
            request.headers.get("x-solo-timestamp", request.headers.get("x-voronka-timestamp", "")),
            request.headers.get("x-solo-signature", request.headers.get("x-voronka-signature", ""))):
        raise HTTPException(401, "Подпись отправителя не подтверждена")
    try:
        envelope = json.loads(raw)
        if not isinstance(envelope, dict) or not isinstance(envelope.get("data", {}), dict):
            raise ValueError()
    except (ValueError, UnicodeError):
        raise HTTPException(400, "Неверный формат запроса") from None
    body = dict(envelope.get("data", {}))
    for key, value in envelope.items():
        if key == "data":
            continue
        if key in body and body[key] != value:
            raise HTTPException(409, "Поля запроса противоречат друг другу")
        body[key] = value
    expected = os.getenv("STAFF_PROVISION_ISSUER", os.getenv("KEYCLOAK_ISSUER", "")).rstrip("/")
    if not expected.startswith("https://"):
        raise HTTPException(503, "Единый вход для сотрудников не настроен")
    issuer = str(body.get("issuer") or "").rstrip("/")
    if issuer != expected:
        raise HTTPException(409, "Сервер единого входа не совпадает")
    subject = str(body.get("subject") or "").strip()
    if not subject or len(subject) > 250 or "@" in subject:
        raise HTTPException(422, "Нужен пользователь единого входа")
    try:
        email = normalize_email(str(body.get("email") or ""))
        if not email:
            raise ValueError()
    except ValueError:
        raise HTTPException(422, "Проверьте email") from None
    role = {"partner": "editor", "editor": "editor", "manager": "manager", "owner": "owner"}.get(body.get("role", "manager"))
    if role is None:
        raise HTTPException(422, "Неизвестная роль")
    pid = str(body.get("project_id") or os.getenv("STAFF_PROVISION_CRM_PROJECT_ID", "")).strip()
    allowed = {p.strip() for p in os.getenv("STAFF_PROVISION_CRM_PROJECT_IDS",
        os.getenv("STAFF_PROVISION_CRM_PROJECT_ID", "")).split(",") if p.strip()}
    if not pid or pid not in allowed:
        raise HTTPException(409, "Проект не разрешён отправителю")
    with deps.Session.begin() as db:
        if not db.scalar(select(Project).where(Project.id == pid).with_for_update()):
            raise HTTPException(409, "Проект не найден")
        # Serialize identity/email claims across projects in PostgreSQL.
        if db.bind.dialect.name == "postgresql":
            import hashlib
            from sqlalchemy import text
            for claim in sorted(["email:"+email, "identity:"+issuer+":"+subject]):
                number = int.from_bytes(hashlib.sha256(claim.encode()).digest()[:8], signed=True)
                db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": number})
        link = db.scalar(select(OidcLink).where(OidcLink.issuer == issuer, OidcLink.subject == subject).with_for_update())
        if link:
            if link.provisioning_status != "linked" or not link.account_id:
                raise HTTPException(409, "Связь входа требует решения владельца")
            account = db.get(Account, link.account_id)
            admin = db.get(Admin, account.admin_id) if account else None
            if not account or account.email.lower() != email or not admin or not admin.active:
                raise HTTPException(409, "Учётная запись требует решения владельца")
            if (admin.role == "owner") != (role == "owner"):
                raise HTTPException(409, "Роль владельца нельзя менять через интеграцию")
            if admin.role == "partner":
                admin.role = "editor"
        else:
            if role == "owner" or db.scalar(select(Account.id).where(func.lower(Account.email) == email)):
                raise HTTPException(409, "Email уже занят либо роль требует назначения владельцем")
            if db.scalar(select(func.count()).select_from(Admin).where(Admin.active.is_(True))) >= 40:
                raise HTTPException(409, "Достигнут предел сотрудников")
            aid = -(secrets.randbelow(2**50) + 1)
            admin = Admin(telegram_id=aid, role=role, active=True, connection_ids=[])
            db.add(admin)
            db.flush()
            account = Account(id=uid(), admin_id=aid, login="staff-"+uid(),
                password_hash=UNUSABLE_PASSWORD_HASH, email=email)
            db.add(account)
            db.flush()
            link = OidcLink(id=uid(), issuer=issuer, subject=subject, account_id=account.id,
                provisioning_status="linked", email_hint=email, created_at=now(), updated_at=now())
            db.add(link)
        if not db.scalar(select(Membership.id).where(Membership.admin_id == admin.telegram_id, Membership.project_id == pid)):
            db.add(Membership(id=uid(), admin_id=admin.telegram_id, project_id=pid))
        db.flush()
        audit(db, admin, "staff.provisioned", project_id=pid, link_id=link.id)
        return {"ok": True, "detail": "Доступ сотрудника сохранён", "account_id": account.id,
                "link_id": link.id, "idempotent": True}
