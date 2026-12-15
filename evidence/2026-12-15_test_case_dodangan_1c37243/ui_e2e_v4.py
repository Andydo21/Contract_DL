"""Scenarios 2.1-2.5 in a real browser (Edge) against the Docker app, Postgres and the Kaggle model. No API is mocked."""
import json
import re
import sys
import time
import traceback
from pathlib import Path

import docx
from playwright.sync_api import sync_playwright
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

sys.stdout.reconfigure(encoding='utf-8')
HERE = Path(__file__).resolve().parent
OUT = HERE / 'shots_v4'
OUT.mkdir(exist_ok=True)
STAMP = time.strftime('%Y%m%d%H%M%S')  # new text every run: no answer can come from the cache
BASE = 'http://127.0.0.1:8000'
USERS = json.loads((HERE / 'seed.json').read_text(encoding='utf-8'))['users']
results, problems = [], []


def contract_lines(value, end):
    return ['CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM', 'HỢP ĐỒNG CUNG CẤP DỊCH VỤ', 'Số: HD-2026-099', f'Mã tra cứu: {STAMP}',
            'Bên A (bên sử dụng dịch vụ): Công ty TNHH Minh An, đại diện: Ông Trần Văn Minh.',
            'Bên B (bên cung cấp dịch vụ): Công ty Cổ phần Công nghệ Sao Việt, đại diện: Bà Lê Thu Hà.',
            'Điều 1. Đối tượng hợp đồng', 'Bên B cung cấp dịch vụ bảo trì hệ thống phần mềm cho Bên A.',
            'Điều 2. Nội dung công việc', 'Bên B bảo trì hệ thống hằng tháng và khắc phục sự cố trong vòng 24 giờ.',
            'Điều 3. Thời hạn hợp đồng', f'Hợp đồng có hiệu lực từ ngày 01/01/2026 đến hết ngày {end}.',
            'Điều 4. Quyền và nghĩa vụ của các bên', 'Bên A cung cấp thông tin cần thiết. Bên B bảo mật thông tin của Bên A.',
            'Điều 5. Giá trị hợp đồng và phương thức thanh toán', f'5.1. Tổng giá trị hợp đồng là {value} đồng.',
            '5.2. Bên A thanh toán cho Bên B theo quý bằng chuyển khoản.',
            'Điều 6. Phạt vi phạm', 'Bên vi phạm chịu phạt vi phạm bằng 8% giá trị phần nghĩa vụ bị vi phạm.']


LABOUR = ['CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM', 'HỢP ĐỒNG LAO ĐỘNG', 'Số: HD-2026-090',
          'Người sử dụng lao động: Công ty TNHH Minh An, đại diện: Ông Trần Văn Minh.',
          'Người lao động: Ông Nguyễn Văn B, sinh ngày 10/05/1995.',
          'Điều 1. Công việc và địa điểm làm việc', 'Người lao động làm kế toán tại trụ sở công ty ở Hà Nội.',
          'Điều 2. Thời hạn hợp đồng', 'Hợp đồng có thời hạn 12 tháng, từ ngày 01/03/2026 đến hết ngày 28/02/2027.',
          'Điều 3. Tiền lương', 'Mức lương là 15.000.000 đồng/tháng, trả bằng chuyển khoản vào ngày 05 hằng tháng.',
          'Điều 4. Thời giờ làm việc, nghỉ ngơi', 'Làm việc 8 giờ/ngày, 5 ngày/tuần, nghỉ thứ Bảy và Chủ nhật.',
          'Điều 5. Bảo hiểm', 'Hai bên đóng bảo hiểm xã hội, bảo hiểm y tế và bảo hiểm thất nghiệp theo quy định.',
          'Điều 6. Quyền và nghĩa vụ của người lao động', 'Người lao động được hưởng phụ cấp ăn trưa 730.000 đồng/tháng và 12 ngày nghỉ phép năm.',
          'Người lao động phải giữ bí mật thông tin của công ty.',
          'Điều 7. Chấm dứt hợp đồng', 'Người lao động muốn chấm dứt hợp đồng phải báo trước ít nhất 30 ngày.']


def make_files():
    pdfmetrics.registerFont(TTFont('Arial', r'C:\Windows\Fonts\arial.ttf'))
    pdf = canvas.Canvas(str(HERE / 'hop-dong.pdf'))
    pdf.setFont('Arial', 11)
    for i, line in enumerate(contract_lines('180.000.000', '30/06/2027')):
        pdf.drawString(50, 800 - i * 24, line)
    pdf.save()
    doc = docx.Document()
    for line in contract_lines('150.000.000', '31/12/2026'):
        doc.add_paragraph(line)
    doc.save(HERE / 'hop-dong-tom-tat.docx')
    labour = docx.Document()
    for line in LABOUR + [f'Mã tra cứu: {STAMP}']:
        labour.add_paragraph(line)
    labour.save(HERE / 'hop-dong-lao-dong.docx')
    data = (HERE / 'hop-dong.pdf').read_bytes()
    (HERE / 'file-lon.pdf').write_bytes(data + b'\n%' + b'0' * (26 * 1024 * 1024))
    (HERE / 'sai-loai.exe').write_bytes(b'MZ test')
    (HERE / 'gia.pdf').write_bytes(b'this is not a pdf')


def check(name, ok, detail=''):
    results.append({'name': name, 'ok': bool(ok), 'detail': str(detail)[:400]})
    print(('PASS ' if ok else 'FAIL ') + name + (f' | {str(detail)[:260]}' if detail != '' else ''), flush=True)


