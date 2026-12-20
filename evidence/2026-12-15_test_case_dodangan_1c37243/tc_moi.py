"""Test cases for what changed on 15/12/2026, in a real browser against the Docker app and the real model:
TC-HD-21 the upload form reads value and term and the person confirms them, TC-HD-22 the same on a new version
(and an end date before the start date is refused), TC-TT-19 the Tóm tắt tab notes a stored value that differs from
the document. Uses the helpers of ui_e2e_v4.py; run after it, in the same UI Test company."""
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
source = (HERE / 'ui_e2e_v4.py').read_text(encoding='utf-8').split('\ndef main():')[0]
exec(compile(source, str(HERE / 'ui_e2e_v4.py'), 'exec'), globals())
OUT = HERE / 'shots_v4' / 'moi'
OUT.mkdir(parents=True, exist_ok=True)
CODE = f'HD-XN-{STAMP[-6:]}'
LABOUR_TEXT = '\n'.join(LABOUR)


def pdf_file(name, lines):
    pdf = canvas.Canvas(str(HERE / name))
    pdf.setFont('Arial', 11)
    for i, line in enumerate(lines):
        pdf.drawString(50, 800 - i * 22, line)
    pdf.save()


def boxes(page, prefix):
    return tuple(page.input_value(f'#{prefix}-{n}') for n in ('value', 'start', 'end'))


def notes(page, scope):
    return {n: page.locator(f'{scope} .upload-source[data-for="{n}"]').inner_text() for n in ('contract_value', 'start_date', 'end_date')}


@scenario('TC-HD-21 Form tải lên đọc giá trị, thời hạn để người dùng xác nhận')
def upload_confirm(page):
    dashboard(page)
    page.click('#btn-open-upload')
    page.wait_for_selector('#upload-modal.active')
    page.set_input_files('#file-input', str(HERE / 'hop-dong.pdf'))
    wait_read(page)
    got, said = boxes(page, 'upload'), notes(page, '#upload-form')
    check('HD-21 PDF: điền sẵn 180.000.000 và 01/01/2026 – 30/06/2027', got == ('180000000', '2026-01-01', '2027-06-30'), got)
    check('HD-21 PDF: hiện câu gốc của giá trị và ngày', 'Tổng giá trị hợp đồng là 180.000.000 đồng' in said['contract_value']
          and '30/06/2027' in said['end_date'], said)
    page.locator('#upload-modal .modal-content').screenshot(path=str(OUT / 'hd21_1_dien_san.png'))
    # A box typed by the person is kept when another file is read; a box the form filled is refilled.
    page.fill('#upload-value', '5000000')
    page.set_input_files('#file-input', str(HERE / 'hop-dong.pdf'))
    wait_read(page)
    page.wait_for_timeout(1500)
    got = boxes(page, 'upload')
    check('HD-21 ô người dùng đã gõ không bị file ghi đè', got[0] == '5000000' and got[2] == '2027-06-30', got)
    # The person corrects the value and empties the end date: what they confirmed is what is stored.
    page.fill('#upload-code', CODE)
    page.fill('#upload-title', 'Hợp đồng kiểm tra form xác nhận')
    page.fill('#upload-value', '150000000')
    page.fill('#upload-end', '')
    page.set_checked('#upload-form input[name="summarize"]', False)
    with page.expect_response(lambda r: '/api/contracts/' in r.url and r.request.method == 'POST', timeout=60000) as info:
        submit(page)
    cid = contract_id(page, CODE)
    row = page.request.get(f'{BASE}/api/contracts/{cid}/').json() if cid else {}
    check('HD-21 lưu đúng 150.000.000 người dùng sửa, ngày kết thúc để trống',
          info.value.ok and str(row.get('contract_value', '')).startswith('150000000') and not row.get('end_date')
          and row.get('start_date') == '2026-01-01', {k: row.get(k) for k in ('contract_value', 'start_date', 'end_date')})
    # Pasted labour contract: a salary is not a contract value; the dates are filled.
    dashboard(page)
    page.click('#btn-open-upload')
    page.wait_for_selector('#upload-modal.active')
    page.fill('#upload-text', LABOUR_TEXT)
    page.dispatch_event('#upload-text', 'input')
    wait_read(page)
    got, said = boxes(page, 'upload'), notes(page, '#upload-form')
    check('HD-21 dán hợp đồng lao động: giá trị trống, báo "Không thấy trong văn bản", điền 01/03/2026 – 28/02/2027',
          got == ('', '2026-03-01', '2027-02-28') and said['contract_value'].startswith('Không thấy trong văn bản'), (got, said))
    page.locator('#upload-modal .modal-content').screenshot(path=str(OUT / 'hd21_2_lao_dong.png'))
    page.click('#btn-cancel-upload')
    return cid


