import mimetypes,os,re
from pathlib import Path
from urllib.parse import urlparse
import pytest
from test_crm import crm
from test_operational import system
from test_service_catalog import service,publication
pytestmark=pytest.mark.skipif(os.getenv('RUN_BROWSER')!='1',reason='Browser job only')

@pytest.mark.parametrize('width',[1440,390])
def test_owner_catalog_draft_link_and_price_immutability(crm,service,width,tmp_path):
    from playwright.sync_api import sync_playwright,expect
    from app.crm_models import Product
    publication(crm,service);root=Path('web/out').resolve();crm.client.headers.pop('Authorization',None)
    def serve(route):
        req=route.request;path=urlparse(req.url).path
        if path.startswith('/api/'):
            headers={k:v for k,v in req.headers.items() if k.lower() in {'authorization','content-type'}}
            r=crm.client.request(req.method,req.url.split('crm.test',1)[1],headers=headers,content=req.post_data_buffer)
            route.fulfill(status=r.status_code,body=r.content,content_type=r.headers.get('content-type','application/json'))
        else:
            file=root/path.removeprefix('/crm/').lstrip('/')
            if file.is_dir():file=file/'index.html'
            route.fulfill(status=200 if file.is_file() else 404,body=file.read_bytes() if file.is_file() else b'',content_type=mimetypes.guess_type(str(file))[0] or 'application/octet-stream')
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=os.getenv('PLAYWRIGHT_EXECUTABLE_PATH') or None)
        page=browser.new_page(viewport={'width':width,'height':1000});errors=[];page.on('pageerror',lambda e:errors.append(str(e)));page.route('http://crm.test/**',serve)
        page.goto('http://crm.test/crm/?breakglass=1');page.get_by_label('Логин',exact=True).fill('owner');page.get_by_label('Пароль',exact=True).fill('owner-password-123');page.get_by_role('button',name='Аварийный вход',exact=True).click();page.locator('button.project-card').filter(has_text='Соло-PR').click();page.goto('http://crm.test/crm/?breakglass=1#products')
        page.get_by_role('heading',name='Услуги и цены',exact=True,level=2).wait_for()
        page.get_by_role('button',name='Изменить версией',exact=True).click();page.get_by_label('Цена в рублях',exact=True).fill('200');page.get_by_role('button',name='Сохранить черновик',exact=True).click();expect(page.get_by_role('status')).to_contain_text('новая версия r2')
        with crm.db() as db:assert db.get(Product,service['product_id']).price_minor==10001
        page.get_by_label('Опубликованная услуга').select_option(service['id']);page.get_by_role('button',name='Создать ссылку оплаты',exact=True).click();expect(page.get_by_label('Ссылка — доступна только сейчас',exact=True)).to_have_value(re.compile(r'https://solo-pr.ru/pay/[\w-]{40,}'))
        folder=Path(os.getenv('CRM_SCREENSHOT_DIR',str(tmp_path)));folder.mkdir(parents=True,exist_ok=True);page.screenshot(path=str(folder/f'catalog-crm-{width}.png'),full_page=True)
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth'),page.evaluate("Array.from(document.querySelectorAll('main,section,div,table,pre,input')).filter(e=>e.getBoundingClientRect().right>innerWidth+1).slice(0,20).map(e=>({tag:e.tagName,cls:e.className,width:e.getBoundingClientRect().width,right:e.getBoundingClientRect().right}))")
        assert not errors;browser.close()
