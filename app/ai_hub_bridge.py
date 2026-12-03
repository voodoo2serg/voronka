"""Versioned same-origin host bridge. No admin credentials or browser Hub tokens."""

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
from pydantic import BaseModel, ConfigDict

VERSION = "g1-host-bridge-1"


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["list", "create", "history", "message", "cancel"]
    scope_id: str
    conversation_id: uuid.UUID | None = None
    job_id: uuid.UUID | None = None
    payload: dict = {}


async def read_command(request):
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > 8192:
            raise HTTPException(413, "Слишком большой запрос")
    try:
        return Command.model_validate_json(raw)
    except ValueError:
        raise HTTPException(422, "Проверьте параметры запроса") from None


def config():
    if os.getenv("AI_HUB_ENABLED", "0") != "1":
        return None
    try:
        key = pathlib.Path(os.environ["AI_HUB_BRIDGE_KEY_FILE"]).read_text().strip()
        mapping = json.loads(
            pathlib.Path(os.environ["AI_HUB_BINDINGS_FILE"]).read_text()
        )
        url = os.environ["AI_HUB_URL"]
        u = urlsplit(url)
        if (
            len(key) < 32
            or not isinstance(mapping, dict)
            or u.scheme != "http"
            or u.hostname not in {"hub-api", "127.0.0.1", "localhost"}
            or u.port != 8090
            or u.username
            or u.password
            or u.path not in {"", "/"}
            or u.query
            or u.fragment
        ):
            raise ValueError()
        return key, mapping, url
    except (OSError, ValueError, KeyError):
        return None


def csrf(key, actor, credential):
    return hmac.new(
        key.encode(),
        (
            "g1-csrf\0" + actor + "\0" + hashlib.sha256(credential.encode()).hexdigest()
        ).encode(),
        hashlib.sha256,
    ).hexdigest()


def metadata(actor, credential, scopes):
    cfg = config()
    if not cfg or not credential:
        return {"enabled": False, "scopes": []}
    key, mapping, _ = cfg
    visible = [
        {"id": str(x["id"]), "name": str(x["name"])}
        for x in scopes
        if str(x["id"]) in mapping
    ]
    return {
        "enabled": bool(visible),
        "scopes": visible,
        "csrf": csrf(key, actor, credential),
        "profile": "synthetic",
    }


async def forward(url, method, path, body, headers):
    async with httpx.AsyncClient(
        trust_env=False, follow_redirects=False, timeout=5
    ) as client:
        return await client.request(
            method,
            url.rstrip("/") + path,
            content=body,
            headers={**headers, "content-type": "application/json"},
        )


async def proxy(request: Request, command: Command, host, actor, credential, scopes):
    cfg = config()
    if not cfg or not credential:
        raise HTTPException(503, "Помощник пока выключен")
    key, mapping, url = cfg
    origin = request.headers.get("origin", "")
    allowed = {
        x.strip()
        for x in os.getenv("AI_HUB_BROWSER_ORIGINS", "").split(",")
        if x.strip()
    }
    if (
        not origin
        or origin not in allowed
        or request.headers.get("sec-fetch-site") == "cross-site"
    ):
        raise HTTPException(403, "Недопустимый источник запроса")
    if not hmac.compare_digest(
        request.headers.get("x-hub-csrf", ""), csrf(key, actor, credential)
    ):
        raise HTTPException(403, "Обновите страницу")
    if command.scope_id not in {str(x["id"]) for x in scopes} or not isinstance(
        mapping.get(command.scope_id), str
    ):
        raise HTTPException(403, "Проект недоступен")
    action = command.action
    method = "GET"
    path = "/v1/conversations"
    payload = {}
    if action == "create":
        method = "POST"
    elif action in {"history", "message", "cancel"}:
        if not command.conversation_id:
            raise HTTPException(422, "Выберите диалог")
        path += "/" + str(command.conversation_id)
        if action == "message":
            method = "POST"
            path += "/messages"
            payload = command.payload
        elif action == "cancel":
            if not command.job_id:
                raise HTTPException(422, "Нет активного ответа")
            method = "POST"
            path += "/jobs/" + str(command.job_id) + "/cancel"
    if action != "message" and command.payload:
        raise HTTPException(422, "Лишние параметры")
    raw = (
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        if method == "POST"
        else b""
    )
    if len(raw) > 4096:
        raise HTTPException(413, "Слишком длинный запрос")
    principal = {
        "actor": actor,
        "workspace": mapping[command.scope_id],
        "scope": command.scope_id,
        "audience": "solo-ai-hub",
        "data_class": "synthetic",
    }
    packed = (
        base64.urlsafe_b64encode(
            json.dumps(principal, sort_keys=True, separators=(",", ":")).encode()
        )
        .decode()
        .rstrip("=")
    )
    stamp = str(int(time.time()))
    nonce = str(uuid.uuid4())
    signed = "\n".join(
        [
            "hub-bridge-v1",
            host,
            stamp,
            nonce,
            method,
            path,
            hashlib.sha256(raw).hexdigest(),
            packed,
        ]
    )
    signature = hmac.new(key.encode(), signed.encode(), hashlib.sha256).hexdigest()
    try:
        response = await forward(
            url,
            method,
            path,
            raw,
            {
                "x-hub-host": host,
                "x-hub-time": stamp,
                "x-hub-nonce": nonce,
                "x-hub-principal": packed,
                "x-hub-signature": signature,
            },
        )
    except httpx.HTTPError:
        raise HTTPException(503, "Помощник временно недоступен") from None
    if response.status_code >= 400:
        try:
            code = response.json().get("code", "hub_error")
        except ValueError:
            code = "hub_error"
        raise HTTPException(
            response.status_code
            if response.status_code in {401, 403, 404, 409, 413, 422, 429, 503}
            else 503,
            code,
        )
    if len(response.content) > 262144:
        raise HTTPException(503, "Слишком большой ответ")
    return response.json()


def actor_id(host, native, issuer=None, subject=None):
    expected = os.getenv("AI_HUB_IDENTITY_ISSUER", "")
    key = (
        ("oidc\0" + issuer + "\0" + subject)
        if expected and issuer == expected and subject
        else host + "\0" + str(native)
    )
    return hashlib.sha256(key.encode()).hexdigest()
