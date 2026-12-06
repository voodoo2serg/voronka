"""Narrow owner-authorized bridge; unrelated integration keys never grant access."""

import hashlib
import hmac
import json
import os
import re
import time
import uuid

import redis
from fastapi import HTTPException, Request


async def verified_command(request: Request) -> dict:
    secret = os.getenv("ACCESS_ADMIN_SECRET", "")
    issuer = os.getenv("ACCESS_ADMIN_ISSUER", "").rstrip("/")
    owner = os.getenv("ACCESS_SUPERADMIN_SUB", "")
    if len(secret) < 32 or not issuer.startswith("https://") or not owner:
        raise HTTPException(
            503,
            "Управление доступами ещё не подключено",
        )
    chunks = bytearray()
    async for chunk in request.stream():
        chunks.extend(chunk)
        if len(chunks) > 32768:
            raise HTTPException(413, "Слишком большой запрос")
    raw = bytes(chunks)
    if len(raw) > 32768:
        raise HTTPException(413, "Слишком большой запрос")
    stamp = request.headers.get("x-access-timestamp", "")
    nonce = request.headers.get("x-access-nonce", "")
    if not stamp.isdigit() or abs(time.time() - int(stamp)) > 60:
        raise HTTPException(401, "Срок подписи истёк")
    try:
        uuid.UUID(nonce)
    except ValueError:
        raise HTTPException(401, "Неверная подпись")
    expected = hmac.new(
        secret.encode(),
        b"access-admin-v1\n" + stamp.encode() + b"\n" + nonce.encode() + b"\n" + raw,
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(expected, request.headers.get("x-access-signature", "")):
        raise HTTPException(401, "Неверная подпись")
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeError):
        raise HTTPException(400, "Неверный формат") from None
    if not isinstance(body, dict) or set(body) - {
        "version",
        "operation",
        "actor",
        "target",
        "role",
        "courseId",
        "projects",
        "requestId",
        "assignmentRevision",
    }:
        raise HTTPException(422, "Неизвестные параметры")
    if (
        type(body.get("version")) is not int
        or body.get("version") != 1
        or body.get("actor") != {"issuer": issuer, "subject": owner}
    ):
        raise HTTPException(403, "Нужен супер-администратор")
    if not isinstance(body.get("operation"), str) or body["operation"] not in {
        "directory",
        "inspect",
        "set_role",
        "set_course_role",
        "set_apps",
    }:
        raise HTTPException(422, "Неизвестное действие")
    if body["operation"] != "directory":
        target = body.get("target")
        if not isinstance(target, dict) or set(target) - {
            "issuer",
            "subject",
            "email",
            "name",
        }:
            raise HTTPException(422, "Укажите пользователя")
        if (
            target.get("issuer") != issuer
            or not isinstance(target.get("email"), str)
            or len(target["email"]) > 254
            or not re.fullmatch(r"[^\s<>@]+@[^\s<>@]+\.[^\s<>@]+", target["email"])
        ):
            raise HTTPException(
                422,
                "Не удалось подтвердить пользователя",
            )
        try:
            uuid.UUID(target.get("subject", ""))
        except (ValueError, TypeError, AttributeError):
            raise HTTPException(
                422, "Нужна учётная запись единого входа"
            ) from None
        if target.get("name") is not None and (
            not isinstance(target["name"], str) or len(target["name"]) > 200
        ):
            raise HTTPException(422, "Неверное имя")
        if body["operation"].startswith("set_") and target["subject"] == owner:
            raise HTTPException(
                409,
                "Права супер-администратора защищены",
            )
    if body["operation"].startswith("set_"):
        try:
            uuid.UUID(body.get("requestId", ""))
        except (ValueError, TypeError, AttributeError):
            raise HTTPException(422, "Нужен номер действия") from None
    # A replay on another web worker is rejected too. Failure is closed.
    try:

        cache = redis.Redis.from_url(
            os.environ["REDIS_URL"], socket_connect_timeout=3, socket_timeout=3
        )
        accepted = cache.set("access-admin:nonce:" + nonce, "1", nx=True, ex=120)
    except (redis.RedisError, KeyError, ValueError, OSError):
        raise HTTPException(
            503, "Проверка подписи временно недоступна"
        ) from None
    if not accepted:
        raise HTTPException(409, "Этот запрос уже выполнен")
    return body
