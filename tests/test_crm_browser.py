"""Production Next.js export exercised against the real FastAPI CRM via TestClient."""
import mimetypes
import os
from pathlib import Path
from urllib.parse import urlparse
import pytest
from test_crm import crm
from test_operational import system
from test_inbox_board import enabled
# Existing CI selects this module explicitly; keep the new board scenarios in that job.
from test_inbox_browser import (
    test_activity_filters_clients_thread_and_settings,
    test_payment_connection_checks_new_input_and_persists_result,
)

pytestmark = pytest.mark.skipif(os.getenv('RUN_BROWSER') != '1', reason='Browser job only')


@pytest.mark.parametrize('width', [1440, 390])
def test_yookassa_settings_save_and_real_check_ui(crm, monkeypatch, tmp_path, width):
    from playwright.sync_api import sync_playwright, expect
    from app import payment_vault
    from app import secret_box
    monkeypatch.setenv('CRM_PAYMENT_SECRETS_PATH', str(tmp_path / 'payments.env'))
    monkeypatch.setenv('CRM_SECRETS_FERNET_KEY', secret_box.derive_dev_key_from_seed('yookassa-browser-test-only'))
    secret_box.reset_fernet_cache()
    for name in payment_vault.ALLOWED_KEYS:
        monkeypatch.delenv(name, raising=False)
    checks = []
    async def settings():
        assert os.getenv('YOOKASSA_SHOP_ID') == '12345'
        assert os.getenv('YOOKASSA_SECRET_KEY') == 'browser-test-key'
        checks.append(True)
        return {'test': True, 'payments_enabled': True}
    monkeypatch.setattr('app.yookassa.shop_settings', settings)
    from unittest.mock import AsyncMock
    monkeypatch.setattr('app.yookassa.payment_acceptance_probe',AsyncMock(return_value=True))
    root = Path('web/out').resolve()
    crm.client.headers.pop('Authorization', None)
    def serve(route):
        req = route.request
        path = urlparse(req.url).path
        if path.startswith('/api/'):
            headers = {k:v for k,v in req.headers.items() if k.lower() in {'authorization','content-type'}}
            response = crm.client.request(req.method, req.url.split('crm.test',1)[1], headers=headers, content=req.post_data_buffer)
            route.fulfill(status=response.status_code, body=response.content, content_type='application/json')
        else:
            file = root / path.removeprefix('/crm/').lstrip('/')
            if file.is_dir():
                file = file / 'index.html'
            route.fulfill(status=200 if file.is_file() else 404, body=file.read_bytes() if file.is_file() else b'',
                          content_type=mimetypes.guess_type(str(file))[0] or 'application/octet-stream')
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.getenv('PLAYWRIGHT_EXECUTABLE_PATH') or None)
        page = browser.new_page(viewport={'width':width, 'height':1000})
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.route('http://crm.test/**', serve)
        page.goto('http://crm.test/crm/?breakglass=1')
        page.get_by_label('Логин', exact=True).fill('owner')
        page.get_by_label('Пароль', exact=True).fill('owner-password-123')
        page.get_by_role('button', name='Аварийный вход', exact=True).click()
        page.locator('button.project-card').filter(has_text='Соло-PR').click()
        page.goto('http://crm.test/crm/?breakglass=1#payments')
        panel = page.locator('section.panel').filter(has=page.get_by_role('heading', name='ЮKassa', exact=True))
        panel.get_by_label('Shop ID — только цифры', exact=True).fill('12345')
        panel.get_by_label('Secret key', exact=True).fill('browser-test-key')
        panel.get_by_label('Формирование чеков', exact=True).select_option('provider')
        panel.get_by_label('Ставка НДС', exact=True).select_option('1')
        panel.get_by_role('button', name='Сохранить ЮKassa', exact=True).click()
        expect(panel.get_by_label('Secret key', exact=True)).to_have_value('')
        assert os.getenv('YOOKASSA_SECRET_KEY') == 'browser-test-key'
        panel.get_by_role('button', name='Проверить подключение', exact=True).click()
        expect(panel.get_by_role('status')).to_contain_text('Ключ принят. Тестовый магазин')
        assert checks and not errors
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.screenshot(path=str(Path(os.getenv('CRM_SCREENSHOT_DIR','/tmp')) / f'yookassa-{width}.png'), full_page=True)
        browser.close()


