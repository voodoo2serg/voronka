"""Production export + actual CRM API, with synthetic contacts and no external sends."""
import mimetypes,os,re
from pathlib import Path
from urllib.parse import urlparse
import pytest
from test_crm import crm
from test_operational import system
from test_inbox_board import enabled,conversation
from app import person_graph
pytestmark=pytest.mark.skipif(os.getenv('RUN_BROWSER')!='1',reason='Browser job only')

def serve_app(page,crm):
    root=Path('web/out').resolve();crm.client.headers.pop('Authorization',None)
    def serve(route):
        req=route.request;path=urlparse(req.url).path
        if path.startswith('/api/'):
            headers={k:v for k,v in req.headers.items() if k.lower() in {'authorization','content-type','cookie'}}
            r=crm.client.request(req.method,req.url.split('crm.test',1)[1],headers=headers,content=req.post_data_buffer)
            route.fulfill(status=r.status_code,body=r.content,content_type=r.headers.get('content-type','application/json'),headers={'set-cookie':r.headers['set-cookie']} if 'set-cookie' in r.headers else {})
        else:
            file=root/path.removeprefix('/crm/').lstrip('/')
            if file.is_dir():file=file/'index.html'
            route.fulfill(status=200 if file.is_file() else 404,body=file.read_bytes() if file.is_file() else b'',content_type=mimetypes.guess_type(str(file))[0] or 'application/octet-stream')
    page.route('**/*',lambda route:route.abort())
    page.route('https://crm.test/**',serve)
    page.goto('https://crm.test/crm/?breakglass=1');page.get_by_label('Логин',exact=True).fill('owner');page.get_by_label('Пароль',exact=True).fill('owner-password-123');page.get_by_role('button',name='Аварийный вход',exact=True).click();page.locator('button.project-card').filter(has_text='Соло-PR').click()

@pytest.mark.parametrize('width',[1440,390])
def test_activity_filters_clients_thread_and_settings(enabled,width,tmp_path):
    from playwright.sync_api import sync_playwright,expect
    a=conversation(enabled,count=100);conversation(enabled,number=2,name='Илья')
    with enabled.db.begin() as db:person_graph.record_interaction(db,person_id=a['person_id'],project_id='p',kind='diagnostic.completed',direction='system',payload={'diagnostic_id':'demo','summary':{'effort':20}})
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=os.getenv('PLAYWRIGHT_EXECUTABLE_PATH') or None)
        page=browser.new_page(viewport={'width':width,'height':1000});errors=[];page.on('pageerror',lambda e:errors.append(str(e)));serve_app(page,enabled)
        page.goto('https://crm.test/crm/?breakglass=1#activity')
        metric=lambda k:page.locator('[data-metric="'+k+'"]')
        expect(metric('tickets')).to_have_text('3');expect(metric('clients')).to_have_text('2');expect(metric('messages')).to_have_text('101')
        page.get_by_label('Проект доски',exact=True).select_option('p')
        page.get_by_label('Технические события',exact=True).uncheck();expect(metric('tickets')).to_have_text('2')
        page.get_by_label('Выбор клиентов',exact=True).select_option('one');page.get_by_role('radio',name='Анна',exact=False).check();expect(metric('clients')).to_have_text('1');expect(metric('messages')).to_have_text('100')
        page.locator('.ab-ticket').click();dialog=page.get_by_role('dialog',name='Карточка обращения')
        expect(dialog.locator('.ab-message')).to_have_count(50);dialog.get_by_role('button',name='Предыдущие сообщения',exact=True).click();expect(dialog.locator('.ab-message')).to_have_count(100)
        dialog.locator('textarea').fill('Внутренняя заметка — без отправки');dialog.get_by_role('button',name='Сохранить внутреннюю заметку',exact=True).click();expect(dialog.get_by_text('Внутренняя заметка — без отправки',exact=True)).to_be_visible()
        dialog.get_by_label('Закрыть обращение',exact=True).click()
        page.get_by_label('Выбор клиентов',exact=True).select_option('selected');page.get_by_role('checkbox',name='Анна',exact=False).check();page.get_by_role('checkbox',name='Илья',exact=False).check();expect(metric('clients')).to_have_text('2')
        page.get_by_label('Выбор клиентов',exact=True).select_option('unassigned');expect(metric('tickets')).to_have_text('0')
        page.get_by_label('Выбор клиентов',exact=True).select_option('all');expect(metric('tickets')).to_have_text('2')
        page.get_by_role('button',name='Настройки обращений',exact=False).click();page.get_by_label('Вид отображения',exact=True).select_option('compact');page.get_by_label('Закрыть настройки тикетов',exact=True).click();expect(page.locator('.view-compact')).to_be_visible()
        page.get_by_label('Технические события',exact=True).check();expect(metric('tickets')).to_have_text('3')
        folder=Path(os.getenv('CRM_SCREENSHOT_DIR',str(tmp_path)));folder.mkdir(parents=True,exist_ok=True);page.evaluate('window.scrollTo(0,0)');page.screenshot(path=str(folder/f'inbox-crm-{width}.png'),full_page=True)
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        assert page.locator('.ab-columns').evaluate('(e)=>e.scrollWidth>e.clientWidth')
        assert not errors;browser.close()


