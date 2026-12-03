"""Dedicated signed Hub-to-service requests. Never use native admin or model credentials."""

import hashlib
import hmac
import json
import os
import time
import uuid
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import select


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def signature(key, stamp, nonce, path, body):
    return hmac.new(
        key.encode(),
        (
            "\n".join(
                ["hub-builder-v1", stamp, nonce, path, hashlib.sha256(body).hexdigest()]
            )
        ).encode(),
        hashlib.sha256,
    ).hexdigest()


async def authenticate(request, db, Nonce):
    if os.getenv("AI_HUB_BUILDER_ENABLED") != "1":
        raise HTTPException(503, "builder_disabled")
    try:
        raw = await request.body()
        if len(raw) > 24000:
            raise ValueError()
        body = json.loads(raw)
        if set(body) != {
            "workspace",
            "actor",
            "scope",
            "operation",
            "operation_key",
            "plan_hash",
            "payload",
        }:
            raise ValueError()
        if any(
            not isinstance(body[k], str) or not 1 <= len(body[k]) <= 150
            for k in [
                "workspace",
                "actor",
                "scope",
                "operation",
                "operation_key",
                "plan_hash",
            ]
        ):
            raise ValueError()
        if body["operation"] not in {
            "capabilities",
            "create",
            "lookup",
            "compensate",
        } or not isinstance(body["payload"], dict):
            raise ValueError()
        stamp = request.headers["x-hub-builder-time"]
        nonce = request.headers["x-hub-builder-nonce"]
        if abs(time.time() - int(stamp)) > 15 or str(uuid.UUID(nonce)) != nonce:
            raise ValueError()
        mapping = json.loads(
            Path(os.environ["AI_HUB_BUILDER_BINDINGS_FILE"]).read_text()
        )[body["workspace"]]
        if mapping["synthetic"] is not True or mapping["scope"] != body["scope"]:
            raise ValueError()
        native = mapping["actors"][body["actor"]]
        key = json.loads(Path(os.environ["AI_HUB_BUILDER_KEYS_FILE"]).read_text())[
            body["workspace"]
        ]
        if len(key) < 32 or not hmac.compare_digest(
            signature(key, stamp, nonce, request.url.path, raw),
            request.headers["x-hub-builder-signature"],
        ):
            raise ValueError()
        if db.scalar(select(Nonce.nonce).where(Nonce.nonce == nonce)):
            raise ValueError()
        db.add(Nonce(nonce=nonce, created=time.time()))
        db.flush()
        return body, native
    except (OSError, ValueError, TypeError, KeyError):
        raise HTTPException(401, "builder_delegation_denied") from None