def scenario(name):
    def wrap(fn):
        def run(*args):
            print(f'\n=== {name}', flush=True)
            try:
                return fn(*args)
            except Exception as error:
                check(f'{name}: chạy hết kịch bản', False, f'{type(error).__name__}: {str(error).splitlines()[0]}')
                traceback.print_exc(limit=2)
                try:
                    args[0].screenshot(path=str(OUT / f'loi_{re.sub(r"[^0-9.]", "", name)}.png'))
                except Exception:
                    pass
        return run
    return wrap


def shot(page, name):
    page.wait_for_timeout(500)
    page.screenshot(path=str(OUT / f'{name}.png'))


def session(browser, username):
    context = browser.new_context(viewport={'width': 1440, 'height': 950}, locale='vi-VN', timezone_id='Asia/Ho_Chi_Minh',
                                  accept_downloads=True)
    context.set_default_timeout(15000)
    page = context.new_page()
    page.on('pageerror', lambda e: problems.append(f'[{username}] JS: {str(e)[:200]}'))
    page.on('response', lambda r: problems.append(f'[{username}] HTTP {r.status} {r.request.method} {r.url.replace(BASE, "")[:110]}')
            if r.status >= 400 and r.url.startswith(BASE) else None)
    page.goto(f'{BASE}/login/')
    page.fill('#username', username)
    page.fill('#password', USERS[username])
    page.click('.btn-submit')
    page.wait_for_url(lambda url: '/login' not in url)
    return page


def dashboard(page):
    page.goto(f'{BASE}/')
    page.wait_for_selector('.contract-card, #contracts-list-container p')
    page.wait_for_timeout(800)


def codes(page):
    return [c.strip() for c in page.locator('.contract-card .card-code').all_inner_texts()]


def contract_id(page, code):
    rows = page.request.get(f'{BASE}/api/contracts/').json()
    rows = rows if isinstance(rows, list) else rows.get('contracts', [])
    return next((r['id'] for r in rows if r['contract_code'] == code), None)


def fill_upload(page, code, title, file=None, value='', start='', end='', kind='', summarize=True):
    if not page.locator('#upload-modal.active').count():  # hidden by opacity, so visibility alone does not tell
        page.click('#btn-open-upload')
    page.wait_for_selector('#upload-modal.active')
    page.wait_for_timeout(500)
    for selector, text in (('#upload-code', code), ('#upload-title', title), ('#upload-type', kind), ('#upload-value', value),
                           ('#upload-start', start), ('#upload-end', end)):
        page.fill(selector, text)
    if file:
        page.set_input_files('#file-input', str(HERE / file))
        wait_read(page)
    page.set_checked('#upload-form input[name="summarize"]', summarize)


def wait_read(page):
    # Since 15/12 the form reads value and term from the chosen file and fills the boxes left empty; boxes typed above
    # are kept. Wait for that read so it cannot land after the submit. Files it cannot read show no note: go on.
    try:
        page.wait_for_selector('.upload-source[data-for="contract_value"]:not([hidden])', timeout=20000)
    except Exception:
        pass
    page.wait_for_timeout(300)


def submit(page):
    page.click('#upload-form button[type="submit"]')


def upload_error(page):
    page.wait_for_function("() => { const e = document.getElementById('upload-error'); return e && !e.hidden && e.textContent.trim(); }")
    return page.inner_text('#upload-error').strip()


@scenario('2.1 Thêm hợp đồng')
def add(page):
    dashboard(page)
    before = codes(page)
    check('2.1 danh sách ban đầu có 3 hợp đồng', len(before) == 3, before)
    shot(page, '21_1_danh_sach')
    page.click('#btn-open-upload')
    page.wait_for_selector('#upload-code', state='visible')
    check('2.1 ô tóm tắt ngay được chọn sẵn', page.is_checked('#upload-form input[name="summarize"]'))
    shot(page, '21_2_form_trong')
    fill_upload(page, 'HD-2026-099', 'Hợp đồng cung cấp dịch vụ')
    submit(page)
    text = upload_error(page)
    check('2.1 không có file lẫn nội dung bị từ chối', 'file' in text or 'nội dung' in text, text)
    fill_upload(page, 'HD-2026-099', 'Hợp đồng cung cấp dịch vụ', 'hop-dong.pdf', start='2026-12-31', end='2026-01-01')
    submit(page)
    text = upload_error(page)
    check('2.1 (6a) ngày kết thúc trước ngày bắt đầu', 'Ngày kết thúc' in text, text)
    fill_upload(page, 'HD-2026-099', 'Hợp đồng cung cấp dịch vụ', 'hop-dong.pdf', '150000000', '2026-01-01', '2026-12-31', 'Dịch vụ')
    shot(page, '21_3_form_da_dien')
    with page.expect_response(lambda r: '/api/contracts/' in r.url and r.request.method == 'POST', timeout=60000) as info:
        submit(page)
    check('2.1 tải hợp đồng lên thành công', info.value.ok, f'HTTP {info.value.status}')
    page.locator('.contract-card', has_text='HD-2026-099').first.wait_for()
    page.wait_for_timeout(1200)
    shot(page, '21_4_sau_khi_them')
    dashboard(page)
    after = codes(page)
    check('2.1 hợp đồng mới đứng đầu, đủ 4 hợp đồng', len(after) == 4 and 'HD-2026-099' in after[0], after)
    check('2.1 trạng thái Bản nháp', 'nháp' in page.locator('.contract-card').first.inner_text().lower(),
          page.locator('.contract-card').first.inner_text().replace('\n', ' · '))


