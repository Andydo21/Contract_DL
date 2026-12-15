"""Browser check of the new-version form: saved value/term shown, new document read, person confirms (15/12/2026)."""
import json, sys, time
from pathlib import Path
from playwright.sync_api import sync_playwright
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
sys.stdout.reconfigure(encoding='utf-8')
HERE = Path(__file__).resolve().parent
OUT = HERE / 'form_xac_nhan'
PW = json.loads((HERE / 'seed.json').read_text(encoding='utf-8'))['users']['quanli_a_cu']
B = 'http://127.0.0.1:8000'
NEW = ['CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM', 'HỢP ĐỒNG CUNG CẤP DỊCH VỤ', 'Số: HD-2026-099',
       'Bên A: Công ty TNHH Minh An. Bên B: Công ty Cổ phần Công nghệ Sao Việt.',
       'Điều 3. Thời hạn hợp đồng', 'Hợp đồng có hiệu lực từ ngày 01/01/2026 đến hết ngày 31/12/2027.',
       'Điều 5. Giá trị hợp đồng', '5.1. Tổng giá trị hợp đồng là 250.000.000 đồng.', f'Mã tra cứu: {time.time()}']
pdfmetrics.registerFont(TTFont('Arial', r'C:\Windows\Fonts\arial.ttf'))
pdf = canvas.Canvas(str(HERE / 'files' / 'hop-dong-v2.pdf')); pdf.setFont('Arial', 11)
for i, line in enumerate(NEW): pdf.drawString(50, 800 - i * 22, line)
pdf.save()
ok = []
def check(name, cond, got=''):
    ok.append(cond); print(('✓' if cond else '✗'), name, '' if cond else f'— nhận: {got!r}', flush=True)
def boxes(page):
    return tuple(page.input_value(f'#version-{n}') for n in ('value', 'start', 'end'))
def notes(page):
    return {n: page.locator(f'#upload-version-modal .upload-source[data-for="{n}"]').inner_text() for n in ('contract_value', 'start_date', 'end_date')}
with sync_playwright() as p:
    page = p.chromium.launch(channel='msedge', headless=True).new_page(viewport={'width': 1440, 'height': 1100})
    errors = []; page.on('pageerror', lambda e: errors.append(str(e)))
    page.goto(B + '/login/'); page.evaluate("localStorage.setItem('cg-lang','vi')"); page.reload()
    page.fill('#username', 'quanli_a_cu'); page.fill('#password', PW); page.click('.btn-submit')
    page.wait_for_url(lambda u: '/login' not in u)
    page.goto(B + '/'); page.wait_for_selector('.contract-card')
    page.locator('.contract-card', has_text='HD-2026-099').filter(has_text='cung cấp dịch vụ').first.click()
    page.wait_for_url(lambda u: '/contracts/' in u); page.wait_for_selector('#btn-upload-new-version')
    detail_url = page.url
    page.click('#btn-upload-new-version'); page.wait_for_selector('#upload-version-modal.active')
    check('mở form: các ô là thông tin đang lưu', boxes(page) == ('180000000', '2026-01-01', '2027-06-30'), boxes(page))
    page.set_input_files('#version_file_input', str(HERE / 'files' / 'hop-dong-v2.pdf'))
    page.wait_for_selector('#upload-version-modal .upload-source[data-for="contract_value"]:not([hidden])', timeout=30000)
    page.wait_for_timeout(300)
    said = notes(page)
    check('đọc văn bản mới: giá trị 250.000.000, kết thúc 31/12/2027', boxes(page) == ('250000000', '2026-01-01', '2027-12-31'), boxes(page))
    check('ghi chú giá trị: văn bản mới ghi + đang lưu + câu gốc',
          said['contract_value'].startswith('Văn bản mới ghi: 250.000.000 (đang lưu: 180.000.000). Đọc từ: “') and '250.000.000 đồng' in said['contract_value'], said)
    check('ghi chú ngày bắt đầu: khớp', said['start_date'] == 'Khớp với văn bản mới.', said)
    page.locator('#upload-version-modal .modal-card').screenshot(path=str(OUT / '5_phien_ban_moi.png'))
    page.fill('#version-value', '240000000')
    box = page.locator('#upload-version-form input[name="summarize"]')
    if box.is_checked(): box.uncheck()
    with page.expect_response(lambda r: r.url.endswith('/versions/') and r.request.method == 'POST', timeout=120000) as resp:
        page.click('#btn-submit-version')
    check('máy chủ nhận phiên bản mới', resp.value.ok, resp.value.status)
    page.wait_for_function("!document.querySelector('#upload-version-modal').classList.contains('active')", timeout=30000)
    try: page.wait_for_function("document.querySelector('#meta-value').innerText.startsWith('240')", timeout=30000)
    except Exception: pass
    # Same page, no reload: the AJAX refresh must show the confirmed value and term.
    meta = (page.locator('#meta-value').inner_text(), page.locator('#meta-period').inner_text())
    check('lưu đúng giá trị người dùng xác nhận (240.000.000) và ngày kết thúc mới', meta[0].startswith('240.000.000') and '31/12/2027' in meta[1], meta)
    page.click('#btn-history-contract'); page.wait_for_selector('.ca-history-row'); page.wait_for_timeout(500)
    hist = page.locator('.ca-history-row').first.inner_text()
    check('lịch sử ghi Sửa thông tin với giá trị trước/sau', 'Sửa thông tin' in hist and '240000000.00' in hist, hist)
    page.keyboard.press('Escape'); page.wait_for_timeout(300)
    page.click('#btn-upload-new-version'); page.wait_for_selector('#upload-version-modal.active')
    page.click('#upload-version-modal .modal-tab-btn[data-tab="text-tab"]')
    page.fill('#version_raw_content', 'HỢP ĐỒNG CUNG CẤP DỊCH VỤ\nPhụ lục điều chỉnh nội dung công việc bảo trì, không thay đổi giá trị và thời hạn.')
    page.dispatch_event('#version_raw_content', 'input')
    page.wait_for_selector('#upload-version-modal .upload-source[data-for="contract_value"]:not([hidden])', timeout=30000)
    said = notes(page)
    check('dán văn bản không ghi giá trị: giữ thông tin đang lưu và báo rõ',
          boxes(page) == ('240000000', '2026-01-01', '2027-12-31') and said['contract_value'].startswith('Văn bản mới không ghi'), (boxes(page), said))
    check('không có lỗi JavaScript', not errors, errors)
    print(f'{sum(ok)}/{len(ok)} kiểm tra đạt')