@pytest.mark.parametrize('width',[1440,390])
def test_browser_login_create_contact_deal_and_import(crm,width):
    from playwright.sync_api import sync_playwright, expect
    root=Path('web/out').resolve()
    if not root.is_dir(): pytest.fail('Run npm ci && npm run build in web first')
    errors=[]
    crm.client.headers.pop('Authorization',None)
    def serve(route):
        req=route.request
        path=urlparse(req.url).path
        if path.startswith('/api/'):
            headers={k:v for k,v in req.headers.items() if k.lower() in {'authorization','content-type'}}
            response=crm.client.request(req.method,req.url.split('crm.test',1)[1],headers=headers,content=req.post_data_buffer)
            route.fulfill(status=response.status_code,body=response.content,headers={'Content-Type':response.headers.get('content-type','application/json')})
            return
        relative=path.removeprefix('/crm/').lstrip('/')
        file=root/relative
        if file.is_dir(): file=file/'index.html'
        if not file.is_file(): route.fulfill(status=404,body='Not found');return
        route.fulfill(body=file.read_bytes(),content_type=mimetypes.guess_type(str(file))[0] or 'application/octet-stream')
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=os.getenv('PLAYWRIGHT_EXECUTABLE_PATH') or None,args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--no-zygote'])
        page=browser.new_page(viewport={'width':width,'height':1000})
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.route('http://crm.test/**',serve)
        # CRM-R1: default /crm/ → Keycloak; local form only with ?breakglass=1.
        page.goto('http://crm.test/crm/?breakglass=1')
        page.get_by_label('Логин',exact=True).fill('owner')
        page.get_by_label('Пароль',exact=True).fill('owner-password-123')
        # Break-glass submit label is «Аварийный вход» (OIDC CTA is a link «Войти через Keycloak»).
        page.get_by_role('button',name='Аварийный вход',exact=True).click()
        # CRM redesign: default section is home «Проекты»; open a project → Обзор.
        # Page heading is h1; board also has h2 «Проекты» — scope level=1 for strict mode.
        # Sidebar «Проект» <select> is display:none under 650px — use the board card instead.
        expect(page.get_by_role('heading',name='Проекты',exact=True,level=1)).to_be_visible()
        page.locator('button.project-card').filter(has_text='Соло-PR').click()
        expect(page.get_by_role('heading',name='Обзор',exact=True,level=1)).to_be_visible()
        # Mobile navigation is an explicit disclosure; exercise the visible menu.
        if width==390:page.get_by_role('button',name='Открыть меню',exact=True).click()
        page.locator('#crm-navigation').get_by_role('button',name='Клиенты',exact=False).first.click()
        page.get_by_role('button',name='+ Новый клиент',exact=True).click()
        dialog=page.get_by_role('dialog')
        dialog.get_by_label('Имя',exact=True).fill('Анна Тестовая')
        dialog.get_by_label('Email',exact=True).fill('anna@example.ru')
        dialog.get_by_label('Компания',exact=True).fill('Медиа-команда')
        dialog.get_by_role('button',name='Сохранить',exact=True).click()
        expect(page.get_by_role('heading',name='Анна Тестовая',exact=True)).to_be_visible()
        page.get_by_role('button',name='+ Сделка',exact=True).click()
        dialog=page.get_by_role('dialog')
        dialog.get_by_label('Задача клиента',exact=True).fill('Коммуникационный аудит')
        dialog.get_by_label('Следующее действие',exact=True).fill('Согласовать бриф')
        dialog.get_by_role('button',name='Сохранить',exact=True).click()
        expect(page.get_by_text('Согласовать бриф',exact=True)).to_be_visible()
        page.get_by_role('button',name='Закрыть карточку',exact=True).click()
        if width==390:page.get_by_role('button',name='Открыть меню',exact=True).click()
        page.locator('#crm-navigation').get_by_role('button',name='Импорт данных',exact=False).first.click()
        page.get_by_label('Или вставьте таблицу с заголовками',exact=True).fill('Имя;Email\nПётр Импорт;petya@example.ru')
        page.get_by_role('button',name='Проверить и сопоставить',exact=True).click()
        expect(page.get_by_role('heading',name='2. Проверьте соответствия')).to_be_visible()
        page.get_by_role('button',name='3. Импортировать в базу',exact=True).click()
        expect(page.get_by_role('status')).to_contain_text('Создано: 1')
        if width==390:page.get_by_role('button',name='Открыть меню',exact=True).click()
        page.locator('#crm-navigation').get_by_role('button',name='Клиенты',exact=False).first.click()
        expect(page.get_by_role('button',name='Пётр Импорт',exact=False)).to_be_visible()
        page.screenshot(path=str(Path(os.getenv('CRM_SCREENSHOT_DIR','/tmp'))/f'crm-{width}.png'),full_page=True)
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'Page overflows horizontally'
        assert not errors,errors
        browser.close()