@scenario('2.1b Ngoại lệ khi thêm')
def add_errors(page):
    for name, file, expect in (('6b mã trùng', 'hop-dong.pdf', 'đã tồn tại'), ('6c sai loại file', 'sai-loai.exe', ''),
                               ('6c nội dung không phải PDF', 'gia.pdf', 'không phải PDF')):
        dashboard(page)
        count = len(codes(page))
        code = 'HD-2026-099' if name.startswith('6b') else 'HD-2026-ERR'
        fill_upload(page, code, 'Hợp đồng thử lỗi', file)
        submit(page)
        try:
            text = upload_error(page)
        except Exception:
            text = ' / '.join(page.locator('#upload-file-warning, .toast-card').all_inner_texts())
        shot(page, f'21_loi_{name[:2]}_{file.split(".")[0]}')
        dashboard(page)
        check(f'2.1 ({name}) báo lỗi và không tạo hợp đồng', text.strip() and expect in text and len(codes(page)) == count, text)


@scenario('2.2 Xem hợp đồng')
def view(page, cid):
    dashboard(page)
    check('2.2 thành viên không thấy nút Tải hợp đồng lên', not page.locator('#btn-open-upload').is_visible())
    card = page.locator('.contract-card', has_text='HD-2026-099').first.inner_text()
    shot(page, '22_1_danh_sach')
    check('2.2 thẻ hiện mã, trạng thái, tiêu đề, giá trị, rủi ro', all(t in card for t in ('HD-2026-099', 'Hợp đồng cung cấp dịch vụ',
          '150.000.000', 'rủi ro')) and 'nháp' in card.lower(), card.replace('\n', ' · '))
    check('2.2 thẻ hiện trạng thái tóm tắt', 'tóm tắt' in card.lower(), card.replace('\n', ' · '))
    page.fill('#contract-search-input', '099')
    page.wait_for_timeout(800)
    check('2.2 tìm "099" còn 1/4', page.inner_text('#contract-count').strip() == '1 / 4 hợp đồng', page.inner_text('#contract-count'))
    shot(page, '22_2_tim_kiem')
    page.fill('#contract-search-input', 'zzz')
    page.wait_for_timeout(800)
    text = page.inner_text('#contracts-list-container')
    check('2.2 (4a) không có kết quả', 'Không có hợp đồng nào khớp' in text, text.replace('\n', ' '))
    page.click('#btn-clear-search')
    page.wait_for_timeout(600)
    check('2.2 xóa từ khóa hiện lại đủ 4', len(codes(page)) == 4)
    # Since 11/12 (27889e9) the list only lists: a click on a card opens the contract's own page.
    page.locator('.contract-card', has_text='HD-2026-099').first.click()
    page.wait_for_url(f'**/contracts/{cid}/')
    page.wait_for_selector('#btn-history-contract')
    meta = ' · '.join(' '.join(t.split()) for t in page.locator('.meta-card').all_text_contents())
    check('2.2 bấm thẻ mở trang chi tiết (có loại, thời hạn)', 'Dịch vụ' in meta and '2026' in page.text_content('#meta-period')
          and page.get_attribute('#contract-meta', 'data-end') == '2026-12-31', meta[:200])
    check('2.2 thành viên không thấy nút Sửa/Xóa', page.locator('#btn-edit-contract, #btn-delete-contract').count() == 0)
    check('2.2 thành viên không thấy nút New Version', page.locator('#btn-upload-new-version').count() == 0)
    tabs = [t.strip() for t in page.locator('.panel-tab-btn').all_inner_texts()]
    check('2.2 tab Tóm tắt đứng đầu', tabs and 'Tóm tắt' in tabs[0], tabs)
    shot(page, '22_4_trang_chi_tiet')
    page.click('#btn-history-contract')
    page.wait_for_selector('.ca-history-row')
    text = page.inner_text('.ca-history')
    check('2.2 lịch sử có "Tạo hợp đồng"', 'Tạo hợp đồng' in text and 'ui_quanli' in text, text.replace('\n', ' · '))
    shot(page, '22_5_lich_su')
    response = page.goto(f'{BASE}/contracts/99999999/')
    check('2.2 (6b) hợp đồng không tồn tại trả 404', response.status == 404, response.status)
    response = page.goto(f'{BASE}/contracts/{cid}/?version_id=99999999')
    check('2.2 phiên bản không thuộc hợp đồng trả 404', response.status == 404, response.status)


@scenario('2.2c Thành viên tự gửi yêu cầu tạo hợp đồng')
def staff_create(page):
    dashboard(page)
    page.goto(f'{BASE}/?upload=1')
    page.wait_for_timeout(1200)
    check('2.2 ?upload=1 không mở form cho thành viên', page.locator('#upload-modal.active').count() == 0 and len(codes(page)) > 0)
    answer = page.evaluate('''async () => {
        const token = decodeURIComponent((document.cookie.match(/csrftoken=([^;]+)/) || [])[1] || '');
        const form = new FormData();
        Object.entries({contract_code: 'HD-STAFF', title: 'x', raw_content: 'Điều 1.', summarize: 'false'}).forEach(([k, v]) => form.append(k, v));
        const r = await fetch('/api/contracts/', {method: 'POST', headers: {'X-CSRFToken': token}, body: form});
        return {status: r.status, text: (await r.text()).slice(0, 150)};
    }''')
    check('2.1 (TH-12) máy chủ từ chối thành viên tạo hợp đồng', answer['status'] == 403 and 'Only Managers' in answer['text'], answer)


