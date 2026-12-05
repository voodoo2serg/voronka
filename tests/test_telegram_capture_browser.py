import os,re
from pathlib import Path
import pytest
from test_crm import crm
from test_operational import system
from test_telegram_capture import capture,deliver,get_item
from test_inbox_browser import serve_app
from app.telegram_capture.worker import tick

pytestmark=pytest.mark.skipif(os.getenv('RUN_BROWSER')!='1',reason='Browser job only')


@pytest.mark.parametrize('width',[1440,390])
def test_staff_settings_multi_project_and_hidden_sender_assignment(capture,width,tmp_path):
    from playwright.sync_api import sync_playwright,expect
    deliver(capture,10,'Прошу прислать материалы курса',{'type':'hidden_user','sender_user_name':'Участник'});tick(capture.db)
    row=get_item(capture)
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=os.getenv('PLAYWRIGHT_EXECUTABLE_PATH') or None)
        page=browser.new_page(viewport={'width':width,'height':1000});errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
        serve_app(page,capture)
        page.goto('https://crm.test/crm/?breakglass=1#connections')
        panel=page.locator('.tg-capture');expect(panel.get_by_role('heading',name='Приём пересылок из Telegram')).to_be_visible()
        panel.get_by_label('Telegram-бот',exact=True).select_option('tg')
        panel.get_by_label('Секрет',exact=True).check()
        panel.get_by_role('button',name='Сохранить проекты бота',exact=True).click()
        expect(panel.get_by_role('status')).to_have_text('Связи проектов с ботом сохранены')
        panel.get_by_role('button',name='Подключить мой Telegram',exact=True).click()
        expect(panel.get_by_role('link',name='Открыть бота и подтвердить связь ↗')).to_have_attribute('href',re.compile(r'https://t.me/real_bot\?start=scap_.+'))
        page.goto('https://crm.test/crm/?breakglass=1#activity?capture='+row.id)
        dialog=page.get_by_role('dialog',name='Разбор пересылки');expect(dialog).to_be_visible()
        expect(dialog.get_by_text('Прошу прислать материалы курса',exact=True)).to_be_visible()
        dialog.get_by_label('Новый контакт',exact=True).check();dialog.get_by_label('Имя нового контакта',exact=True).fill('Анна Участница')
        dialog.get_by_role('button',name='Сохранить в историю',exact=True).click()
        expect(dialog.get_by_role('heading',name='В истории',exact=True)).to_be_visible()
        dialog.get_by_label('Закрыть пересылку',exact=True).click()
        page.get_by_label('Состояние пересылок',exact=True).select_option('saved')
        expect(page.locator('.tg-item')).to_contain_text('Анна Участница')
        expect(page.locator('[data-metric="clients"]')).to_have_text('1',timeout=15000)
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        folder=Path(os.getenv('CRM_SCREENSHOT_DIR',str(tmp_path)));folder.mkdir(parents=True,exist_ok=True)
        page.evaluate('window.scrollTo(0,0)');page.screenshot(path=str(folder/f'telegram-capture-{width}.png'),full_page=True)
        assert not errors;browser.close()
