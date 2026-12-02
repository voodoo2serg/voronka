import hashlib
import hmac
import json
import time
import uuid
from unittest.mock import Mock
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from app.access_admin_security import verified_command

SECRET = "owner-bridge-" + "x" * 40
ISSUER = "https://idp.example.invalid/realms/solo"
OWNER = "11111111-1111-4111-8111-111111111111"
TARGET = "22222222-2222-4222-8222-222222222222"


@pytest.fixture
def bridge(monkeypatch):
    monkeypatch.setenv("ACCESS_ADMIN_SECRET", SECRET)
    monkeypatch.setenv("ACCESS_ADMIN_ISSUER", ISSUER)
    monkeypatch.setenv("ACCESS_SUPERADMIN_SUB", OWNER)
    monkeypatch.setenv("REDIS_URL", "redis://fixture.invalid")
    seen = set()

    def claim(key, value, **kw):
        if key in seen:
            return False
        seen.add(key)
        return True

    import redis

    cache = Mock()
    cache.set.side_effect = claim
    monkeypatch.setattr(redis.Redis, "from_url", Mock(return_value=cache))
    app = FastAPI()

    @app.post("/bridge")
    async def command(request: Request):
        value = await verified_command(request)
        return {"operation": value["operation"]}

    client = TestClient(app)

    def send(body=None, stamp=None, nonce=None, secret=SECRET, raw=None):
        raw = (
            raw
            if raw is not None
            else json.dumps(
                body
                or {
                    "version": 1,
                    "operation": "directory",
                    "actor": {"issuer": ISSUER, "subject": OWNER},
                }
            ).encode()
        )
        stamp = str(int(time.time())) if stamp is None else str(stamp)
        nonce = nonce or str(uuid.uuid4())
        sig = hmac.new(
            secret.encode(),
            b"access-admin-v1\n"
            + stamp.encode()
            + b"\n"
            + nonce.encode()
            + b"\n"
            + raw,
            hashlib.sha256,
        ).hexdigest()
        return client.post(
            "/bridge",
            content=raw,
            headers={
                "content-type": "application/json",
                "x-access-timestamp": stamp,
                "x-access-nonce": nonce,
                "x-access-signature": sig,
            },
        )

    return send


def command(**changes):
    return {
        "version": 1,
        "operation": "set_role",
        "actor": {"issuer": ISSUER, "subject": OWNER},
        "target": {
            "issuer": ISSUER,
            "subject": TARGET,
            "email": "person@example.invalid",
        },
        "role": "admin",
        **changes,
    }


def test_valid_signature_and_dedicated_key(bridge):
    assert bridge().status_code == 200
    assert bridge(secret="an-unrelated-staff-provision-key").status_code == 401


def test_signed_actor_is_not_a_user_supplied_role(bridge):
    assert (
        bridge(command(actor={"issuer": ISSUER, "subject": TARGET})).status_code == 403
    )
    assert (
        bridge(
            command(actor={"issuer": "https://evil.invalid", "subject": OWNER})
        ).status_code
        == 403
    )


@pytest.mark.parametrize("delta", [-120, 120])
def test_expired_or_future_signature_fails(bridge, delta):
    assert bridge(stamp=int(time.time()) + delta).status_code == 401


def test_replay_is_rejected(bridge):
    nonce = str(uuid.uuid4())
    assert bridge(nonce=nonce).status_code == 200
    assert bridge(nonce=nonce).status_code == 409


def test_superadmin_cannot_be_demoted(bridge):
    assert (
        bridge(
            command(
                target={
                    "issuer": ISSUER,
                    "subject": OWNER,
                    "email": "owner@example.invalid",
                },
                role="none",
            )
        ).status_code
        == 409
    )


def test_another_issuer_and_unknown_operations_fail(bridge):
    assert (
        bridge(
            command(
                target={
                    "issuer": "https://evil.invalid",
                    "subject": TARGET,
                    "email": "person@example.invalid",
                }
            )
        ).status_code
        == 422
    )
    assert bridge(command(operation="run_shell")).status_code == 422
    assert bridge(command(sql="DROP TABLE users")).status_code == 422


def test_bounded_body_and_malformed_json(bridge):
    assert bridge(raw=b"x" * 32769).status_code == 413
    assert bridge(raw=b"{").status_code == 400
    assert bridge(raw=b"[]").status_code == 422


def test_missing_settings_fail_closed(bridge, monkeypatch):
    monkeypatch.delenv("ACCESS_ADMIN_SECRET")
    assert bridge().status_code == 503


def test_replay_store_failure_does_not_authorize(bridge, monkeypatch):
    import redis

    monkeypatch.setattr(
        redis.Redis, "from_url", Mock(side_effect=redis.ConnectionError("unavailable"))
    )
    assert bridge().status_code == 503