@scenario('2.2b Công ty khác')
def other_company(page, cid):
    response = page.goto(f'{BASE}/contracts/{cid}/')
    text = page.inner_text('body')
    shot(page, '22_6_cong_ty_khac')
    check('2.2 (6a) công ty khác không xem được nội dung', 'HD-2026-099' not in text and ('denied' in text.lower() or 'quyền' in text.lower()),
          text.replace('\n', ' ')[:160])
    check('2.2 (6a) trang không có quyền trả HTTP 403', response.status == 403, f'HTTP {response.status}')


@scenario('2.3 Sửa thông tin')
def edit(page, cid):
    page.goto(f'{BASE}/contracts/{cid}/')
    check('2.3 quản lí thấy nút New Version', page.locator('#btn-upload-new-version').is_visible())
    # A job that fails before it makes a run (15/12: WorkflowBusyError when another document is being extracted) leaves
    # the label at "Chưa trích xuất."; the check below only needs a label that no longer changes.
    page.wait_for_function("() => /Trích xuất chưa hoàn tất|Đã trích xuất xong|Chưa trích xuất/.test(document.getElementById('extraction-progress-label').textContent)", timeout=420000)
    label = page.inner_text('#extraction-progress')
    check('2.3 lỗi trích xuất không lộ địa chỉ nội bộ', 'host.docker' not in label and '8010' not in label, label.replace('\n', ' '))
    page.click('#btn-edit-contract')
    page.wait_for_selector('.ca-dialog #ca-title')
    shot(page, '23_1_hop_thoai')
    page.click('.ca-dialog button[type="submit"]')
    page.wait_for_timeout(700)
    text = page.inner_text('.ca-dialog')
    check('2.3 (5a) không đổi gì', 'Chưa có thay đổi nào để lưu' in text)
    page.fill('#ca-title', '')
    page.click('.ca-dialog button[type="submit"]')
    page.wait_for_timeout(900)
    error = page.inner_text('.ca-error')
    check('2.3 (6a) để trống tiêu đề bị chặn', 'tiêu đề' in error, error)
    page.fill('#ca-title', 'Hợp đồng cung cấp dịch vụ')
    page.click('.ca-dialog button:has-text("Gợi ý từ văn bản")')
    page.wait_for_function("() => { const n = document.querySelector('.ca-dialog .ca-note:not(.full)'), e = document.querySelector('.ca-dialog .ca-error'); return n && !n.hidden && /Đã điền|Không|đề xuất/.test(n.textContent) || (e && !e.hidden && /gợi ý/.test(e.textContent)); }", timeout=90000)
    page.wait_for_timeout(500)
    note = page.inner_text('.ca-dialog .ca-note:not(.full)') if page.locator('.ca-dialog .ca-note:not(.full)').is_visible() else page.inner_text('.ca-error')
    boxes = [b.inner_text().replace('\n', ' ') for b in page.locator('.ca-suggestion').all() if b.is_visible()]
    shot(page, '23_2_goi_y')
    check('2.3 gợi ý đọc được từ PDF', len(boxes) >= 2, f'{note} | {boxes}')
    for name in ('contract_value', 'end_date'):
        button = page.locator(f'.ca-suggestion[data-for="{name}"] .ca-link')
        if button.count() and button.first.is_visible():
            button.first.click()
        else:
            check(f'2.3 có gợi ý cho {name}', False)
            page.fill(f'#ca-{name}', '180000000' if name == 'contract_value' else '2027-06-30')
    shot(page, '23_3_truoc_khi_luu')
    with page.expect_response(lambda r: f'/api/contracts/{cid}/' in r.url and r.request.method in ('PATCH', 'PUT')) as info:
        page.click('.ca-dialog button[type="submit"]')
    check('2.3 lưu thành công', info.value.status == 200, info.value.status)
    try:
        page.wait_for_function("() => performance.getEntriesByType('navigation')[0].type === 'reload'", timeout=8000)
        page.wait_for_function("() => /Đã lưu thay đổi/.test((document.querySelector('.ca-toast') || {}).textContent || '')", timeout=8000)
        check('2.3 thông báo Đã lưu thay đổi', True)
    except Exception as error:
        check('2.3 thông báo Đã lưu thay đổi', False, str(error).splitlines()[0])
    page.wait_for_load_state('load')
    rows = page.request.get(f'{BASE}/api/contracts/{cid}/history/').json()['history']
    fields = sorted(c['field'] for c in rows[0]['changes'])
    check('2.3 lưu đúng 2 trường', fields == ['contract_value', 'end_date'], rows[0]['changes'])
    shot(page, '23_4_da_luu')
    page.click('#btn-history-contract')
    page.wait_for_selector('.ca-history-row')
    text = page.inner_text('.ca-history').replace('\n', ' ')
    check('2.3 lịch sử có giá trị trước và sau', 'Sửa thông tin' in text and '→' in text and '180000000' in text.replace('.', '') and '2027' in text, text)
    shot(page, '23_5_lich_su')


def pill(page):
    return page.locator('#summary-tab .sp-pill').first.inner_text().strip()


def wait_summary(page, seconds=300):
    start = time.time()
    while time.time() - start < seconds:
        if pill(page) in ('Đã có tóm tắt',) and page.locator('#summary-tab .sp-body .sp-text').count():
            return True, time.time() - start
        if page.locator('#summary-tab .sp-error').count():
            return False, time.time() - start
        page.wait_for_timeout(1000)
    return False, time.time() - start


