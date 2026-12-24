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