@scenario('TC-HD-22 Form xác nhận khi tải phiên bản mới')
def version_confirm(page, cid):
    pdf_file('hop-dong-v2.pdf', ['HỢP ĐỒNG CUNG CẤP DỊCH VỤ', f'Số: {CODE}', f'Mã tra cứu: {STAMP}',
                                 'Bên A: Công ty TNHH Minh An. Bên B: Công ty Cổ phần Công nghệ Sao Việt.',
                                 'Điều 3. Thời hạn hợp đồng', 'Hợp đồng có hiệu lực từ ngày 01/01/2026 đến hết ngày 31/12/2027.',
                                 'Điều 5. Giá trị hợp đồng', '5.1. Tổng giá trị hợp đồng là 250.000.000 đồng.',
                                 'Điều 6. Phạt vi phạm', 'Bên vi phạm chịu phạt 8% giá trị phần nghĩa vụ bị vi phạm.'])
    versions = lambda: len(page.request.get(f'{BASE}/api/contracts/{cid}/versions/').json()['versions'])
    page.goto(f'{BASE}/contracts/{cid}/')
    page.wait_for_selector('#btn-upload-new-version')
    page.click('#btn-upload-new-version')
    page.wait_for_selector('#upload-version-modal.active')
    check('HD-22 mở form: các ô là thông tin đang lưu', boxes(page, 'version') == ('150000000', '2026-01-01', ''), boxes(page, 'version'))
    page.set_input_files('#version_file_input', str(HERE / 'hop-dong-v2.pdf'))
    page.wait_for_selector('#upload-version-modal .upload-source[data-for="contract_value"]:not([hidden])', timeout=30000)
    page.wait_for_timeout(300)
    said = notes(page, '#upload-version-modal')
    check('HD-22 đọc văn bản mới: 250.000.000, kết thúc 31/12/2027', boxes(page, 'version') == ('250000000', '2026-01-01', '2027-12-31'),
          boxes(page, 'version'))
    check('HD-22 ghi chú: văn bản mới ghi, đang lưu, câu gốc; ngày bắt đầu khớp',
          said['contract_value'].startswith('Văn bản mới ghi: 250.000.000 (đang lưu: 150.000.000). Đọc từ: “')
          and said['start_date'] == 'Khớp với văn bản mới.', said)
    page.locator('#upload-version-modal .modal-card').screenshot(path=str(OUT / 'hd22_1_doc_van_ban_moi.png'))
    page.set_checked('#upload-version-form input[name="summarize"]', False)
    # End before start: refused before any version is made.
    page.fill('#version-start', '2028-01-01')
    before = versions()
    with page.expect_response(lambda r: r.url.endswith('/versions/') and r.request.method == 'POST', timeout=120000) as bad:
        page.click('#btn-submit-version')
    page.wait_for_timeout(800)
    check('HD-22 ngày kết thúc trước ngày bắt đầu: báo lỗi, không tạo phiên bản', bad.value.status == 400 and versions() == before,
          f'HTTP {bad.value.status} {bad.value.text()[:120]} | phiên bản {before} → {versions()}')
    # Fixed 15/12 after this run found it: a refused version opens the form again as the person left it (before, the
    # form came back with the saved values and the chosen file was not read again).
    page.wait_for_function("!document.querySelector('#scanner-loader').classList.contains('active')", timeout=20000)
    toast = ' '.join(page.locator('.toast-card').all_inner_texts())
    check('HD-22 ngày sai: toast báo "Ngày kết thúc phải sau ngày bắt đầu"', 'Ngày kết thúc phải sau ngày bắt đầu' in toast, toast[:200])
    page.wait_for_selector('#upload-version-modal.active', timeout=5000)
    chosen = page.locator('#selected-file-name').inner_text() if page.locator('#selected-file-name').is_visible() else ''
    check('HD-22 bị từ chối: form mở lại, giữ file, giá trị đã đọc và ngày người dùng nhập',
          'hop-dong-v2.pdf' in chosen and boxes(page, 'version') == ('250000000', '2028-01-01', '2027-12-31'),
          f'file: {chosen!r} | ô: {boxes(page, "version")}')
    page.locator('#upload-version-modal').screenshot(path=str(OUT / 'hd22_2_mo_lai_sau_loi.png'))
    page.fill('#version-start', '2026-01-01')
    page.set_checked('#upload-version-form input[name="summarize"]', False)
    page.fill('#version-value', '240000000')
    with page.expect_response(lambda r: r.url.endswith('/versions/') and r.request.method == 'POST', timeout=120000) as resp:
        page.click('#btn-submit-version')
    page.wait_for_function("!document.querySelector('#upload-version-modal').classList.contains('active')", timeout=30000)
    page.wait_for_function("!document.querySelector('#scanner-loader').classList.contains('active')", timeout=20000)
    try:
        page.wait_for_function("document.querySelector('#meta-value').innerText.startsWith('240')", timeout=30000)
    except Exception:
        pass
    meta = (page.locator('#meta-value').inner_text(), page.locator('#meta-period').inner_text())
    check('HD-22 lưu đúng 240.000.000 người dùng xác nhận và ngày kết thúc mới, không cần tải lại trang',
          resp.value.ok and meta[0].startswith('240.000.000') and '31/12/2027' in meta[1] and versions() == before + 1, meta)
    page.click('#btn-history-contract')
    page.wait_for_selector('.ca-history-row')
    page.wait_for_timeout(500)
    hist = page.locator('.ca-history-row').first.inner_text()
    check('HD-22 lịch sử có dòng Sửa thông tin', 'Sửa thông tin' in hist and '240000000' in hist, hist.replace('\n', ' · ')[:200])
    page.keyboard.press('Escape')
    page.wait_for_timeout(300)
    page.click('#btn-upload-new-version')
    page.wait_for_selector('#upload-version-modal.active')
    page.wait_for_timeout(800)
    check('HD-22 sau khi tải thành công: lần mở sau form sạch, các ô là thông tin mới lưu',
          not page.locator('#selected-file-name').is_visible() and boxes(page, 'version') == ('240000000', '2026-01-01', '2027-12-31')
          and page.locator('#upload-version-modal .upload-source:not([hidden])').count() == 0, boxes(page, 'version'))
    page.click('#btn-cancel-upload')
    page.wait_for_timeout(300)
    # Pasted text that states no value keeps the stored value and says so.
    page.click('#btn-upload-new-version')
    page.wait_for_selector('#upload-version-modal.active')
    page.click('#upload-version-modal .modal-tab-btn[data-tab="text-tab"]')
    page.fill('#version_raw_content', 'HỢP ĐỒNG CUNG CẤP DỊCH VỤ\nPhụ lục điều chỉnh nội dung công việc bảo trì, không thay đổi giá trị và thời hạn.')
    page.dispatch_event('#version_raw_content', 'input')
    page.wait_for_selector('#upload-version-modal .upload-source[data-for="contract_value"]:not([hidden])', timeout=30000)
    said = notes(page, '#upload-version-modal')
    check('HD-22 dán văn bản không ghi giá trị: giữ thông tin đang lưu và báo rõ',
          boxes(page, 'version') == ('240000000', '2026-01-01', '2027-12-31') and said['contract_value'].startswith('Văn bản mới không ghi'),
          (boxes(page, 'version'), said))
    page.click('#btn-cancel-upload')


