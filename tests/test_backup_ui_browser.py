"""Actual exported UI; only backup transport is stubbed, no external requests."""
import copy,json,os
from pathlib import Path
import pytest
from test_crm import crm
from test_operational import system
from test_inbox_browser import serve_app
from test_inbox_board import enabled,conversation
from app.backup_service import DEFAULTS

@pytest.mark.skipif(os.getenv('RUN_BROWSER')!='1',reason='Browser job only')
@pytest.mark.parametrize('width',[390,1440])
def test_backup_journal_multiline_key_and_no_false_ready(crm,width,tmp_path):
    from playwright.sync_api import sync_playwright,expect
    settings={**copy.deepcopy(DEFAULTS),'revision':1,'has_credentials':{},'oauth_configured':False,
              'worker':{'state':'not_running'},'external_verified':True}
    settings['destination']={'kind':'sftp','folder':'Solo-PR/backups','host':'backup.example.test',
        'port':22,'user':'backups','host_key':'SHA256:'+'a'*43}
    saved=[]
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=os.getenv('PLAYWRIGHT_EXECUTABLE_PATH') or None)
        page=browser.new_page(viewport={'width':width,'height':1000});errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)));serve_app(page,crm)
        def backup(route):
            path=route.request.url.split('/backup/')[1]
            if path=='settings':
                if route.request.method=='PUT':saved.append(route.request.post_data_json)
                result=settings
            else:result={'items':[{'id':'verified-run','kind':'restore_test','state':'succeeded',
                'summary':{'bytes':1048576,'duration_seconds':12,'restore_verified':True}}]}
            route.fulfill(json=result)
        page.route('https://crm.test/api/crm/backup/**',backup)
        page.goto('https://crm.test/crm/?breakglass=1#backups')
        expect(page.get_by_role('heading',name='Резервные копии',level=2,exact=True)).to_be_visible()
        expect(page.get_by_text('Объём: 1 МБ · Время: 12 с · Восстановление проверено',exact=True)).to_be_visible()
        expect(page.get_by_text('Подтверждённой внешней копии пока нет.',exact=False)).to_be_visible()
        expect(page.get_by_text('Сохраните пароль копий отдельно от сервера: без него восстановление невозможно',exact=False)).to_be_visible()
        if width==390:
            page.get_by_role('button',name='Открыть меню',exact=True).click()
            expect(page.locator('#crm-navigation')).to_be_visible()
            page.get_by_role('button',name='Закрыть меню',exact=True).click()
        page.locator('summary').filter(has_text='Подключение и пароли').click()
        key='-----BEGIN OPENSSH PRIVATE KEY-----\nmultiline-fixture-only\n-----END OPENSSH PRIVATE KEY-----\n'
        page.get_by_label('Закрытый ключ сервера',exact=False).set_input_files({'name':'backup.pem','mimeType':'application/octet-stream','buffer':key.encode()})
        expect(page.get_by_text('Ключ выбран. Сохраните настройки.',exact=True)).to_be_visible()
        page.get_by_label('Хранить дней',exact=False).fill('3')
        page.get_by_role('button',name='Сохранить настройки',exact=True).click();assert not saved
        page.get_by_label('Хранить дней',exact=False).fill('0')
        page.get_by_role('button',name='Сохранить настройки',exact=True).click()
        expect(page.get_by_text('Настройки сохранены',exact=True)).to_be_visible()
        assert saved[-1]['credentials']=={'ssh_private_key':key}
        assert 'multiline-fixture-only' not in page.locator('body').inner_text()
        page.get_by_role('button',name='Сохранить настройки',exact=True).click()
        expect(page.get_by_text('Настройки сохранены',exact=True)).to_be_visible()
        assert saved[-1]['credentials']=={}
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        assert not errors
        folder=Path(os.getenv('CRM_SCREENSHOT_DIR',str(tmp_path)));folder.mkdir(parents=True,exist_ok=True)
        page.screenshot(path=str(folder/f'backup-settings-{width}.png'),full_page=True)
        browser.close()

def test_backup_router_and_non_owner_denial(crm):
    assert crm.client.get('/api/crm/backup/settings').status_code==200
    assert crm.client.get('/api/crm/backup/runs').status_code==200
    a=crm.client.post('/api/crm/staff',json={'login':'backup-manager','password':'manager-password-fixture','project_ids':['p']})
    assert a.status_code==200
    token=crm.client.post('/api/crm/login',json={'login':'backup-manager','password':'manager-password-fixture'}).json()['token']
    crm.client.headers['Authorization']='Bearer '+token
    for path in ('settings','runs'):
        assert crm.client.get('/api/crm/backup/'+path).status_code==403
    assert crm.client.put('/api/crm/backup/settings',json={}).status_code==403
    assert crm.client.post('/api/crm/backup/actions',json={}).status_code==403
    assert crm.client.post('/api/crm/backup/yandex/authorize').status_code==403


@pytest.mark.skipif(os.getenv('RUN_BROWSER')!='1',reason='Browser job only')
@pytest.mark.parametrize('width',[390,1440])
def test_operator_claim_uses_me_id_and_mobile_filters_fit(enabled,width):
    from playwright.sync_api import sync_playwright,expect
    conversation(enabled,count=2)
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=os.getenv('PLAYWRIGHT_EXECUTABLE_PATH') or None)
        page=browser.new_page(viewport={'width':width,'height':1000});serve_app(page,enabled)
        page.goto('https://crm.test/crm/?breakglass=1#activity')
        expect(page.locator('[data-metric="tickets"]')).to_have_text('1')
        project=page.get_by_label('Проект доски',exact=True);project.select_option('p')
        if width==390:assert project.bounding_box()['width']>250
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        page.locator('.ab-ticket').click()
        with page.expect_response(lambda r:'/inbox-board/tickets/' in r.url and r.request.method=='PATCH') as response:
            page.get_by_role('button',name='Взять себе',exact=True).click()
        assert response.value.status==200
        assert response.value.request.post_data_json['owner_id']==123
        browser.close()
