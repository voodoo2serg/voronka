"""Production CRM UI + native HTTPS session + separately installed Hub API/worker."""
import importlib.util
import json
import mimetypes
import os
from pathlib import Path
import subprocess
import time
from urllib.parse import urlparse
import urllib.request

import pytest

pytestmark=pytest.mark.skipif(os.getenv("G1_CRM_BROWSER")!="1",reason="Explicit isolated browser job")
pytest_plugins=("test_operational","test_crm")


@pytest.mark.parametrize("width",[1440,390])
def test_copilot_native_session_history_and_control(crm,monkeypatch,tmp_path,width):
    from playwright.sync_api import sync_playwright,expect
    key="synthetic-native-browser-bridge-key-never-use-in-production"
    for name,value in [("keys",{"voronka":key}),("bindings",{"voronka":{"p":"fixture-workspace"}}),("host-bindings",{"p":"fixture-workspace"}),("flags",{"enabled":True})]:
        (tmp_path/name).write_text(json.dumps(value))
    (tmp_path/"key").write_text(key)
    for name,value in {
        "CRM_COOKIE_SECURE":"1","AI_HUB_ENABLED":"1","AI_HUB_URL":"http://127.0.0.1:8090",
        "AI_HUB_BRIDGE_KEY_FILE":str(tmp_path/"key"),"AI_HUB_BINDINGS_FILE":str(tmp_path/"host-bindings"),
        "AI_HUB_BROWSER_ORIGINS":"https://crm.test"
    }.items():monkeypatch.setenv(name,value)
    hub=Path(os.environ["G1_HUB_SOURCE"])
    log=(tmp_path/"hub-private.log").open("wb")
    process=subprocess.Popen([os.environ["HUB_FIXTURE_PYTHON"],str(hub/"tools/browser_hub_fixture.py")],
        env={**os.environ,"G2_HUB_BROWSER_FIXTURE":"1","G1_FIXTURE_DIR":str(tmp_path)},stdout=log,stderr=log)
    crm.client.headers.pop("Authorization",None)
    root=Path("web/out").resolve();artifacts=Path(os.environ["G1_BROWSER_ARTIFACTS"]);artifacts.mkdir(parents=True,exist_ok=True)
    def serve(route):
        req=route.request;path=urlparse(req.url).path
        if not req.url.startswith("https://crm.test/"):
            route.abort();return
        if path.startswith("/api/"):
            headers={k:v for k,v in req.headers.items() if k.lower() in {"authorization","cookie","content-type","origin","sec-fetch-site","x-hub-csrf"}}
            response=crm.client.request(req.method,req.url.split("crm.test",1)[1],headers=headers,content=req.post_data_buffer)
            out={k:v for k,v in response.headers.items() if k.lower() not in {"content-encoding","content-length"}}
            route.fulfill(status=response.status_code,body=response.content,headers=out);return
        file=root/path.removeprefix("/crm/").lstrip("/")
        if file.is_dir():file=file/"index.html"
        route.fulfill(status=200 if file.is_file() else 404,body=file.read_bytes() if file.is_file() else b"",content_type=mimetypes.guess_type(str(file))[0] or "application/octet-stream")
    try:
        for _ in range(100):
            if process.poll() is not None:raise AssertionError((tmp_path/"hub-private.log").read_text()[-3000:])
            try:
                urllib.request.urlopen("http://127.0.0.1:8090/health/ready",timeout=.5);break
            except OSError:time.sleep(.2)
        else:raise AssertionError("Hub did not become ready")
        with sync_playwright() as pw:
            browser=pw.chromium.launch();page=browser.new_page(viewport={"width":width,"height":844 if width==390 else 1000})
            page.route("**/*",serve);page.goto("https://crm.test/crm/?breakglass=1")
            expect(page.locator("solo-copilot #launch")).to_have_count(0)
            page.get_by_label("Логин",exact=True).fill("owner");page.get_by_label("Пароль",exact=True).fill("owner-password-123")
            page.get_by_role("button",name="Аварийный вход",exact=True).click()
            page.locator("button.project-card").filter(has_text="Соло-PR").click()
            page.locator("solo-copilot #launch").wait_for(state="visible");page.locator("solo-copilot #launch").click()
            page.locator("solo-copilot #text").fill("Придумай приветствие для учебного курса")
            page.locator("solo-copilot #confirmed").check();page.locator("solo-copilot #send").click()
            expect(page.locator("solo-copilot .assistant").last).to_contain_text("Добро пожаловать",timeout=12000)
            page.screenshot(path=str(artifacts/f"crm-{width}.png"));page.locator("solo-copilot #close").click()
            page.reload();page.locator("solo-copilot #launch").wait_for(state="visible");page.locator("solo-copilot #launch").click()
            expect(page.locator("solo-copilot .assistant").last).to_contain_text("Добро пожаловать")
            page.locator("solo-copilot #close").click()
            spec=importlib.util.spec_from_file_location("g2_browser_scenario",hub/"tools/g2_browser_scenario.py")
            scenario=importlib.util.module_from_spec(spec);spec.loader.exec_module(scenario)
            scenario.exercise_control(page,"https://crm.test/api/crm/ai",width,artifacts)
            spec3=importlib.util.spec_from_file_location("g3_browser_scenario",hub/"tools/g3_browser_scenario.py")
            scenario3=importlib.util.module_from_spec(spec3);spec3.loader.exec_module(scenario3)
            scenario3.exercise_builder(page,"https://crm.test/api/crm/ai",width,artifacts)
            spec4=importlib.util.spec_from_file_location("g4_browser_scenario",hub/"tools/g4_browser_scenario.py")
            scenario4=importlib.util.module_from_spec(spec4);spec4.loader.exec_module(scenario4)
            scenario4.exercise_pilot(page,"https://crm.test/api/crm/ai",width,artifacts)
            page.goto("https://crm.test/crm/?breakglass=1")
            page.get_by_role("button",name="Выйти",exact=True).first.click()
            expect(page.locator("solo-copilot #launch")).to_have_count(0)
            browser.close()
    finally:
        process.terminate();process.wait(timeout=20);log.close()
