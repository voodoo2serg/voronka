"""Owner controls use actual CRM endpoints; only the trusted site's proof is synthetic here."""
import os
import pytest
from test_crm import crm
from test_operational import system
from test_privacy_reconsent import case,seal
from test_inbox_browser import serve_app
from app.crm_models import Profile
from app.db import Outbox
from sqlalchemy import select

@pytest.mark.skipif(os.getenv('RUN_BROWSER')!='1',reason='Browser job only')
@pytest.mark.parametrize('width',[390,1440])
@pytest.mark.parametrize('height',[1000,700,740])
def test_owner_invites_then_reviews_new_consent_without_sending(case,width,height):
    from playwright.sync_api import sync_playwright,expect
    case.monkeypatch.setenv('CRM_RECONSENT_SITE_URL','https://site.example.test/reconsent/')
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=os.getenv('PLAYWRIGHT_EXECUTABLE_PATH') or None)
        page=browser.new_page(viewport={'width':width,'height':height});errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)));serve_app(page,case.crm)
        for label in ('Команда','Резервные копии','Персональные данные'):
            if width==390:page.get_by_role('button',name='Открыть меню',exact=True).click()
            sidebar=page.locator('#crm-navigation')
            target=sidebar.get_by_role('button',name=label,exact=True)
            target.scroll_into_view_if_needed()
            assert target.evaluate('''el=>{
                const sidebar=el.closest('.sidebar'),nav=el.closest('nav');
                const n=nav.getBoundingClientRect(),r=el.getBoundingClientRect();
                const f=sidebar.querySelector('.sidebar-bottom').getBoundingClientRect();
                const c=sidebar.querySelector('.work-today').getBoundingClientRect();
                return n.height>0 && n.top>=c.bottom-1 && n.bottom<=f.top+1
                    && r.top>=n.top-1 && r.bottom<=n.bottom+1
                    && r.top>=0 && r.bottom<=innerHeight
                    && document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)?.closest('button')===el;
            }'''),f'{label} must be inside the scrollable navigation and receive pointer hits at {width}x{height}'
            target.click()
            expect(page.get_by_role('heading',name=label,level=1,exact=True)).to_be_visible()
        expect(page.get_by_role('heading',name='Запросы по персональным данным',level=2)).to_be_visible()
        page.get_by_label('Проект нового обращения',exact=True).select_option('p')
        with page.expect_response(lambda r:'/reconsent-invites' in r.url) as invitation:
            page.get_by_role('button',name='Подготовить приглашение',exact=True).click()
        assert invitation.value.status==200
        invite=invitation.value.json()
        expect(page.get_by_label('Ссылка на подтверждение',exact=True)).to_have_value(invite['invite_url'])
        with case.crm.db() as db:
            assert not db.scalar(select(Outbox.id))
            assert not db.scalar(select(Profile.id).where(Profile.source=='privacy_reconsent'))
        # Site agent independently tests REAL mailbox-link handling with captured transport.
        receipt=case.receipt(invite)
        staged=case.crm.client.post('/api/crm/integrations/privacy-reconsent/receipts',json=seal(receipt))
        assert staged.status_code==200,staged.text
        page.get_by_role('button',name='Обновить запросы',exact=True).click()
        expect(page.get_by_text('Адрес и новое согласие подтверждены',exact=True)).to_be_visible()
        approve=page.get_by_role('button',name='Разрешить новое обращение',exact=True)
        expect(approve).to_be_disabled()
        page.get_by_text('Новое согласие',exact=True).click()
        expect(page.get_by_text(receipt['consent_text'],exact=True)).to_be_visible()
        page.get_by_label('Проверил новое согласие и проект',exact=True).check()
        approve.click()
        expect(page.get_by_text('Новое обращение создано',exact=True)).to_be_visible()
        expect(page.get_by_role('link',name='Открыть нового клиента',exact=True)).to_be_visible()
        with case.crm.db() as db:
            assert db.get(Profile,case.old['profile_id']).stopped
            assert not db.scalar(select(Outbox.id))
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        assert not errors
        folder=os.getenv('CRM_SCREENSHOT_DIR')
        if folder:page.screenshot(path=folder+f'/privacy-inbox-{width}x{height}.png',full_page=True)
        browser.close()
