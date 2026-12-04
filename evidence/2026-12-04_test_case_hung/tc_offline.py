"""TC-TT-12 part 1: summarize while the model is offline -> failed run with a preview. Part 2 (worker finishes it) is in tc_online.py."""
import json
from playwright.sync_api import sync_playwright
from tc_common import BASE, HERE, body, contract_id, create_contract, login, post_json, record, service_text

with sync_playwright() as p:
    browser = p.chromium.launch(channel='msedge', headless=True)
    manager = login(browser, 'ui_quanli')
    r = create_contract(manager, 'HD-TC-OFF', 'Hợp đồng tóm tắt khi mô hình tắt', service_text('HD-TC-OFF', '96.000.000'))
    cid = contract_id(manager, 'HD-TC-OFF')
    member = login(browser, 'ui_thanhvien')
    r = post_json(member, f'/api/ai/contracts/{cid}/summarize/', dict(perspective='general', length='detailed'))
    state = member.request.get(f'{BASE}/api/ai/contracts/{cid}/summary/').json()
    status = state.get('status') or {}
    member.goto(f'{BASE}/contracts/{cid}/')
    member.wait_for_selector('#summary-tab .sp-pill')
    member.wait_for_timeout(2500)
    member.screenshot(path=str(HERE / 'tt12_offline.png'), full_page=True)
    tab = member.inner_text('#summary-tab')
    ok = (not r.ok) and status.get('state') == 'failed' and bool(state.get('preliminary')) and not state.get('summary')
    record('TC-TT-12a', 'Mô hình tắt: báo lỗi, lưu bản xem trước, không lưu bản tóm tắt', ok,
           'Báo lỗi; trạng thái lỗi; có bản xem trước (giá trị, các bên, ngày); chưa có bản tóm tắt',
           f'HTTP {r.status} {json.dumps(body(r), ensure_ascii=False)[:120]} | state={status.get("state")} | '
           f'xem trước có 96.000.000: {"96.000.000" in (state.get("preliminary") or "")} | tab: {tab[:160]!r}')
    (HERE / 'offline_cid.txt').write_text(str(cid))
    browser.close()
