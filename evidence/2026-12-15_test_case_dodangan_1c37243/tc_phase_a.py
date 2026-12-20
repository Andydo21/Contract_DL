"""Functional test cases that need no model: authentication, permissions and the CRUD cases the UI scripts do not cover.
Also creates the two contracts the UI scripts expect to find in company A (HD-2026-095, HD-2026-081)."""
import json
from playwright.sync_api import sync_playwright
from tc_common import (STAMP, BASE, HERE, USERS, body, contract_id, create_contract, csrf, login, post_form, post_json, record,
                       service_text)

with sync_playwright() as p:
    browser = p.chromium.launch(channel='msedge', headless=True)
    CODE = f'HD-TC-{STAMP[-6:]}'

    # ---------- Xác thực ----------
    page = login(browser, 'ui_quanli')
    record('TC-PQ-01', 'Đăng nhập đúng tài khoản và mật khẩu', '/login' not in page.url,
           'Vào trang Danh sách hợp đồng', page.url)
    page.context.close()

    page = login(browser, 'ui_quanli', 'sai-mat-khau-123')
    text = page.inner_text('body')
    record('TC-PQ-02', 'Đăng nhập sai mật khẩu', '/login' in page.url and 'không chính xác' in text,
           'Ở lại trang đăng nhập, báo "Tài khoản hoặc mật khẩu không chính xác"', f'{page.url} | {"không chính xác" in text}')
    page.context.close()

    page = login(browser, 'ui_tc_khoa')
    record('TC-PQ-03', 'Tài khoản bị khóa (is_active = False) không đăng nhập được', '/login' in page.url,
           'Ở lại trang đăng nhập, không tạo phiên', page.url)
    page.context.close()

    context = browser.new_context()
    anon = context.new_page()
    anon.goto(f'{BASE}/')
    r = context.request.get(f'{BASE}/api/contracts/')
    record('TC-PQ-04', 'Chưa đăng nhập: mở trang và gọi API', '/login' in anon.url and r.status in (401, 403),
           'Trang chuyển về /login/; API trả 401 hoặc 403', f'{anon.url} | API {r.status}')
    tok = context.request.post(f'{BASE}/api/token/', data=json.dumps(dict(username='ui_quanli', password=USERS['ui_quanli'])),
                               headers={'Content-Type': 'application/json'})
    bad = context.request.post(f'{BASE}/api/token/', data=json.dumps(dict(username='ui_quanli', password='sai')),
                               headers={'Content-Type': 'application/json'})
    record('TC-PQ-05', 'Lấy token API (đúng và sai mật khẩu)', tok.ok and 'token' in json.dumps(body(tok)) and bad.status == 401,
           'Đúng: 200 kèm access token; sai: 401, không có token', f'đúng {tok.status} {sorted(body(tok)) if tok.ok else body(tok)}, sai {bad.status} {body(bad)}')
    context.close()

    manager = login(browser, 'ui_quanli')
    manager.goto(f'{BASE}/logout/')
    manager.goto(f'{BASE}/')
    record('TC-PQ-06', 'Đăng xuất', '/login' in manager.url, 'Phiên bị hủy; mở lại trang chính thì về /login/', manager.url)
    manager.context.close()

    # ---------- Dữ liệu cho các ca sau + CRUD ----------
    manager = login(browser, 'ui_quanli')
    for code, title in (('HD-2026-095', 'Hợp đồng thuê văn phòng'), ('HD-2026-081', 'Hợp đồng mua bán thiết bị')):
        create_contract(manager, code, title, service_text(code))
    r = create_contract(manager, CODE, 'Hợp đồng tạo bằng nội dung dán vào', service_text(CODE))
    cid = contract_id(manager, CODE)
    versions = manager.request.get(f'{BASE}/api/contracts/{cid}/versions/').json()['versions'] if cid else []
    record('TC-HD-01', 'Thêm hợp đồng bằng nội dung dán vào (không có file)', r.ok and cid and len(versions) == 1,
           'Tạo hợp đồng Nháp, phiên bản 1; nội dung được lưu thành file .txt',
           f'HTTP {r.status} | phiên bản: {json.dumps(versions, ensure_ascii=False)[:160]}')

    r = create_contract(manager, 'X' * 51, 'Mã quá dài', service_text('X'))
    record('TC-HD-02', 'Mã hợp đồng dài 51 ký tự', r.status == 400, 'Báo lỗi 400, không tạo hợp đồng', f'{r.status} {body(r)}')
    r = create_contract(manager, 'HD-TC-02', '', service_text('HD-TC-02'))
    record('TC-HD-03', 'Thiếu tiêu đề', r.status == 400 and not contract_id(manager, 'HD-TC-02'), 'Báo lỗi 400, không tạo hợp đồng',
           f'{r.status} {body(r)}')
    r = create_contract(manager, 'HD-TC-03', 'Giá trị âm', service_text('HD-TC-03'), contract_value='-5')
    record('TC-HD-04', 'Giá trị hợp đồng âm', r.status == 400 and not contract_id(manager, 'HD-TC-03'), 'Báo lỗi 400, không tạo hợp đồng',
           f'{r.status} {body(r)}')

    r = post_form(manager, f'/api/contracts/{cid}/versions/', dict(change_summary='Tăng giá trị lên 180 triệu',
                                                                   raw_content=service_text(CODE, '180.000.000')))
    versions = manager.request.get(f'{BASE}/api/contracts/{cid}/versions/').json()['versions']
    history = manager.request.get(f'{BASE}/api/contracts/{cid}/history/').json()
    record('TC-HD-05', 'Cập nhật hợp đồng bằng phiên bản mới', r.ok and len(versions) == 2,
           'Tạo phiên bản 2 kèm mô tả thay đổi; lịch sử có dòng tải phiên bản mới',
           f'HTTP {r.status} | {len(versions)} phiên bản | lịch sử: {json.dumps(history, ensure_ascii=False)[:200]}')
    r = post_form(manager, f'/api/contracts/{cid}/versions/', dict(change_summary='rỗng'))
    record('TC-HD-06', 'Phiên bản mới không có file lẫn nội dung', r.status == 400, 'Báo lỗi 400, không tạo phiên bản',
           f'{r.status} {body(r)}')

    member = login(browser, 'ui_thanhvien')
    parties = [dict(party_name='Công ty TNHH Minh An', party_type='Bên A', tax_code='0101234567'),
               dict(party_name='Công ty CP Công nghệ Sao Việt', party_type='Bên B')]
    r = post_json(member, f'/api/contracts/{cid}/parties/', dict(parties=parties))
    back = member.request.get(f'{BASE}/api/contracts/{cid}/parties/').json()
    bad = post_json(member, f'/api/contracts/{cid}/parties/', dict(parties=[dict(party_name='X', party_type='Bên Z')]))
    record('TC-HD-07', 'Thành viên sửa các bên của hợp đồng', r.ok and len(back.get('parties', [])) == 2 and bad.status == 400,
           'Lưu được Bên A, Bên B; vai trò không hợp lệ bị từ chối 400',
           f'lưu {r.status}, đọc lại {len(back.get("parties", []))} bên, vai trò sai {bad.status}')
    r = post_json(member, f'/api/contracts/{cid}/tags/', dict(tag_ids='abc'))
    tags = member.request.get(f'{BASE}/api/contracts/{cid}/tags/')
    record('TC-HD-08', 'Gắn tag với dữ liệu sai kiểu', r.status == 400 and tags.ok, 'Báo lỗi 400; danh sách tag vẫn đọc được',
           f'{r.status} {body(r)} | GET tags {tags.status}')
    r = manager.request.get(f'{BASE}/api/contracts/{cid}/download-pdf/')
    r2 = member.request.get(f'{BASE}/api/contracts/{cid}/download-pdf/')
    member.goto(f'{BASE}/contracts/{cid}/')
    member.wait_for_selector('.doc-panel', state='attached')
    button = member.locator('a.doc-tool[download]').count()
    manager.goto(f'{BASE}/contracts/{cid}/')
    manager.wait_for_selector('.doc-panel', state='attached')
    record('TC-HD-09', 'Tải tệp hợp đồng về (chỉ quản lý)', r.ok and r.body()[:4] == b'%PDF' and r2.status == 403 and button == 0
           and manager.locator('a.doc-tool[download]').count() == 1,
           'Quản lý tải được PDF; thành viên không thấy nút Download PDF, gọi thẳng API nhận 403',
           f'quản lý {r.status} {r.headers.get("content-type")}; thành viên API {r2.status}, số nút {button}')

    # ---------- Phân quyền của thành viên (gọi thẳng API) ----------
    checks = [
        ('sửa thông tin', post_json(member, f'/api/contracts/{cid}/', dict(title='Thành viên sửa'), method='PATCH')),
        ('xóa', member.request.delete(f'{BASE}/api/contracts/{cid}/', headers={'X-CSRFToken': csrf(member)})),
        ('tải phiên bản mới', post_form(member, f'/api/contracts/{cid}/versions/', dict(raw_content='Điều 1. x'))),
        ('xem thùng rác', member.request.get(f'{BASE}/api/contracts/trash/')),
        ('khôi phục', post_json(member, f'/api/contracts/{cid}/restore/', {})),
        ('xóa vĩnh viễn', member.request.delete(f'{BASE}/api/contracts/{cid}/purge/', headers={'X-CSRFToken': csrf(member)})),
        ('tóm tắt lại (force)', post_json(member, f'/api/ai/contracts/{cid}/summarize/', dict(force=True))),
    ]
    still = manager.request.get(f'{BASE}/api/contracts/{cid}/').json()
    record('TC-PQ-07', 'Thành viên gọi thẳng API của quản lý', all(r.status == 403 for _, r in checks) and still.get('title') != 'Thành viên sửa',
           'Sửa, xóa, tải phiên bản mới, thùng rác, khôi phục, xóa vĩnh viễn, tóm tắt lại: đều 403; hợp đồng không đổi',
           ', '.join(f'{n} {r.status}' for n, r in checks))
    r = member.request.get(f'{BASE}/ai-extract/summary-lab/')
    r2 = manager.request.get(f'{BASE}/ai-extract/summary-lab/')
    record('TC-PQ-08', 'Trang Summary Lab chỉ cho quản trị viên', r.status == 403 and r2.status == 403,
           'Thành viên và quản lý thường nhận 403', f'thành viên {r.status}, quản lý {r2.status}')

    other = login(browser, 'ui_quanli_b')
    checks = [('xem', other.request.get(f'{BASE}/api/contracts/{cid}/')),
              ('xem bản tóm tắt', other.request.get(f'{BASE}/api/ai/contracts/{cid}/summary/')),
              ('xuất Word', other.request.get(f'{BASE}/api/ai/contracts/{cid}/summary/export/')),
              ('tóm tắt', post_json(other, f'/api/ai/contracts/{cid}/summarize/', {})),
              ('sửa', post_json(other, f'/api/contracts/{cid}/', dict(title='Công ty khác sửa'), method='PATCH')),
              ('xóa', other.request.delete(f'{BASE}/api/contracts/{cid}/', headers={'X-CSRFToken': csrf(other)}))]
    record('TC-PQ-09', 'Quản lý công ty khác truy cập hợp đồng', all(r.status in (403, 404) for _, r in checks),
           'Mọi thao tác trả 403 hoặc 404, không lộ dữ liệu', ', '.join(f'{n} {r.status}' for n, r in checks))
    browser.close()