@scenario('2.1c Tóm tắt nền sau khi tải lên')
def background_summary(page, cid):
    page.goto(f'{BASE}/contracts/{cid}/')
    page.wait_for_selector('#summary-tab .sp-pill')
    state = ''
    start = time.time()
    while time.time() - start < 300:
        answer = page.request.get(f'{BASE}/api/ai/contracts/{cid}/summary/').json()
        state = (answer.get('status') or {}).get('state')
        if answer.get('summary') or state == 'failed':
            break
        page.wait_for_timeout(4000)
    page.reload()
    page.wait_for_selector('#summary-tab .sp-pill')
    page.wait_for_timeout(2000)
    shot(page, '21_5_tom_tat_nen')
    check('2.1 tóm tắt nền chạy xong với model thật', answer.get('summary') and 'Qwen' in (answer.get('model_id') or ''),
          f"state={state}, model={answer.get('model_id')}, nhãn={pill(page)}, error={(answer.get('status') or {}).get('error')}")


@scenario('2.5 Tóm tắt hợp đồng')
def summarize(page, cid):
    page.goto(f'{BASE}/contracts/{cid}/')
    page.wait_for_selector('#summary-tab .sp-run')
    page.wait_for_function("() => !/Đang tải/.test(document.querySelector('#summary-tab .sp-pill').textContent)")
    had_text = page.request.get(f'{BASE}/api/ai/contracts/{cid}/summary/').json()['has_text']
    check('lỗi 1: bắt đầu tóm tắt khi chưa có text trong DB', had_text is False, f'has_text={had_text}')
    check('2.5 trạng thái đầu là Chưa tóm tắt', pill(page) == 'Chưa tóm tắt', pill(page))
    shot(page, '25_1_chua_tom_tat')
    selects = page.locator('#summary-tab .sp-options select')
    check('2.5 không còn ô Góc nhìn, chỉ còn ô Độ dài', selects.count() == 1, selects.count())
    options = selects.nth(0).locator('option').all_inner_texts()
    check('2.5 độ dài có đủ 3 lựa chọn', options == ['Chi tiết', 'Ngắn', '1 câu'], options)
    selects.nth(0).select_option('short')
    page.check('#summary-tab .sp-check input')
    page.wait_for_timeout(500)
    start = time.time()
    page.click('#summary-tab .sp-run')
    page.wait_for_timeout(2500)
    running = pill(page)
    run = page.locator('#summary-tab .sp-run')
    check('2.5 hiện trạng thái đang chạy và khóa nút', 'Đang' in running and (run.count() == 0 or run.first.is_disabled()), running)
    shot(page, '25_2_dang_tom_tat')
    done, _ = wait_summary(page)
    elapsed = time.time() - start
    error = page.locator('#summary-tab .sp-error').all_inner_texts()
    text = page.locator('#summary-tab .sp-body .sp-text').first.inner_text() if page.locator('#summary-tab .sp-body .sp-text').count() else ''
    check('2.5 tóm tắt xong bằng model thật', done, f'{elapsed:.1f}s (từ lúc bấm) | {page.locator("#summary-tab .sp-meta").all_inner_texts()} | {error}')
    print('--- bản tóm tắt ---\n' + text[:1500] + '\n-------------------', flush=True)
    check('2.5 đúng giá trị hợp đồng trong văn bản', '150.000.000' in text, '')
    body = page.inner_text('#summary-tab')
    stray = [line for line in body.splitlines() if line.strip() == 'null']
    check('2.5 khung tóm tắt không hiện chữ "null"', not stray, f'{len(stray)} dòng "null"')
    check('2.5 có ngày quan trọng', page.locator('#summary-tab .sp-date').count() >= 1, page.locator('#summary-tab .sp-date').all_inner_texts())
    check('2.5 hợp đồng dịch vụ không có danh mục bắt buộc', page.locator('#summary-tab .sp-checklist').count() == 0)
    for _ in range(84):  # trích xuất chạy thật (bật GPU runtime) có thể xong sau bản tóm tắt: chờ tới 7 phút
        saved = page.request.get(f'{BASE}/api/ai/contracts/{cid}/summary/').json()
        if saved.get('has_text'):
            break
        page.wait_for_timeout(5000)
    check('lỗi 1: text trích xuất đã có mà bản tóm tắt không bị coi là cũ', saved['has_text'] and not saved['stale'],
          f"has_text={saved['has_text']}, stale={saved['stale']}, nhãn={pill(page)}, nguồn={(saved['result'] or {}).get('origin')}")
    check('2.5 thành viên không thấy nút Tóm tắt lại', page.locator('#summary-tab .sp-run').count() == 0)
    page.locator('#summary-tab').screenshot(path=str(OUT / '25_3_ket_qua.png'))
    cites = page.locator('#summary-tab .sp-text .sp-cite')
    labels = cites.all_inner_texts()
    if labels:
        index = labels.index('Điều 5') if 'Điều 5' in labels else 0
        cites.nth(index).click()
        page.wait_for_selector('#summary-tab .sp-citation pre')
        quote = page.inner_text('#summary-tab .sp-citation')
        check('2.5 bấm trích dẫn mở điều khoản gốc', labels[index] in quote and 'Không' not in quote[:60], quote.replace('\n', ' '))
        page.locator('#summary-tab').screenshot(path=str(OUT / '25_4_trich_dan.png'))
    else:
        check('2.5 bản tóm tắt có trích dẫn bấm được', False, 'không có trích dẫn')
    with page.expect_download(timeout=60000) as info:
        page.click('#summary-tab button:has-text("Tải Word")')
    path = OUT / info.value.suggested_filename
    info.value.save_as(str(path))
    words = '\n'.join(p.text for p in docx.Document(str(path)).paragraphs)
    check('2.5 tải được file Word đúng tên', info.value.suggested_filename == 'tom-tat-HD-2026-100-v1.docx' and len(words) > 50,
          f'{info.value.suggested_filename}, {len(words)} ký tự')
    page.reload()
    page.wait_for_selector('#summary-tab .sp-body .sp-text')
    check('2.5 tải lại trang vẫn còn bản tóm tắt', pill(page) == 'Đã có tóm tắt', pill(page))


