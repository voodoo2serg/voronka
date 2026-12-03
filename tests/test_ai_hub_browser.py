"""Production CRM UI + native sessions + signed Hub API; synthetic CI only."""
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlparse

import pytest

pytestmark = pytest.mark.skipif(os.getenv("G1_CRM_BROWSER") != "1", reason="Explicit G1 browser job")
pytest_plugins = ("test_operational", "test_crm")


@pytest.mark.parametrize("width", [1440, 390])
def test_copilot_native_session_history_and_logout(crm, monkeypatch, tmp_path, width):
    from fastapi.testclient import TestClient
    from playwright.sync_api import sync_playwright, expect, TimeoutError as BrowserTimeout
    from app import ai_hub_bridge as bridge

    sys.path.insert(0, os.environ["G1_HUB_SOURCE"])
    from hub.api import create_app
    from hub.config import Settings

    # Browser routes simulate the production HTTPS origin with Secure cookies.
    monkeypatch.setenv("CRM_COOKIE_SECURE", "1")
    key = "synthetic-bridge-key-for-isolated-browser-test-only"
    for name, value in [
        ("keys", {"voronka": key}), ("bindings", {"voronka": {"p": "fixture-workspace"}}),
        ("host-bindings", {"p": "fixture-workspace"}), ("flags", {"enabled": True})
    ]:
        (tmp_path / name).write_text(json.dumps(value))
    (tmp_path / "key").write_text(key)
    for name, value in {
        "AI_HUB_ENABLED": "1", "AI_HUB_URL": "http://hub-api:8090",
        "AI_HUB_BRIDGE_KEY_FILE": str(tmp_path / "key"),
        "AI_HUB_BINDINGS_FILE": str(tmp_path / "host-bindings"),
        "AI_HUB_BROWSER_ORIGINS": "https://crm.test"
    }.items():
        monkeypatch.setenv(name, value)

    class FixtureProvider:
        async def chat(self, rows):
            return "Добро пожаловать на учебный курс!", {"prompt_eval_count": 35, "eval_count": 12}

    settings = Settings("sqlite:///" + str(tmp_path / "hub.sqlite"), str(tmp_path / "keys"),
                        str(tmp_path / "bindings"), str(tmp_path / "flags"), "sha256:" + "1" * 64)
    hub = create_app(settings, FixtureProvider())
    hub.state.store.migrate()
    hc = TestClient(hub)
    observed = []
    async def forward(url, method, path, body, headers):
        result = hc.request(method, path, content=body, headers={**headers, "content-type": "application/json"})
        observed.append((method, path, result.status_code, result.json().get("code")))
        if result.status_code == 200:
            for _ in range(4):
                await hub.state.workspace.knowledge.flush_one()
                await hub.state.workspace.jobs.once()
                await hub.state.runtime.once()
        return result
    monkeypatch.setattr(bridge, "forward", forward)
    crm.client.headers.pop("Authorization", None)
    root = Path("web/out").resolve()
    artifacts = Path(os.environ["G1_BROWSER_ARTIFACTS"])
    artifacts.mkdir(parents=True, exist_ok=True)
    def serve(route):
        req = route.request
        path = urlparse(req.url).path
        if not req.url.startswith("https://crm.test/"):
            route.abort()
            return
        if path.startswith("/api/"):
            headers = {k: v for k, v in req.headers.items() if k.lower() in
                       {"authorization", "cookie", "content-type", "origin", "sec-fetch-site", "x-hub-csrf"}}
            response = crm.client.request(req.method, req.url.split("crm.test", 1)[1],
                                          headers=headers, content=req.post_data_buffer)
            out_headers = {k: v for k, v in response.headers.items() if k.lower() not in {"content-encoding", "content-length"}}
            if path.startswith("/api/crm/ai/"):
                observed.append(("native", path, response.status_code, response.json().get("detail") if "application/json" in response.headers.get("content-type","") else "asset"))
            route.fulfill(status=response.status_code, body=response.content, headers=out_headers)
            return
        import mimetypes
        file = root / path.removeprefix("/crm/").lstrip("/")
        if file.is_dir():
            file = file / "index.html"
        route.fulfill(status=200 if file.is_file() else 404,
                      body=file.read_bytes() if file.is_file() else b"",
                      content_type=mimetypes.guess_type(str(file))[0] or "application/octet-stream")

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": width, "height": 844 if width == 390 else 1000})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)[:200]))
            page.route("**/*", serve)
            page.goto("https://crm.test/crm/?breakglass=1")
            expect(page.locator("solo-copilot #launch")).to_have_count(0)
            page.get_by_label("Логин", exact=True).fill("owner")
            page.get_by_label("Пароль", exact=True).fill("owner-password-123")
            page.get_by_role("button", name="Аварийный вход", exact=True).click()
            try:
                page.locator("solo-copilot #launch").wait_for(state="visible", timeout=8000)
            except BrowserTimeout:
                meta = page.evaluate("async()=>{const r=await fetch(\"/api/crm/ai/meta\");const d=await r.json();return {status:r.status,enabled:d.enabled};}")
                diagnosis = page.evaluate("()=>{const e=document.querySelector('solo-copilot');return {epoch:e?.epoch,base:e?.base,enabled:e?.meta?.enabled,content:!!e?.shadowRoot?.textContent};}")
                raise AssertionError((meta, diagnosis, errors)) from None
            page.locator("solo-copilot #launch").click()
            page.locator("solo-copilot #text").fill("Придумай приветствие для учебного курса")
            page.locator("solo-copilot #confirmed").check()
            page.locator("solo-copilot #send").click()
            try:
                expect(page.locator("solo-copilot .assistant").last).to_contain_text("Добро пожаловать")
            except AssertionError:
                raise AssertionError((page.locator("solo-copilot #status").inner_text(), observed, errors)) from None
            page.screenshot(path=str(artifacts / f"crm-{width}.png"))
            page.locator("solo-copilot #close").click()
            page.reload()
            page.locator("solo-copilot #launch").wait_for(state="visible")
            page.locator("solo-copilot #launch").click()
            expect(page.locator("solo-copilot .assistant").last).to_contain_text("Добро пожаловать")
            page.locator("solo-copilot #close").click()
            import importlib.util
            scenario_path = Path(os.environ["G1_HUB_SOURCE"]) / "tools/g2_browser_scenario.py"
            spec = importlib.util.spec_from_file_location("g2_browser_scenario", scenario_path)
            scenario = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(scenario)
            # Direct model transport for this test shares the same Runtime/JobEngine.
            scenario.exercise_control(page, "https://crm.test/api/crm/ai", width, artifacts)
            page.goto("https://crm.test/crm/?breakglass=1")
            page.get_by_role("button", name="Выйти", exact=True).first.click()
            expect(page.locator("solo-copilot #launch")).to_have_count(0)
            browser.close()
    finally:
        hc.close()
        hub.state.store.engine.dispose()
