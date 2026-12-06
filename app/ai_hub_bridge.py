"""Versioned same-origin BFF. Caller identity/capabilities are native server values."""
import base64
import hashlib
import hmac
import json
import os
import pathlib
import time
import uuid
from typing import Literal
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

VERSION = "g3-host-bridge-1"
BASE_CAPS = ("builder.write", "chat", "history.export", "memory.write")
ADMIN_CAPS = (*BASE_CAPS, "memory.review", "knowledge.manage", "hub.manage", "inspect")


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["list", "create", "history", "message", "cancel", "workspace"]
    scope_id: str
    conversation_id: uuid.UUID | None = None
    job_id: uuid.UUID | None = None
    payload: dict = Field(default_factory=dict)


async def read_bytes(request, limit=8192):
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > limit:
            raise HTTPException(413, "Слишком большой запрос")
    return bytes(raw)


async def read_command(request):
    try:
        return Command.model_validate_json(await read_bytes(request, 18000))
    except ValueError:
        raise HTTPException(422, "Проверьте параметры запроса") from None


def config():
    if os.getenv("AI_HUB_ENABLED", "0") != "1":
        return None
    try:
        key = pathlib.Path(os.environ["AI_HUB_BRIDGE_KEY_FILE"]).read_text().strip()
        mapping = json.loads(pathlib.Path(os.environ["AI_HUB_BINDINGS_FILE"]).read_text())
        url = os.environ["AI_HUB_URL"]
        u = urlsplit(url)
        if (
            len(key) < 32 or not isinstance(mapping, dict) or u.scheme != "http"
            or u.hostname not in {"hub-api", "127.0.0.1", "localhost"} or u.port != 8090
            or u.username or u.password or u.path not in {"", "/"} or u.query or u.fragment
        ):
            raise ValueError()
        return key, mapping, url
    except (OSError, ValueError, KeyError):
        return None


def csrf(key, actor, credential):
    text = "g1-csrf\0" + actor + "\0" + hashlib.sha256(credential.encode()).hexdigest()
    return hmac.new(key.encode(), text.encode(), hashlib.sha256).hexdigest()


def data_class(scope_id, workspace):
    # Separate server file, scoped to native IDs; never accepted from the browser.
    try:
        value=json.loads(pathlib.Path(os.environ['AI_HUB_WORKING_BINDINGS_FILE']).read_text())
        if not isinstance(value,dict) or any(not isinstance(k,str) or not isinstance(v,str) for k,v in value.items()):return 'synthetic'
        return 'production' if value.get(scope_id)==workspace else 'synthetic'
    except (OSError,ValueError,TypeError,KeyError):return 'synthetic'


def metadata(actor, credential, scopes, capabilities=BASE_CAPS):
    cfg = config()
    if not cfg or not credential:
        return {"enabled": False, "scopes": []}
    key, mapping, _ = cfg
    visible = [{"id": str(x["id"]), "name": str(x["name"]), "data_class":data_class(str(x['id']),mapping[str(x['id'])])} for x in scopes if str(x["id"]) in mapping]
    profiles={x['data_class'] for x in visible}
    return {"enabled": bool(visible), "scopes": visible, "csrf": csrf(key, actor, credential),
            "profile": next(iter(profiles)) if len(profiles)==1 else "mixed" if profiles else "synthetic", "capabilities": list(capabilities)}


def browser_access(request, scope_id, actor, credential, scopes, mutation=True):
    cfg = config()
    if not cfg or not credential:
        raise HTTPException(503, "Помощник пока выключен")
    key, mapping, _ = cfg
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "Недопустимый источник запроса")
    if mutation:
        origin = request.headers.get("origin", "")
        allowed = {x.strip() for x in os.getenv("AI_HUB_BROWSER_ORIGINS", "").split(",") if x.strip()}
        if not origin or origin not in allowed:
            raise HTTPException(403, "Недопустимый источник запроса")
        if not hmac.compare_digest(request.headers.get("x-hub-csrf", ""), csrf(key, actor, credential)):
            raise HTTPException(403, "Обновите страницу")
    if scope_id not in {str(x["id"]) for x in scopes} or not isinstance(mapping.get(scope_id), str):
        raise HTTPException(403, "Проект недоступен")
    return cfg


def headers(key, host, actor, workspace, scope_id, capabilities, method, path, raw):
    principal = {"actor": actor, "workspace": workspace, "scope": scope_id,
                 "audience": "solo-ai-hub", "data_class": data_class(scope_id,workspace), "caps": sorted(capabilities)}
    if isinstance(actor, BoundActor):
        principal['identity'] = {'issuer': actor.issuer, 'subject': actor.subject}
    packed = base64.urlsafe_b64encode(json.dumps(principal, sort_keys=True, separators=(",", ":")).encode()).decode().rstrip("=")
    stamp = str(int(time.time()))
    nonce = str(uuid.uuid4())
    signed = "\n".join(["hub-bridge-v1", host, stamp, nonce, method, path, hashlib.sha256(raw).hexdigest(), packed])
    sig = hmac.new(key.encode(), signed.encode(), hashlib.sha256).hexdigest()
    return {"x-hub-host": host, "x-hub-time": stamp, "x-hub-nonce": nonce,
            "x-hub-principal": packed, "x-hub-signature": sig}


