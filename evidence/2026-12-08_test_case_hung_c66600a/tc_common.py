"""Shared helpers for the functional test cases of Hùng's part (CRUD, summary, auth/permissions), run 08/12/2026 (rerun on c66600a)."""
import json
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8')
HERE = Path(__file__).resolve().parent
BASE = 'http://127.0.0.1:8000'
USERS = json.loads((HERE / 'seed.json').read_text(encoding='utf-8'))['users']
STAMP = time.strftime('%Y%m%d%H%M%S')
RESULTS = HERE / 'results_tc.json'


def load():
    return json.loads(RESULTS.read_text(encoding='utf-8')) if RESULTS.exists() else {}


def record(tc, name, ok, expected, actual):
    data = load()
    data[tc] = dict(name=name, ok=bool(ok), expected=expected, actual=str(actual)[:400], at=time.strftime('%d/%m/%Y %H:%M'))
    RESULTS.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
    print(('PASS ' if ok else 'FAIL ') + tc + ' ' + name + ' | ' + str(actual)[:200], flush=True)


def login(browser, username, password=None):
    context = browser.new_context(locale='vi-VN', accept_downloads=True)
    page = context.new_page()
    page.goto(f'{BASE}/login/')
    page.fill('#username', username)
    page.fill('#password', password if password is not None else USERS[username])
    page.click('.btn-submit')
    page.wait_for_load_state('networkidle')
    return page


def csrf(page):
    return next(c['value'] for c in page.context.cookies() if c['name'] == 'csrftoken')


def post_json(page, path, data, method='POST'):
    return page.request.fetch(BASE + path, method=method, data=json.dumps(data),
                              headers={'Content-Type': 'application/json', 'X-CSRFToken': csrf(page)})


def post_form(page, path, form=None, files=None):
    multipart = dict(form or {})
    for key, (name, content, mime) in (files or {}).items():
        multipart[key] = dict(name=name, mimeType=mime, buffer=content)
    return page.request.post(BASE + path, multipart=multipart, headers={'X-CSRFToken': csrf(page)})


def create_contract(page, code, title, text, summarize='false', **extra):
    form = dict(contract_code=code, title=title, raw_content=text, summarize=summarize, **extra)
    return post_form(page, '/api/contracts/', form)


def contract_id(page, code):
    rows = page.request.get(f'{BASE}/api/contracts/').json()
    return next((c['id'] for c in rows if c['contract_code'] == code), None)


def body(response):
    try:
        return response.json()
    except Exception:
        return response.text()[:300]


def service_text(code, value='150.000.000'):
    return '\n'.join(['CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM', 'HỢP ĐỒNG CUNG CẤP DỊCH VỤ', f'Số: {code}', f'Mã tra cứu: {STAMP}',
                      'Bên A (bên sử dụng dịch vụ): Công ty TNHH Minh An, đại diện: Ông Trần Văn Minh.',
                      'Bên B (bên cung cấp dịch vụ): Công ty Cổ phần Công nghệ Sao Việt, đại diện: Bà Lê Thu Hà.',
                      'Điều 1. Đối tượng hợp đồng', 'Bên B cung cấp dịch vụ bảo trì hệ thống phần mềm cho Bên A.',
                      'Điều 2. Giá trị hợp đồng', f'Tổng giá trị hợp đồng là {value} đồng (đã gồm thuế GTGT).',
                      'Điều 3. Thời hạn', 'Hợp đồng có hiệu lực từ ngày 01/01/2026 đến hết ngày 31/12/2026.',
                      'Điều 4. Thanh toán', 'Bên A thanh toán theo quý, trong vòng 15 ngày kể từ ngày nhận hóa đơn.',
                      'Điều 5. Phạt vi phạm', 'Bên vi phạm nghĩa vụ chịu phạt 8% giá trị phần nghĩa vụ bị vi phạm.',
                      'Điều 6. Bất khả kháng và giải quyết tranh chấp',
                      'Tranh chấp được giải quyết bằng thương lượng; không thành thì đưa ra Tòa án nhân dân có thẩm quyền.'])