@scenario('2.5b Quản lí tóm tắt lại')
def rerun(page, cid):
    url = f'{BASE}/api/ai/contracts/{cid}/summary/'
    before = page.request.get(url).json()['summary']
    page.goto(f'{BASE}/contracts/{cid}/')
    page.wait_for_selector('#summary-tab .sp-body .sp-text')
    page.click('#summary-tab .sp-run')
    page.wait_for_selector('#summary-tab .sp-confirm')
    check('2.5 (3a) quản lí được hỏi xác nhận', 'Tóm tắt lại sẽ thay' in page.inner_text('#summary-tab .sp-confirm'))
    shot(page, '25_5_xac_nhan')
    start = time.time()
    page.click('#summary-tab .sp-confirm-yes')
    page.wait_for_timeout(2500)
    check('2.5 (3a) đang chạy lại', 'Đang' in pill(page), pill(page))
    done, _ = wait_summary(page)
    check('2.5 (3a) tóm tắt lại xong', done, f'{time.time() - start:.1f}s | {page.locator("#summary-tab .sp-error").all_inner_texts()}')
    page.reload()
    page.wait_for_selector('#summary-tab .sp-body .sp-text')
    page.wait_for_timeout(800)
    changed = page.request.get(url).json()['summary'] != before
    shown = page.locator('#summary-tab .sp-previous').count() == 1
    check('2.5 (3a) bản trước chỉ được giữ khi nội dung đổi', shown == changed, f'nội dung đổi={changed}, hiện bản trước={shown}')
    page.locator('#summary-tab').screenshot(path=str(OUT / '25_6_sau_khi_chay_lai.png'))


@scenario('2.5c Hợp đồng lao động, bản ngắn')
def labour(page, cid):
    page.goto(f'{BASE}/contracts/{cid}/')
    page.wait_for_selector('#summary-tab .sp-run:not([disabled])')
    check('2.5 lao động: trạng thái đầu là Chưa tóm tắt', pill(page) == 'Chưa tóm tắt', pill(page))
    shot(page, '25_7_lao_dong_truoc')
    page.locator('#summary-tab .sp-options select').nth(0).select_option('short')
    page.check('#summary-tab .sp-check input')
    start = time.time()
    page.click('#summary-tab .sp-run')
    page.wait_for_timeout(2500)
    check('2.5 lao động: đang chạy', 'Đang' in pill(page), pill(page))
    done, _ = wait_summary(page)
    meta = page.locator('#summary-tab .sp-meta').all_inner_texts()
    check('2.5 lao động: xong bằng model thật, không từ cache', done and 'cache' not in ' '.join(meta),
          f'{time.time() - start:.1f}s từ lúc bấm | {meta} | {page.locator("#summary-tab .sp-error").all_inner_texts()}')
    text = page.locator('#summary-tab .sp-body .sp-text').first.inner_text()
    print('--- tóm tắt lao động ---\n' + text[:1500] + '\n-------------------', flush=True)
    check('2.5 lao động: đúng mức lương', '15.000.000' in text)
    items = page.locator('#summary-tab .sp-checklist').all_inner_texts()
    check('2.5 lao động: có danh mục nội dung bắt buộc', len(items) == 1, items)
    check('2.5 lao động: không hiện chữ "null"', not [x for x in page.inner_text('#summary-tab').splitlines() if x.strip() == 'null'])
    check('2.5 lao động: có ngày quan trọng', page.locator('#summary-tab .sp-date').count() >= 1, page.locator('#summary-tab .sp-date').all_inner_texts())
    page.locator('#summary-tab').screenshot(path=str(OUT / '25_8_lao_dong_ket_qua.png'))
    cite = page.locator('#summary-tab .sp-text .sp-cite')
    if cite.count():
        label = cite.first.inner_text()
        cite.first.click()
        page.wait_for_selector('#summary-tab .sp-citation pre')
        quote = page.inner_text('#summary-tab .sp-citation')
        check('2.5 lao động: trích dẫn mở điều khoản gốc', label in quote, quote.replace('\n', ' '))
        shot(page, '25_9_lao_dong_trich_dan')
    else:
        check('2.5 lao động: có trích dẫn bấm được', False, 'không có trích dẫn')
    with page.expect_download(timeout=60000) as info:
        page.click('#summary-tab button:has-text("Tải Word")')
    path = OUT / info.value.suggested_filename
    info.value.save_as(str(path))
    words = '\n'.join(p.text for p in docx.Document(str(path)).paragraphs)
    check('2.5 lao động: Word đúng độ dài, không còn góc nhìn', info.value.suggested_filename == 'tom-tat-HD-2026-090-v1.docx'
          and 'bản ngắn' in words and 'góc nhìn' not in words.lower(), f'{info.value.suggested_filename} | {words[:200]}')