from test_yookassa_connections import configured

@pytest.mark.parametrize('width',[1440,390])
def test_payment_directory_preserves_current_shop(configured,monkeypatch,width):
    from playwright.sync_api import sync_playwright,expect
    from unittest.mock import AsyncMock
    from test_inbox_browser import serve_app
    from app import yookassa_connections as service
    monkeypatch.setattr(service,'probe',AsyncMock(return_value={'state':'ready','test':True,'payments_enabled':True,'note':'Приём подтверждён'}))
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=os.getenv('PLAYWRIGHT_EXECUTABLE_PATH') or None)
        page=browser.new_page(viewport={'width':width,'height':1000});serve_app(page,configured)
        page.goto('https://crm.test/crm/?breakglass=1&project=p#payments')
        directory=page.get_by_role('region',name='Текущие подключения ЮKassa',exact=True)
        expect(directory.get_by_text('Приём платежей · Shop ID: 1542457',exact=True)).to_be_visible()
        directory.get_by_role('button',name='Добавить подключение ЮKassa',exact=True).click()
        directory.get_by_label('Название подключения',exact=True).fill('Второй магазин')
        directory.get_by_label('Shop ID или AgentID',exact=True).fill('1234567')
        directory.get_by_label('API-ключ нового подключения',exact=True).fill('test_other_fixture_key')
        directory.get_by_role('button',name='Сохранить отдельное подключение',exact=True).click()
        expect(directory.get_by_role('heading',name='Второй магазин',exact=True)).to_be_visible()
        assert os.getenv('YOOKASSA_SHOP_ID')=='1542457' and os.getenv('YOOKASSA_ENABLED')=='1'
        directory.get_by_role('button',name='Проверить подключение 1234567',exact=True).click()
        expect(directory.get_by_text('Приём подтверждён · Тестовый',exact=True)).to_be_visible()
        expect(directory.locator('.yk-card')).to_have_count(2)
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        browser.close()

@pytest.mark.parametrize('width',[1440,390])
def test_course_help_hydrates_and_prints(crm,width):
    from playwright.sync_api import sync_playwright,expect
    from test_inbox_browser import serve_app
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=os.getenv('PLAYWRIGHT_EXECUTABLE_PATH') or None)
        page=browser.new_page(viewport={'width':width,'height':1000})
        errors=[]
        page.on('pageerror',lambda error:errors.append(str(error)))
        serve_app(page,crm)
        page.goto('https://crm.test/crm/help/course-launch/')
        expect(page.get_by_role('heading',name='От приглашения на курс до оплаты и сертификата',exact=True)).to_be_visible()
        page.evaluate("window.print=()=>{document.body.dataset.printRequested='1'}")
        page.get_by_role('button',name='Распечатать / сохранить в PDF',exact=True).click()
        page.wait_for_function("document.body.dataset.printRequested==='1'")
        expect(page.locator('main section')).to_have_count(12)
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        assert not errors,errors
        browser.close()