@scenario('TC-TT-19 Nhắc khi thông tin lưu trên hợp đồng khác văn bản')
def mismatch(page, cid):
    page.goto(f'{BASE}/contracts/{cid}/')
    page.wait_for_selector('#summary-tab .sp-run:not([disabled])')
    start = time.time()
    page.click('#summary-tab .sp-run')
    page.wait_for_timeout(2500)
    done, _ = wait_summary(page)
    check('TT-19 tóm tắt phiên bản 2 bằng model thật', done, f'{time.time() - start:.0f}s | {page.locator("#summary-tab .sp-error").all_inner_texts()}')
    page.reload()
    page.wait_for_selector('#summary-tab .sp-body .sp-text')
    page.wait_for_timeout(1500)
    note = page.locator('.sp-mismatch').inner_text() if page.locator('.sp-mismatch').count() else ''
    check('TT-19 lệch: nhắc giá trị đang lưu 240.000.000, văn bản ghi 250.000.000',
          'đang lưu 240.000.000, văn bản ghi 250.000.000' in note, note)
    page.locator('#summary-tab').screenshot(path=str(OUT / 'tt19_1_dong_nhac.png'))
    page.click('#btn-edit-contract')
    page.wait_for_selector('#ca-contract_value')
    page.fill('#ca-contract_value', '250000000')
    page.locator('.ca-foot .ca-btn.primary').click()
    page.wait_for_selector('#ca-contract_value', state='detached')
    page.reload()
    page.wait_for_selector('#summary-tab .sp-body .sp-text')
    page.wait_for_timeout(1500)
    check('TT-19 sửa giá trị cho khớp văn bản: dòng nhắc biến mất', page.locator('.sp-mismatch').count() == 0,
          page.locator('.sp-mismatch').all_inner_texts())


with sync_playwright() as p:
    browser = p.chromium.launch(channel='msedge', headless=True)
    make_files()
    manager = session(browser, 'ui_quanli')
    manager.evaluate("localStorage.setItem('cg-lang', 'vi')")
    cid = upload_confirm(manager)
    if cid:
        version_confirm(manager, cid)
        mismatch(manager, cid)
    browser.close()
print(f"\nTỔNG mới {sum(r['ok'] for r in results)}/{len(results)} đạt")
for line in dict.fromkeys(problems):
    print(f'{problems.count(line)}x {line}')
(HERE / 'results_moi.json').write_text(json.dumps({'results': results, 'problems': problems}, ensure_ascii=False, indent=1), encoding='utf-8')