def test_close_during_note_save_does_not_reopen_ticket(enabled):
    from playwright.sync_api import sync_playwright,expect
    conversation(enabled,count=1)
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=os.getenv('PLAYWRIGHT_EXECUTABLE_PATH') or None)
        page=browser.new_page(viewport={'width':1440,'height':1000});serve_app(page,enabled)
        page.goto('https://crm.test/crm/?breakglass=1#activity');page.locator('.ab-ticket').click()
        dialog=page.get_by_role('dialog',name='Карточка обращения');pending=[]
        def hold(route):
            request=route.request
            headers={k:v for k,v in request.headers.items() if k.lower() in {'authorization','content-type','cookie'}}
            response=enabled.client.request(request.method,request.url.split('crm.test',1)[1],headers=headers,content=request.post_data_buffer)
            pending.append((route,response));page.evaluate('window.__noteResponseHeld=true')
        page.route('https://crm.test/api/crm/inbox-board/tickets/*/commands',hold)
        dialog.locator('textarea').fill('Заметка с задержанным ответом')
        dialog.get_by_role('button',name='Сохранить внутреннюю заметку',exact=True).click()
        page.wait_for_function('window.__noteResponseHeld===true')
        dialog.get_by_label('Закрыть обращение',exact=True).click();expect(dialog).to_have_count(0)
        assert len(pending)==1
        route,response=pending[0];assert response.status_code==200
        route.fulfill(status=response.status_code,body=response.content,content_type='application/json')
        expect(page.locator('.activity-board .ab-controls').get_by_role('button',name='Обновить',exact=True)).to_be_enabled()
        expect(dialog).to_have_count(0)
        browser.close()

def test_payment_connection_checks_new_input_and_persists_result(crm,monkeypatch,tmp_path):
    from playwright.sync_api import sync_playwright,expect
    from app import yookassa,payment_vault
    monkeypatch.setenv('CRM_PAYMENT_SECRETS_PATH',str(tmp_path/'payments.env'))
    async def settings():
        assert os.getenv('YOOKASSA_SHOP_ID')=='1542457'
        assert os.getenv('YOOKASSA_SECRET_KEY')=='test_only_browser_fixture'
        return {'test':True,'payments_enabled':True}
    monkeypatch.setattr(yookassa,'shop_settings',settings)
    from unittest.mock import AsyncMock
    monkeypatch.setattr(yookassa,'payment_acceptance_probe',AsyncMock(return_value=True))
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=os.getenv('PLAYWRIGHT_EXECUTABLE_PATH') or None);page=browser.new_page(viewport={'width':1440,'height':1000});serve_app(page,crm)
        page.goto('https://crm.test/crm/?breakglass=1&project=p#payments')
        page.get_by_label('Shop ID — только цифры',exact=True).fill('1542457');page.get_by_label('Secret key',exact=True).fill('test_only_browser_fixture')
        page.get_by_role('button',name='Проверить подключение',exact=True).click()
        expect(page.get_by_text('Ключ принят. Тестовый магазин; приём разрешён ЮKassa. Платёж не создавался.',exact=True)).to_be_visible()
        expect(page.get_by_text('Успешно',exact=True)).to_be_visible();assert os.getenv('YOOKASSA_ENABLED','0')!='1'
        page.reload();expect(page.get_by_text('Успешно',exact=True)).to_be_visible()
        browser.close()


"""Run the isolated frontend contract in the existing browser CI job."""
import os
from pathlib import Path
import subprocess
import pytest


@pytest.mark.skipif(os.getenv('RUN_BROWSER')!='1',reason='Browser job only')
def test_workspace_browser_contract():
    root=Path(__file__).resolve().parents[1]
    env=os.environ.copy()
    if not env.get('R2_CHROME_PATH'):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:env['R2_CHROME_PATH']=p.chromium.executable_path
    result=subprocess.run(['node','tests/workspace-r2.browser.cjs','--test'],cwd=root/'web',env=env,capture_output=True,text=True,timeout=180)
    assert result.returncode==0,result.stdout[-2000:]+'\n'+result.stderr[-5000:]
