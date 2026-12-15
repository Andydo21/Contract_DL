"""Browser check of the upload form that reads value and term and lets the person confirm them (15/12/2026)."""
import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.stdout.reconfigure(encoding='utf-8')
HERE = Path(__file__).resolve().parent
OUT = HERE / 'form_xac_nhan'
OUT.mkdir(exist_ok=True)
BASE = 'http://127.0.0.1:8000'
PW = json.loads((HERE / 'seed.json').read_text(encoding='utf-8'))['users']['quanli_a_cu']
STAMP = time.strftime('%H%M%S')
results = []


def check(name, ok, got=''):
    results.append(ok)
    print(('✓' if ok else '✗'), name, '' if ok else f'— nhận: {got!r}', flush=True)


def values(page):
    return {n: page.input_value(f'#upload-{n}') for n in ('code', 'title', 'type', 'value', 'start', 'end')}


def notes(page):
    return {n: page.locator(f'.upload-source[data-for="{n}"]').inner_text() for n in ('contract_value', 'start_date', 'end_date')}


def open_form(page):
    page.goto(f'{BASE}/')
    page.wait_for_selector('.contract-card, #contracts-list-container p')
    page.click('#btn-open-upload')
    page.wait_for_selector('#upload-modal.active')


def wait_read(page):
    page.wait_for_selector('.upload-source[data-for="contract_value"]:not([hidden])', timeout=30000)
    page.wait_for_timeout(300)


with sync_playwright() as p:
    browser = p.chromium.launch(channel='msedge', headless=True)
    page = browser.new_page(viewport={'width': 1440, 'height': 1100}, locale='vi-VN')
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))
    page.goto(f'{BASE}/login/')
    page.evaluate("localStorage.setItem('cg-lang', 'vi')")
    page.reload()
    page.fill('#username', 'quanli_a_cu')
    page.fill('#password', PW)
    page.click('.btn-submit')
    page.wait_for_url(lambda url: '/login' not in url)

    # 1. A PDF that states value and term: the boxes are filled, each with its sentence.
    open_form(page)
    page.set_input_files('#file-input', str(HERE / 'files' / 'hop-dong.pdf'))
    wait_read(page)
    got, said = values(page), notes(page)
    check('PDF: điền sẵn giá trị 180.000.000 và ngày 01/01/2026 – 30/06/2027',
          (got['value'], got['start'], got['end']) == ('180000000', '2026-01-01', '2027-06-30'), got)
    check('PDF: điền sẵn mã, tiêu đề, loại', (got['code'], got['title'], got['type']) == ('HD-2026-099', 'HỢP ĐỒNG CUNG CẤP DỊCH VỤ', 'Cung cấp dịch vụ'), got)
    check('PDF: hiện câu gốc của giá trị', 'Tổng giá trị hợp đồng là 180.000.000 đồng' in said['contract_value'], said)
    check('PDF: hiện câu gốc của ngày', '01/01/2026' in said['start_date'] and '30/06/2027' in said['end_date'], said)
    page.locator('#upload-modal .modal-content').screenshot(path=str(OUT / '1_pdf_dien_san.png'))

    # 2. The person corrects the value and empties the end date, then saves: what they confirmed is what is stored.
    page.fill('#upload-code', f'HD-XN-{STAMP}')
    page.fill('#upload-value', '150000000')
    page.fill('#upload-end', '')
    box = page.locator('#upload-form input[name="summarize"]')
    if box.is_checked():
        box.uncheck()
    page.click('#upload-form button[type="submit"]')
    page.wait_for_selector('#upload-modal.active', state='detached', timeout=60000)
    page.locator('.contract-card', has_text=f'HD-XN-{STAMP}').first.click()
    page.wait_for_url(lambda url: '/contracts/' in url)
    page.wait_for_selector('#meta-value')
    meta = (page.locator('#meta-value').inner_text(), page.locator('#meta-period').inner_text())
    check('Lưu đúng giá trị người dùng sửa (150.000.000) và ngày kết thúc để trống', meta[0].startswith('150.000.000') and '30/06/2027' not in meta[1], meta)

    # 3. Pasted labour contract text: value not stated (a salary is not a value), dates filled.
    open_form(page)
    labour = (HERE / 'files' / 'labour.txt')
    page.fill('#upload-text', labour.read_text(encoding='utf-8'))
    page.dispatch_event('#upload-text', 'input')
    wait_read(page)
    got, said = values(page), notes(page)
    check('Dán văn bản lao động: giá trị để trống, báo "Không thấy trong văn bản"',
          got['value'] == '' and said['contract_value'].startswith('Không thấy trong văn bản'), (got, said))
    check('Dán văn bản lao động: điền ngày 01/03/2026 – 28/02/2027', (got['start'], got['end']) == ('2026-03-01', '2027-02-28'), got)
    page.locator('#upload-modal .modal-content').screenshot(path=str(OUT / '2_dan_van_ban_lao_dong.png'))

    # 4. A box the person typed is never overwritten by a later read.
    page.fill('#upload-value', '5000000')
    page.set_input_files('#file-input', str(HERE / 'files' / 'hop-dong.pdf'))
    wait_read(page)
    page.wait_for_timeout(1500)
    got = values(page)
    check('Ô người dùng đã gõ (5.000.000) không bị file mới ghi đè; ô do máy điền thì được điền lại',
          got['value'] == '5000000' and got['end'] == '2027-06-30', got)

    # 5. English interface: the new texts are translated.
    page.evaluate("localStorage.setItem('cg-lang', 'en')")
    open_form(page)
    page.reload()
    page.wait_for_selector('.contract-card, #contracts-list-container p')
    page.click('#btn-open-upload')
    page.wait_for_selector('#upload-modal.active')
    page.set_input_files('#file-input', str(HERE / 'files' / 'hop-dong.pdf'))
    wait_read(page)
    legend = page.locator('.upload-terms legend').inner_text()
    said = notes(page)
    check('Tiếng Anh: tiêu đề khung và câu "Read from"', legend == 'Value and term' and said['contract_value'].startswith('Read from'), (legend, said))
    page.locator('#upload-modal .modal-content').screenshot(path=str(OUT / '3_tieng_anh.png'))
    page.evaluate("localStorage.setItem('cg-lang', 'vi')")

    check('không có lỗi JavaScript', not errors, errors)
    print(f'{sum(results)}/{len(results)} kiểm tra đạt', flush=True)
