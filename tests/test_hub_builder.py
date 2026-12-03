import json
import time
import uuid

import pytest
from app.hub_builder_auth import canonical, digest, signature

KEY = "synthetic-g3-only-dedicated-adapter-secret-key"
SPEC = {
    "schema_version": 1,
    "title": "Учебная цепочка",
    "channel": "email",
    "trigger": "synthetic.registration",
    "audience": "synthetic",
    "active": False,
    "steps": [
        {
            "key": "mail1",
            "subject": "Первое письмо",
            "body": "Добро пожаловать на учебный курс",
            "delay_seconds": 0,
        },
        {
            "key": "mail2",
            "subject": "Второе письмо",
            "body": "Учебное напоминание",
            "delay_seconds": 3600,
        },
    ],
}


def configure(monkeypatch, tmp_path, scope, native):
    files = {
        "keys": {"workspace": KEY},
        "bindings": {
            "workspace": {
                "scope": scope,
                "actors": {"hub-actor": native},
                "synthetic": True,
            }
        },
    }
    for name, value in files.items():
        (tmp_path / name).write_text(json.dumps(value))
    for k, v in {
        "AI_HUB_BUILDER_ENABLED": "1",
        "AI_HUB_BUILDER_KEYS_FILE": str(tmp_path / "keys"),
        "AI_HUB_BUILDER_BINDINGS_FILE": str(tmp_path / "bindings"),
    }.items():
        monkeypatch.setenv(k, v)


def send(
    client,
    scope,
    op="create",
    key="builder-fixture-001",
    payload=None,
    actor="hub-actor",
    signed=True,
):
    path = "/internal/ai-hub/builder"
    stamp = str(int(time.time()))
    nonce = str(uuid.uuid4())
    if payload is None and op == "create":
        payload = {
            "spec": SPEC,
            "signal": {
                "set_id": "00000000-0000-4000-8000-000000000001",
                "documents": [
                    "00000000-0000-4000-8000-00000000000" + str(i + 2)
                    for i in range(len(SPEC["steps"]))
                ],
                "snapshots": [
                    "00000000-0000-4000-8000-00000000000" + str(i + 5)
                    for i in range(len(SPEC["steps"]))
                ],
                "title": SPEC["title"],
            },
        }
    raw = canonical(
        {
            "workspace": "workspace",
            "actor": actor,
            "scope": scope,
            "operation": op,
            "operation_key": key,
            "plan_hash": digest(SPEC),
            "payload": SPEC if payload is None and op == "create" else payload or {},
        }
    ).encode()
    return client.post(
        path,
        content=raw,
        headers={
            "content-type": "application/json",
            "x-hub-builder-time": stamp,
            "x-hub-builder-nonce": nonce,
            "x-hub-builder-signature": signature(KEY, stamp, nonce, path, raw)
            if signed
            else "invalid",
        },
    )


from app.db import Admin, Funnel, Outbox, Project, Run, Version
from sqlalchemy import func, select

pytest_plugins = ("test_operational", "test_crm")


@pytest.fixture
def adapter(crm, monkeypatch, tmp_path):
    with crm.db.begin() as db:
        db.get(Project, "p").status = "ai_hub_test"
    configure(monkeypatch, tmp_path, "p", 123)
    return "p"


def test_native_graph_snapshots_are_idempotent_and_inactive(crm, adapter):
    r = send(crm.client, adapter)
    assert r.status_code == 200, r.text
    result = r.json()
    again = send(crm.client, adapter)
    assert again.status_code == 200, again.text
    assert again.json() == result
    with crm.db() as db:
        f = db.get(Funnel, result["objects"]["funnel_id"])
        v = db.get(Version, result["objects"]["version_id"])
        assert f.published_version_id is None and f.connection_ids == []
        assert v.graph["hub_test_only"] is True
        assert {n["type"] for n in v.graph["nodes"].values()} == {
            "text",
            "wait",
            "finish",
        }
        assert db.scalar(select(func.count()).select_from(Outbox)) == 0
        assert db.scalar(select(func.count()).select_from(Run)) == 0
    assert (
        crm.client.post(
            "/api/funnels/" + result["objects"]["funnel_id"] + "/publish"
        ).status_code
        == 409
    )
    assert crm.client.get(result["path"]).status_code == 200


def test_native_synthetic_and_actor_revocation(crm, adapter):
    assert send(crm.client, adapter, signed=False).status_code == 401
    assert send(crm.client, "secret").status_code == 401
    with crm.db.begin() as db:
        db.get(Admin, 123).active = False
    assert send(crm.client, adapter).status_code == 403
    with crm.db.begin() as db:
        db.get(Admin, 123).active = True
        db.get(Project, "p").status = "active"
    assert send(crm.client, adapter).status_code == 403


def test_native_compensation_refuses_concurrent_user_edit(crm, adapter):
    r = send(crm.client, adapter).json()
    with crm.db.begin() as db:
        db.get(Funnel, r["objects"]["funnel_id"]).revision += 1
    assert send(crm.client, adapter, op="compensate").status_code == 409
    second = send(crm.client, adapter, key="builder-fixture-002").json()
    result = send(crm.client, adapter, op="compensate", key="builder-fixture-002")
    assert result.status_code == 200, result.text
    with crm.db() as db:
        assert (
            db.get(Funnel, second["objects"]["funnel_id"]).published_version_id is None
        )
        assert db.scalar(select(func.count()).select_from(Version)) == 2
