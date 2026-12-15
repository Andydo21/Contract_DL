"""Browser check: the Tóm tắt tab notes a saved value/date that differs from the document (15/12/2026)."""
import json, sys
from pathlib import Path
from playwright.sync_api import sync_playwright
sys.stdout.reconfigure(encoding='utf-8')
HERE = Path(__file__).resolve().parent
OUT = HERE / 'form_xac_nhan'
PW = json.loads((HERE / 'seed.json').read_text(encoding='utf-8'))['users']['quanli_a_cu']
B = 'http://127.0.0.1:8000'
ok = []
def check(name, cond, got=''):
    ok.append(cond); print(('✓' if cond else '✗'), name, '' if cond else f'— nhận: {got!r}', flush=True)
with sync_playwright() as p:
    page = p.chromium.launch(channel='msedge', headless=True).new_page(viewport={'width': 1440, 'height': 1000})
    errors = []; page.on('pageerror', lambda e: errors.append(str(e)))
    page.goto(B + '/login/'); page.evaluate("localStorage.setItem('cg-lang','vi')"); page.reload()
    page.fill('#username', 'quanli_a_cu'); page.fill('#password', PW); page.click('.btn-submit')
    page.wait_for_url(lambda u: '/login' not in u)
    def open099():
        page.goto(B + '/'); page.wait_for_selector('.contract-card')
        page.locator('.contract-card', has_text='HD-2026-099').filter(has_text='cung cấp dịch vụ').first.click()
        page.wait_for_url(lambda u: '/contracts/' in u); page.wait_for_selector('#detail-summary-panel .sp-text'); page.wait_for_timeout(1500)
    def edit(value, end):
        page.click('#btn-edit-contract'); page.wait_for_selector('#ca-contract_value')
        page.fill('#ca-contract_value', value); page.fill('#ca-end_date', end)
        page.locator('.ca-foot .ca-btn.primary').click(); page.wait_for_selector('#ca-contract_value', state='detached'); page.wait_for_timeout(1500)
    open099()
    check('giá trị khớp văn bản: không có dòng nhắc', page.locator('.sp-mismatch').count() == 0)
    edit('150000000', '2026-12-31'); open099()
    note = page.locator('.sp-mismatch').inner_text() if page.locator('.sp-mismatch').count() else ''
    check('lệch: hiện dòng nhắc giá trị', 'Giá trị (đ): đang lưu 150.000.000, văn bản ghi 180.000.000' in note, note)
    check('lệch: hiện dòng nhắc ngày kết thúc', 'Ngày kết thúc: đang lưu 31/12/2026, văn bản ghi 30/06/2027' in note, note)
    page.locator('#detail-summary-panel').screenshot(path=str(OUT / '4_dong_nhac_lech.png'))
    page.evaluate("localStorage.setItem('cg-lang','en')"); open099()
    note_en = page.locator('.sp-mismatch').inner_text()
    check('tiếng Anh', 'Value (VND): saved 150.000.000, the document states 180.000.000' in note_en, note_en)
    page.evaluate("localStorage.setItem('cg-lang','vi')")
    edit('180000000', '2027-06-30'); open099()
    check('sửa lại cho khớp: dòng nhắc biến mất', page.locator('.sp-mismatch').count() == 0)
    check('không có lỗi JavaScript', not errors, errors)
    print(f'{sum(ok)}/{len(ok)} kiểm tra đạt')
