"""VR-256 / VR-273 / AUTH-M2: cutover paint + CRM guest declutter (login/register/forgot)."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_no_peer_emergency_button_label_in_jsx():
    crm = (ROOT / "web" / "app" / "crm" / "components" / "LoginScreen.tsx").read_text(encoding="utf-8")
    ops = (ROOT / "web" / "app" / "ops" / "components" / "LoginScreen.tsx").read_text(encoding="utf-8")
    for src in (crm, ops):
        # Visible peer CTA removed; form submit label may still say аварийный in JS strings.
        assert "Аварийный вход\n" not in src
        assert ">Аварийный вход<" not in src
        assert "onClick={() => setShowLocal(true)}" not in src or "BREAK_GLASS" in src
    # Ops keeps hidden brandmark gesture; CRM-R1 is query-flag only.
    assert "BREAK_GLASS_CLICKS" in ops
    assert "BREAK_GLASS_CLICKS" not in crm
    assert "breakglass" in crm


def test_auth_m2_guest_card_only_login_register_forgot():
    """Ops keeps AUTH-M2 guest card; CRM-R1 kills the island (Keycloak redirect)."""
    ops = (ROOT / "web" / "app" / "ops" / "components" / "LoginScreen.tsx").read_text(encoding="utf-8")
    assert "Войти" in ops
    assert "Регистрация" in ops
    assert "Забыли пароль?" in ops
    assert "register=1" in ops or "registerPath" in ops
    assert "Клиенты, сделки и платежи" not in ops
    assert 'className="access-request' not in ops


def test_crm_r1_keycloak_immediate_redirect_no_auth_island():
    """CRM-R1: guest → Keycloak immediately; no «Переход…» / local island; break-glass = ?breakglass=1."""
    login = (ROOT / "web" / "app" / "crm" / "components" / "LoginScreen.tsx").read_text(encoding="utf-8")
    assert "location.replace" in login
    assert "/api/crm/oidc/login" in login
    assert "Переход к единому входу" not in login
    assert "единому входу" not in login
    assert 'className="auth-ctas"' not in login
    assert "Регистрация" not in login
    assert "BREAK_GLASS_CLICKS" not in login
    assert "onBrandmarkGesture" not in login
    assert "params.get('breakglass') === '1'" in login
    assert "params.get('local')" not in login
    assert 'className="loading"' in login


def test_fe_u3_ops_guest_cta_hierarchy():
    """FE-U3 on ops guest: Войти primary before Регистрация secondary."""
    login = (ROOT / "web" / "app" / "ops" / "components" / "LoginScreen.tsx").read_text(encoding="utf-8")
    css = (ROOT / "web" / "app" / "globals.css").read_text(encoding="utf-8")
    auth = login.split('className="auth-ctas"', 1)[1].split("</div>", 1)[0]
    voiti = auth.find("Войти")
    reg = auth.find("Регистрация")
    assert 0 <= voiti < reg, "Войти must appear before Регистрация in auth-ctas"
    assert 'className="primary full"' in auth
    assert auth.index('className="primary full"') < auth.index("auth-secondary")
    assert "a.primary" in css
    assert "a.auth-secondary" in css
    assert "button.primary" in css


def test_crm_login_has_access_request_not_dead_owner_text():
    login = (ROOT / "web" / "app" / "crm" / "components" / "LoginScreen.tsx").read_text(encoding="utf-8")
    portals = (ROOT / "web" / "app" / "crm" / "portals.ts").read_text(encoding="utf-8")
    assert "Обратитесь к владельцу проекта" not in login
    assert "спросите владельца" not in login.lower()
    assert "ACCESS_REQUEST" in login
    assert "crm_access" in login
    assert "Нет доступа" in login
    assert "access-denied-card" in login
    assert "Запросить доступ" in portals
    assert "cmsStaff" in portals and "PORTAL_URLS.cms" in portals
    assert "view=access" in portals


def test_ops_login_auth_l2_empty_state():
    login = (ROOT / "web" / "app" / "ops" / "components" / "LoginScreen.tsx").read_text(encoding="utf-8")
    portals = (ROOT / "web" / "app" / "ops" / "portals.ts").read_text(encoding="utf-8")
    assert "Обратитесь к владельцу" not in login
    assert "Нет доступа" in login
    assert "access-denied-card" in login
    assert "crm_access" in login
    assert "ACCESS_REQUEST" in login
    assert "Запросить доступ" in portals
    assert "view=access" in portals


def test_crm_empty_state_not_project_wall():
    src = (ROOT / "web" / "app" / "crm" / "Workspace.tsx").read_text(encoding="utf-8")
    board = (ROOT / "web" / "app" / "crm" / "sections" / "ProjectsBoardSection.tsx").read_text(encoding="utf-8")
    assert "Начните с проекта" not in src
    # CRM-R6: home = projects board only; no lead-wall / «project optional» face on home.
    assert "data-crm-home=\"projects-board\"" in board or "data-crm-home='projects-board'" in board
    assert "Ближайшие задачи" in board
    assert "project-pick" in src
    assert "workspaceGroups" in src
    assert "WorkspaceSummary" in src
    assert "writeHash('#home')" in src
    assert "Запустить цепочку" in src
    assert "goToday" in src
    assert "WorkTodayPanel" in src
    assert "work-today" in src or "/work-today" in src
    assert "SignalPersonActions" in src
    assert "Запросить доступ" in src or "ACCESS_REQUEST" in src
    assert "SalesRunbookPanel" in src
    assert "sales-runbook" in src or "/sales-runbook" in src
    assert "HistoryTimeline" in src
    # Must not gate the whole main area on create-project only.
    assert "{!pid ? (" not in src
    assert "ПРОЕКТ" in src
    assert "ProjectsBoardSection" in src
    assert "ActionConstructorSection" in src
    assert "['outreach', 'Прогрев']" not in src
    assert "Прогрев (dry_run)" not in src
    assert "outreachForm" not in src
    assert "outreach-batches" not in src
    assert "SIGNAL_MEDIA_LIBRARY_URL" in (ROOT / "web" / "app" / "crm" / "portals.ts").read_text(encoding="utf-8")
    assert "view=media" in (ROOT / "web" / "app" / "crm" / "portals.ts").read_text(encoding="utf-8")
    # Home face must not be WorkToday / infinite contacts list.
    home_block = src.split("section === 'home'")[1].split("section === 'overview'")[0]
    assert "ProjectsBoardSection" in home_block
    assert "WorkTodayPanel" not in home_block
    assert "contacts.map" not in home_block



def test_ops_has_work_today_cta():
    src = (ROOT / "web" / "app" / "ops" / "Workspace.tsx").read_text(encoding="utf-8")
    assert "Запустить цепочку" in src
    assert "crmTodayHref" in src
    assert "SalesRunbookPanel" in src


def test_sales_runbook_panel_is_honest_no_live_flip():
    panel = (ROOT / "web" / "app" / "crm" / "sections" / "SalesRunbookPanel.tsx").read_text(encoding="utf-8")
    portals = (ROOT / "app" / "portals.py").read_text(encoding="utf-8")
    assert "mail live" in panel.lower() or "Q11" in panel or "production_mail" in panel
    assert "can_enable_live_from_ui" in portals or "can_enable_live_from_ui" in panel or "не включаются" in panel
    assert "Платежи и письма" in panel
    assert "SIGNAL" in panel or "signal" in panel
    assert "Обучение" in panel
    # No UI control that flips live money.
    assert "setLiveReady" not in panel
    assert "ROBOKASSA_LIVE_READY=1" not in panel or "не выставляет" in panel
    assert "def sales_runbook" in portals
    assert 'can_enable_live_from_ui": False' in portals or "can_enable_live_from_ui\": False" in portals
    assert "production_mail" in portals
    assert "Q11" in portals


def test_history_timeline_paints_pay_and_mail_stages():
    hist = (ROOT / "web" / "app" / "crm" / "components" / "HistoryTimeline.tsx").read_text(encoding="utf-8")
    assert "Оплата" in hist
    assert "Письмо" in hist
    assert "sandbox" in hist.lower()
    assert "deal.paid" in hist
    assert "stage-${item.stage}" in hist
    assert "'pay'" in hist and "'mail'" in hist
    assert "history-stage" in hist
    # VR-452 filters
    assert "Переписка" in hist and "Техника" in hist
    assert "history-filters" in hist
    assert "correspondence" in hist and "technical" in hist