async def forward(url, method, path, body, signed, content_type="application/json", limit=262144):
    async with (
        httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=30) as client,
        client.stream(method, url.rstrip("/") + path, content=body,
                      headers={**signed, "content-type": content_type}) as result,
    ):
        raw = bytearray()
        async for chunk in result.aiter_bytes():
            raw.extend(chunk)
            if len(raw) > limit:
                raise HTTPException(503, "Слишком большой ответ")
        return httpx.Response(result.status_code, content=bytes(raw), headers=result.headers)


def ensure_success(response):
    if response.status_code >= 400:
        try:
            code = response.json().get("code", "hub_error")
        except ValueError:
            code = "hub_error"
        status = response.status_code if response.status_code in {401,403,404,409,413,422,429,503} else 503
        raise HTTPException(status, code)


async def proxy(request: Request, command: Command, host, actor, credential, scopes, capabilities=BASE_CAPS):
    key, mapping, url = browser_access(request, command.scope_id, actor, credential, scopes)
    action = command.action
    method, path, payload = "GET", "/v1/conversations", {}
    if action == "create":
        method = "POST"
    elif action == "workspace":
        method, path, payload = "POST", "/v1/workspace", command.payload
    elif action in {"history", "message", "cancel"}:
        if not command.conversation_id:
            raise HTTPException(422, "Выберите диалог")
        path += "/" + str(command.conversation_id)
        if action == "message":
            method, path, payload = "POST", path + "/messages", command.payload
        elif action == "cancel":
            if not command.job_id:
                raise HTTPException(422, "Нет активного ответа")
            method, path = "POST", path + "/jobs/" + str(command.job_id) + "/cancel"
    if action not in {"message", "workspace"} and command.payload:
        raise HTTPException(422, "Лишние параметры")
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode() if method == "POST" else b""
    if len(raw) > (18000 if action == "workspace" else 6500):
        raise HTTPException(413, "Слишком длинный запрос")
    signed = headers(key, host, actor, mapping[command.scope_id], command.scope_id, capabilities, method, path, raw)
    try:
        response = await forward(url, method, path, raw, signed)
    except httpx.HTTPError:
        raise HTTPException(503, "Помощник временно недоступен") from None
    ensure_success(response)
    try:
        return response.json()
    except ValueError:
        raise HTTPException(503, "Помощник временно недоступен") from None


async def file_proxy(request, scope_id, fid, host, actor, credential, scopes, capabilities=BASE_CAPS):
    method = "GET" if fid else "POST"
    key, mapping, url = browser_access(request, scope_id, actor, credential, scopes, mutation=method == "POST")
    if method == "POST" and "knowledge.manage" not in capabilities:
        raise HTTPException(403, "Нет права загружать материалы")
    path = "/v1/files" + ("/" + str(uuid.UUID(str(fid))) if fid else "")
    raw = await read_bytes(request, 2 * 1024 * 1024 + 16384) if method == "POST" else b""
    content_type = request.headers.get("content-type", "")
    if method == "POST" and (not content_type.startswith("multipart/form-data;") or len(content_type) > 200):
        raise HTTPException(422, "Выберите файл")
    signed = headers(key, host, actor, mapping[scope_id], scope_id, capabilities, method, path, raw)
    try:
        response = await forward(url, method, path, raw, signed, content_type, 2 * 1024 * 1024 + 16384)
    except httpx.HTTPError:
        raise HTTPException(503, "Материалы временно недоступны") from None
    ensure_success(response)
    return response


class BoundActor(str):
    def __new__(cls, value, issuer, subject):
        obj = super().__new__(cls, value)
        obj.issuer, obj.subject = issuer, subject
        return obj


def actor_id(host, native, issuer=None, subject=None):
    expected = os.getenv("AI_HUB_IDENTITY_ISSUER", "")
    text = "oidc\0" + issuer + "\0" + subject if expected and issuer == expected and subject else host + "\0" + str(native)
    value = hashlib.sha256(text.encode()).hexdigest()
    return BoundActor(value, issuer, subject) if expected and issuer == expected and subject else value


def admin_html(base, home):
    # Both values are fixed native router constants, never browser inputs.
    return ('<!doctype html><html lang="ru"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>Помощник · Соло-PR</title><body>'
            '<script type="module" src="' + base + '/control.js" data-hub-control data-base="'
            + base + '" data-home="' + home + '"></script></body></html>')
