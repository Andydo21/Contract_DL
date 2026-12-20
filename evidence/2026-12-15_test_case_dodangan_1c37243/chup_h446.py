"""Hình 4.46 for the thesis: the Tóm tắt tab of the labour contract HD-2026-090 (member account, short length, glossary
on), after ui_e2e_v4.py summarized it. Shot the way the 14/12 picture was: the summary panel, cut at 750 px."""
import sys
from pathlib import Path
from PIL import Image
from playwright.sync_api import sync_playwright
from tc_common import BASE, USERS
sys.stdout.reconfigure(encoding='utf-8')
OUT = Path(__file__).resolve().parent / 'shots_v4'
with sync_playwright() as p:
    browser = p.chromium.launch(channel='msedge', headless=True)
    page = browser.new_context(viewport={'width': 1440, 'height': 950}, locale='vi-VN', timezone_id='Asia/Ho_Chi_Minh').new_page()
    page.goto(f'{BASE}/login/'); page.evaluate("localStorage.setItem('cg-lang', 'vi')"); page.reload()
    page.fill('#username', 'ui_thanhvien'); page.fill('#password', USERS['ui_thanhvien']); page.click('.btn-submit')
    page.wait_for_url(lambda u: '/login' not in u)
    page.goto(f'{BASE}/'); page.wait_for_selector('.contract-card'); page.wait_for_timeout(1000)
    page.locator('.contract-card', has_text='HD-2026-090').first.click()
    page.wait_for_selector('#detail-summary-panel .sp-body .sp-text', timeout=60000)
    panel = page.locator('#detail-summary-panel')
    sel = panel.locator('.sp-options select')
    assert sel.count() == 1, sel.count()
    with page.expect_response(lambda r: r.url.endswith('/summarize/'), timeout=60000):
        sel.nth(0).select_option('short')
    box = panel.locator('.sp-options .sp-check input')
    if not box.is_checked():
        with page.expect_response(lambda r: r.url.endswith('/summarize/'), timeout=60000):
            box.click()
    page.wait_for_timeout(1500)
    full = OUT / 'h446_tom_tat_lao_dong.png'
    panel.screenshot(path=str(full))
    im = Image.open(full); im.crop((0, 0, im.width, min(im.height, 750))).save(OUT / 'h446.png')
    print('h446', im.size, '| góc nhìn còn trên trang:', 'Góc nhìn' in panel.inner_text())
