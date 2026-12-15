"""Browser check: the Summary tab no longer offers a perspective; length and glossary still work (15/12/2026)."""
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
    page = p.chromium.launch(channel='msedge', headless=True).new_page(viewport={'width': 1440, 'height': 1100})
    errors = []; page.on('pageerror', lambda e: errors.append(str(e)))
    page.goto(B + '/login/'); page.evaluate("localStorage.setItem('cg-lang','vi')"); page.reload()
    page.fill('#username', 'quanli_a_cu'); page.fill('#password', PW); page.click('.btn-submit')
    page.wait_for_url(lambda u: '/login' not in u)
    page.goto(B + '/contracts/147/?version_id=136'); page.wait_for_selector('#detail-summary-panel .sp-options', timeout=30000)
    page.wait_for_timeout(1500)
    panel = page.locator('#detail-summary-panel')
    selects = panel.locator('.sp-options select')
    labels = [selects.nth(i).get_attribute('title') for i in range(selects.count())]
    check('chỉ còn ô Độ dài, không còn ô Góc nhìn', labels == ['Độ dài'], labels)
    check('không còn chữ "Người lao động" / "HR / quản lý" trong thanh tùy chọn',
          not any(w in panel.locator('.sp-options').inner_text() for w in ('Người lao động', 'HR / quản lý', 'Góc nhìn')))
    before = panel.inner_text()
    check('bản tóm tắt đã lưu (phiên bản 1) vẫn hiện', 'Loại hợp đồng' in before or 'Các bên' in before, before[:300])
    with page.expect_response(lambda r: '/summarize/' in r.url, timeout=60000) as resp:
        selects.nth(0).select_option('short')
    body = resp.value.json()
    check('đổi độ dài: máy chủ không nhận tham số góc nhìn', 'perspective' not in (resp.value.request.post_data or ''), resp.value.request.post_data)
    check('đổi độ dài: dựng lại từ phân tích đã có, không lưu đè', resp.value.ok and body.get('saved') is False, (resp.value.status, {k: body.get(k) for k in ('saved', 'error', 'cached')}))
    page.wait_for_timeout(800)
    panel.locator('.sp-options').screenshot(path=str(OUT / '6_bo_goc_nhin.png'))
    check('không có lỗi JavaScript', not errors, errors)
    print(f'{sum(ok)}/{len(ok)} kiểm tra đạt')