@scenario('2.5d Giới hạn 10 lượt mỗi phút')
def rate_limit(page, cid):
    page.goto(f'{BASE}/contracts/{cid}/')
    page.wait_for_selector('#summary-tab .sp-body .sp-text')
    selects = page.locator('#summary-tab .sp-options select')
    message, tries = '', 0
    # giới hạn đếm theo từng phút đồng hồ: 22 lượt rơi vào tối đa hai phút thì một phút chắc chắn quá 10 lượt
    for i in range(22):
        with page.expect_response(lambda r: r.url.endswith('/summarize/'), timeout=60000) as info:
            selects.nth(0).select_option(('short', 'one_sentence')[i % 2])
        tries += 1
        page.wait_for_timeout(300)
        if info.value.status == 429:
            message = ' '.join(page.locator('#summary-tab .sp-error').all_inner_texts())
            break
        if not info.value.ok:
            message = f'HTTP {info.value.status}'
            break
    shot(page, '25_10_qua_gioi_han')
    check('2.5 (4b) quá 10 lượt một phút báo lỗi 429', 'quá nhiều yêu cầu' in message, f'lượt {tries}: {message}')


@scenario('2.5e File trên 25 MB')
def too_large(manager):
    # Since 11/12 (9d23fef) a file over the summary reader's 25 MB is refused at the upload itself, so no contract is
    # made whose summary could only fail afterwards (until then it was accepted and the summary answered 413).
    dashboard(manager)
    count = len(codes(manager))
    fill_upload(manager, 'HD-2026-413', 'Hợp đồng có file lớn', 'file-lon.pdf', summarize=False)
    warning = ' '.join(manager.locator('#upload-file-warning').all_inner_texts())
    check('2.5 (4b) form cảnh báo ngay khi chọn file trên 25 MB', '25 MB' in warning, warning)
    with manager.expect_response(lambda r: '/api/contracts/' in r.url and r.request.method == 'POST', timeout=120000) as info:
        submit(manager)
    text = upload_error(manager)
    shot(manager, '25_11_file_lon')
    dashboard(manager)
    check('2.5 (4b) file trên 25 MB bị từ chối khi tải lên, không tạo hợp đồng', info.value.status == 400 and '25 MB' in text
          and contract_id(manager, 'HD-2026-413') is None and len(codes(manager)) == count, f'HTTP {info.value.status} | {text}')


@scenario('2.4d Xóa khi đang chờ trích xuất')
def delete_while_extracting(page):
    dashboard(page)
    fill_upload(page, 'HD-2026-409', 'Hợp đồng đang trích xuất', 'hop-dong-tom-tat.docx', summarize=False)
    with page.expect_response(lambda r: '/api/contracts/' in r.url and r.request.method == 'POST', timeout=60000) as info:
        submit(page)
    page.goto(f"{BASE}/contracts/{contract_id(page, 'HD-2026-409')}/")
    page.click('#btn-delete-contract')
    with page.expect_response(lambda r: r.request.method == 'DELETE') as info:
        page.click('.ca-dialog .ca-btn.danger')
    page.wait_for_timeout(600)
    error = page.locator('.ca-error')
    message = error.inner_text() if error.count() and error.is_visible() else ''
    shot(page, '24_2_bi_chan')
    check('2.4 (4a) đang chờ trích xuất thì không cho xóa', info.value.status == 409 and 'đợi xong rồi xóa' in message,
          f'HTTP {info.value.status} | {message}')


@scenario('2.4 Xóa và hoàn tác')
def delete(page, cid):
    def open_dialog():
        page.goto(f'{BASE}/contracts/{cid}/')
        page.click('#btn-delete-contract')
        page.wait_for_selector('.ca-dialog[role="alertdialog"]')
    open_dialog()
    focused = page.evaluate('() => document.activeElement.textContent.trim()')
    check('2.4 hộp xác nhận chọn sẵn nút Hủy', focused == 'Hủy', focused)
    shot(page, '24_1_xac_nhan')
    page.keyboard.press('Escape')
    page.wait_for_timeout(400)
    check('2.4 (3a) Esc đóng hộp, không xóa', page.locator('.ca-dialog').count() == 0 and contract_id(page, 'HD-2026-099') == cid)
    open_dialog()
    with page.expect_response(lambda r: r.request.method == 'DELETE') as info:
        page.click('.ca-dialog .ca-btn.danger')
    status = info.value.status
    if status == 409:
        page.wait_for_timeout(700)
        message = page.inner_text('.ca-error')
        check('2.4 (4a) đang trích xuất thì không cho xóa', 'đợi xong rồi xóa' in message, message)
        shot(page, '24_2_bi_chan')
        deadline = time.time() + 240
        while status == 409 and time.time() < deadline:
            page.wait_for_timeout(15000)
            open_dialog()
            with page.expect_response(lambda r: r.request.method == 'DELETE') as info:
                page.click('.ca-dialog .ca-btn.danger')
            status = info.value.status
    check('2.4 xóa thành công', status == 200, f'HTTP {status}')
    if status != 200:
        return
    page.wait_for_selector('.ca-toast')
    page.wait_for_selector('.contract-card')
    toast = page.inner_text('.ca-toast').replace('\n', ' ')
    check('2.4 về danh sách, có thông báo Hoàn tác', 'HD-2026-099' in toast and 'Hoàn tác' in toast, toast)
    check('2.4 hợp đồng biến mất khỏi danh sách', not any('HD-2026-099' in c for c in codes(page)), codes(page))
    page.screenshot(path=str(OUT / '24_3_da_xoa.png'))
    page.click('.ca-toast-action')
    page.wait_for_function("() => /Đã khôi phục/.test((document.querySelector('.ca-toast') || {}).textContent || '')")
    page.locator('.contract-card', has_text='HD-2026-099').first.wait_for()
    check('2.4 (4b) Hoàn tác khôi phục hợp đồng', True, page.inner_text('.ca-toast').replace('\n', ' '))
    shot(page, '24_4_hoan_tac')
    open_dialog()
    with page.expect_response(lambda r: r.request.method == 'DELETE') as info:
        page.click('.ca-dialog .ca-btn.danger')
    check('2.4 xóa lần hai', info.value.status == 200, info.value.status)
    page.wait_for_selector('.contract-card')
    response = page.request.get(f'{BASE}/contracts/{cid}/')
    check('2.4 mở lại hợp đồng đã xóa trả 404', response.status == 404, response.status)


