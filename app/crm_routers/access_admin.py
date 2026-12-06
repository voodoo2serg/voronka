"""Explicit super-admin role changes, isolated from automatic staff provisioning."""

import secrets
import os
from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import select, func, text
from app.access_admin_security import verified_command
from app import auth
from app.crm_models import Account, Membership, OidcLink, Profile
from app.crm_service import uid, audit
from app.crm_oidc_cutover import UNUSABLE_PASSWORD_HASH
from app.db import Admin, Project, Session, Event, now

router = APIRouter()


def account_view(db, account):
    admin = db.get(Admin, account.admin_id)
    links = list(db.scalars(select(OidcLink).where(OidcLink.account_id == account.id)))
    link = next(
        (
            v
            for v in links
            if v.issuer.rstrip("/") == os.getenv("ACCESS_ADMIN_ISSUER", "").rstrip("/")
        ),
        None,
    )
    from app.platform_policy import mode
    return {
        "platformPolicyMode": mode(),
        "email": account.email,
        "subject": link.subject if link else None,
        "role": admin.role if admin.active else "none",
        "active": admin.active,
        "projects": list(
            db.scalars(
                select(Membership.project_id).where(
                    Membership.admin_id == admin.telegram_id
                )
            )
        ),
    }


@router.post("/internal/access-admin")
async def access_admin(request: Request):
    command = await verified_command(request)
    from app.platform_revision import revision_guard
    with revision_guard(command, 'crm'):
        operation = command["operation"]
        with Session.begin() as db:
            if command.get('assignmentRevision') is not None and db.bind.dialect.name == 'postgresql':
                db.execute(text("SET LOCAL lock_timeout='10s'"))
                db.execute(text("SET LOCAL statement_timeout='30s'"))
            projects = [
                {"id": p.id, "name": p.name}
                for p in db.scalars(select(Project).order_by(Project.name))
            ]
            if operation == "directory":
                accounts = list(
                    db.scalars(select(Account).order_by(Account.created_at).limit(10001))
                )
                if len(accounts) > 10000:
                    raise HTTPException(
                        422, "Слишком много пользователей для одной выборки"
                    )
                sources = {}
                contact_rows = list(db.scalars(
                    select(Profile).limit(10001)
                ))
                if len(contact_rows) > 10000:
                    raise HTTPException(422, 'Слишком много контактов для одной выборки')
                contacts = []
                for profile in contact_rows:
                    contacts.append({'id': profile.id, 'name': profile.name, 'email': profile.email,
                                     'projectId': profile.project_id, 'source': profile.source,
                                     'createdAt': profile.created_at.isoformat()})
                    if not profile.email:
                        continue
                    sources.setdefault(profile.email.lower(), []).append(
                        {
                            "projectId": profile.project_id,
                            "source": profile.source,
                            "createdAt": profile.created_at.isoformat(),
                        }
                    )
                return {
                    "users": [account_view(db, a) for a in accounts],
                    "projects": projects,
                    "sources": sources,
                    "contacts": contacts,
                }
            target = command["target"]
            link = db.scalar(
                select(OidcLink)
                .where(
                    OidcLink.issuer == target["issuer"],
                    OidcLink.subject == target["subject"],
                )
                .with_for_update()
            )
            account = db.get(Account, link.account_id) if link and link.account_id else None
            if account and account.email.lower() != target["email"].lower():
                raise HTTPException(409, "Email связанного аккаунта не совпадает")
            if operation == "inspect":
                return (
                    account_view(db, account)
                    if account
                    else {"role": "none", "active": False, "projects": [], "platformPolicyMode": __import__("os").getenv("PLATFORM_ACCESS_MODE", "off")}
                )
            if (
                operation != "set_role"
                or not isinstance(command.get("role"), str)
                or command["role"] not in {"none", "manager", "editor", "owner"}
            ):
                raise HTTPException(422, "Неизвестная роль CRM")
            role = command["role"]
            if not account and role == "none":
                return {"role": "none", "active": False, "projects": [], "unchanged": True}
            if not account:
                if (
                    db.scalar(
                        select(Account.id).where(
                            func.lower(Account.email) == target["email"].lower()
                        )
                    )
                    or link
                ):
                    raise HTTPException(
                        409, "Существующий аккаунт нужно сначала связать с единым входом"
                    )
                aid = -(secrets.randbelow(2**50) + 1)
                admin = Admin(telegram_id=aid, role=role, active=True, connection_ids=[])
                db.add(admin)
                db.flush()
                account = Account(
                    id=uid(),
                    admin_id=aid,
                    login="staff-" + uid(),
                    password_hash=UNUSABLE_PASSWORD_HASH,
                    email=target["email"].lower(),
                    email_verified=True,
                )
                db.add(account)
                db.flush()
                link = OidcLink(
                    id=uid(),
                    issuer=target["issuer"],
                    subject=target["subject"],
                    account_id=account.id,
                    provisioning_status="linked",
                    email_hint=account.email,
                    created_at=now(),
                    updated_at=now(),
                )
                db.add(link)
            admin = db.get(Admin, account.admin_id)
            prior_change=db.scalar(select(Event).where(Event.kind=='crm.staff.superadmin_role_changed',Event.payload['target_subject'].as_string()==target['subject']).order_by(Event.created_at.desc()).limit(1))
            managed_revoked=bool(prior_change and (prior_change.payload or {}).get('platform_disabled') is True and link.provisioning_status=='revoked')
            if command.get('assignmentRevision') is not None and role!='none' and (link.provisioning_status=='conflict' or (not admin.active and not managed_revoked)):
                raise HTTPException(409,'native_staff_disabled')
            previous = {"role": admin.role, "active": admin.active}
            admin.active = role != "none"
            if role != "none":
                admin.role = role
            link.provisioning_status = "linked" if admin.active else "revoked"
            if "projects" in command:
                requested = command["projects"]
                if (
                    not isinstance(requested, list)
                    or len(requested) > 200
                    or any(not isinstance(p, str) for p in requested)
                ):
                    raise HTTPException(422, "Неверный список проектов")
                if set(requested) - {p["id"] for p in projects}:
                    raise HTTPException(422, "Проект не найден")
                existing = list(
                    db.scalars(
                        select(Membership).where(Membership.admin_id == admin.telegram_id)
                    )
                )
                for membership in existing:
                    if membership.project_id not in requested:
                        db.delete(membership)
                for pid in set(requested) - {v.project_id for v in existing}:
                    db.add(Membership(id=uid(), admin_id=admin.telegram_id, project_id=pid))
            db.flush()
            actor_link = db.scalar(
                select(OidcLink).where(
                    OidcLink.issuer == command["actor"]["issuer"],
                    OidcLink.subject == command["actor"]["subject"],
                )
            )
            actor_account = (
                db.get(Account, actor_link.account_id)
                if actor_link and actor_link.account_id
                else None
            )
            db.add(
                Event(
                    id=uid(),
                    kind="crm.staff.superadmin_role_changed",
                    actor_id=actor_account.admin_id if actor_account else None,
                    payload={
                        "actor_subject": command["actor"]["subject"],
                        "target_subject": target["subject"],
                        "previous": previous,
                        "role": role,
                        "request_id": command.get("requestId"),
                        'assignment_revision':command.get('assignmentRevision'),
                        'platform_disabled':bool(command.get('assignmentRevision') is not None and role=='none' and link.provisioning_status!='conflict' and (previous['active'] or managed_revoked)),
                    },
                )
            )
            result = account_view(db, account)
            aid = admin.telegram_id
        auth.revoke_sessions(aid)
        return result
