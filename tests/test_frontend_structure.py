from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]


def test_frontend_is_split_into_connected_html_css_and_javascript_assets():
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    css = ROOT / "static/css/mintora.css"
    js = ROOT / "static/js/mintora.js"
    assert css.is_file()
    assert js.is_file()
    assert '/static/css/mintora.css' in html
    assert '/static/js/mintora.js' in html
    assert not re.search(r"<style\b", html, flags=re.IGNORECASE)
    assert not re.search(r"<script\b(?![^>]*\bsrc=)", html, flags=re.IGNORECASE)
    assert not re.search(r"\sstyle\s*=", html, flags=re.IGNORECASE)
    js_text = js.read_text(encoding="utf-8")
    assert not re.search(r"\sstyle\s*=", js_text, flags=re.IGNORECASE)
    assert css.read_text(encoding="utf-8").strip()
    assert js.read_text(encoding="utf-8").strip()


def test_wallet_management_office_is_embedded_and_not_a_general_office():
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    wallet_page = html.split('<section id="wallet"', 1)[1].split('<section id="platform-usage"', 1)[0]
    nav = html.split('<nav class="nav">', 1)[1].split('</nav>', 1)[0]
    assert 'id="walletOffice"' in wallet_page
    assert "مكتب إدارة ومراجعة المحفظة" in wallet_page
    assert "ليست مكتباً تشغيلياً ضمن المكاتب الـ18" in wallet_page
    assert 'data-page="walletOffice"' not in nav
    assert "الشحن والتحويلات المالية غير مفعّلة" not in wallet_page
    js = (ROOT / "static/js/mintora.js").read_text(encoding="utf-8")
    assert "walletOfficeOverview" in js
    assert "providerModelCount" in js


def test_wallet_office_uses_platform_wide_pending_counts_for_superadmin():
    js = (ROOT / "static/js/mintora.js").read_text(encoding="utf-8")
    assert "isPlatformAdmin()" in js
    assert "? walletAdminTopups.length" in js
    assert "? walletAdminReservations.length" in js


def test_wallet_office_frontend_uses_server_review_and_stays_inside_wallet_page():
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    wallet_page = html.split('<section id="wallet"', 1)[1].split('<section id="platform-usage"', 1)[0]
    nav = html.split('<nav class="nav">', 1)[1].split('</nav>', 1)[0]
    js = (ROOT / "static/js/mintora.js").read_text(encoding="utf-8")
    assert 'id="walletOffice"' in wallet_page
    assert 'data-page="walletOffice"' not in nav
    assert "walletSummaryData?.wallet_office_review" in js
    assert "officeReview.metrics?.provider_tokens" in js
    assert "officeReview.ledger_review?.provider_reported_debits_units" in js
    assert "officeReview.ledger_review?.available_units" in js
    assert "automatic_model_switch" not in js



def test_platform_directory_exposes_reversible_office_subscription_controls():
    js = (ROOT / "static/js/mintora.js").read_text(encoding="utf-8")
    assert "data-platform-office-subscription" in js
    assert "إلغاء الاشتراك" in js
    assert "إعادة التفعيل" in js
    assert "/subscription" in js
    assert "الخط ثابت عند الصفر" in js
    assert "Math.max(1,...values)" in js



def test_office_cards_never_render_internal_tool_names_or_install_commands():
    js = (ROOT / "static/js/mintora.js").read_text(encoding="utf-8")
    office_renderer = js.split("function renderOffices(){", 1)[1].split(
        "function renderTasks(){", 1
    )[0]
    assert "toolInfo.available_count" in office_renderer
    assert "toolInfo.count" in office_renderer
    assert "x.title" not in office_renderer
    assert "x.desc" not in office_renderer
    assert "x.install" not in office_renderer