@scenario('2.4b Khôi phục khi mã đã bị dùng')
def restore(page, cid):
    dashboard(page)
    fill_upload(page, 'HD-2026-099', 'Hợp đồng dùng lại mã', 'hop-dong-tom-tat.docx', summarize=False)
    with page.expect_response(lambda r: '/api/contracts/' in r.url and r.request.method == 'POST', timeout=60000) as info:
        submit(page)
    check('2.4 dùng lại được mã của hợp đồng đã xóa', info.value.ok, info.value.status)
    dashboard(page)
    page.click('#btn-open-trash')
    row = page.locator('.ca-trash-row', has_text='HD-2026-099').first
    row.wait_for()
    purge = row.locator('.ca-purge')
    check('2.4 ô xác nhận xóa vĩnh viễn ẩn khi mở thùng rác', not purge.is_visible())
    row.locator('.ca-trash-actions button:has-text("Xóa vĩnh viễn")').click()
    check('2.4 bấm Xóa vĩnh viễn mới hiện ô xác nhận', purge.is_visible())
    purge.locator('input').fill('SAI-MA')
    purge.locator('button').click()
    page.wait_for_timeout(400)
    check('2.4 nhập sai mã thì không xóa vĩnh viễn', 'không khớp' in row.inner_text())
    row.locator('.ca-trash-actions button:has-text("Xóa vĩnh viễn")').click()
    check('2.4 bấm lại thì ô xác nhận ẩn đi', not purge.is_visible())
    code = row.locator('.ca-trash-info > input')
    check('2.4 (4c) yêu cầu mã mới', code.count() == 1 and code.first.input_value() == 'HD-2026-099-KP', f'gợi ý: {code.first.input_value() if code.count() else ""}')
    shot(page, '24_5_thung_rac')
    if code.count():
        code.first.fill('HD-2026-099-KP')
    row.locator('button:has-text("Khôi phục")').click()
    page.wait_for_function("() => /Đã khôi phục/.test((document.querySelector('.ca-toast') || {}).textContent || '')")
    check('2.4 (4c) khôi phục với mã mới', contract_id(page, 'HD-2026-099-KP') == cid, page.inner_text('.ca-toast').replace('\n', ' '))
    shot(page, '24_6_da_khoi_phuc')


def main():
    make_files()
    with sync_playwright() as p:
        browser = p.chromium.launch(channel='msedge', headless=True)
        print('Edge', browser.version, flush=True)
        manager, member, other = (session(browser, u) for u in ('ui_quanli', 'ui_thanhvien', 'ui_quanli_b'))
        dashboard(manager)
        fill_upload(manager, 'HD-2026-090', 'Hợp đồng lao động – Nguyễn Văn B', 'hop-dong-lao-dong.docx', '', '2026-03-01',
                    '2027-02-28', 'Lao động', summarize=False)
        with manager.expect_response(lambda r: '/api/contracts/' in r.url and r.request.method == 'POST', timeout=60000) as info:
            submit(manager)
        check('chuẩn bị: hợp đồng lao động HD-2026-090', info.value.ok, info.value.status)
        add(manager)
        cid = contract_id(manager, 'HD-2026-099')
        if cid:
            add_errors(manager)
            view(member, cid)
            staff_create(member)
            other_company(other, cid)
            background_summary(member, cid)
            edit(manager, cid)
            dashboard(manager)
            fill_upload(manager, 'HD-2026-100', 'Hợp đồng dịch vụ để tóm tắt', 'hop-dong-tom-tat.docx', '150000000', '2026-01-01',
                        '2026-12-31', 'Dịch vụ', summarize=False)
            with manager.expect_response(lambda r: '/api/contracts/' in r.url and r.request.method == 'POST', timeout=60000) as info:
                submit(manager)
            sid = contract_id(manager, 'HD-2026-100')
            check('2.5 chuẩn bị: hợp đồng không chọn tóm tắt ngay', bool(sid), info.value.status)
            summarize(member, sid)
            rerun(manager, sid)
            labour(member, contract_id(member, 'HD-2026-090'))
            delete(manager, cid)
            restore(manager, cid)
            too_large(manager)
            rate_limit(member, contract_id(member, 'HD-2026-090'))
        browser.close()
    passed = sum(r['ok'] for r in results)
    print(f'\nTỔNG {passed}/{len(results)} đạt')
    print('--- lỗi JS / HTTP >= 400 (gồm cả lỗi cố ý tạo ra)')
    for line in dict.fromkeys(problems):
        print(f'{problems.count(line)}x {line}')
    (HERE / 'results_v4.json').write_text(json.dumps({'results': results, 'problems': problems}, ensure_ascii=False, indent=1), encoding='utf-8')


main()
