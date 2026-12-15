"""Functional test cases with the real model (Qwen3-8B-AWQ on Kaggle) not covered by the UI scripts:
the worker finishing the run that failed offline, version comparison, glossary, quick summary on the upload form,
text over the size limit, the summary label on the contract list."""
import json
import time
from playwright.sync_api import sync_playwright
from tc_common import (BASE, HERE, STAMP, body, contract_id, create_contract, login, post_json, record, service_text)

with sync_playwright() as p:
    browser = p.chromium.launch(channel='msedge', headless=True)
    member = login(browser, 'ui_thanhvien')
    manager = login(browser, 'ui_quanli')

    # TC-TT-12b: nobody clicks again; the summary-worker finishes the run that failed while the model was down.
    cid = int((HERE / 'offline_cid.txt').read_text())
    start, state = time.time(), {}
    while time.time() - start < 420:
        state = member.request.get(f'{BASE}/api/ai/contracts/{cid}/summary/').json()
        if state.get('summary'):
            break
        time.sleep(10)
    record('TC-TT-12b', 'Mô hình bật lại: worker tự chạy lại bản bị lỗi', bool(state.get('summary')) and 'Qwen' in (state.get('model_id') or ''),
           'Không cần bấm lại; trong vài phút bản tóm tắt chuyển sang Đã có tóm tắt, đúng giá trị 96.000.000',
           f'{time.time() - start:.0f}s | model={state.get("model_id")} | có 96.000.000: {"96.000.000" in (state.get("summary") or "")}')

    # TC-TT-08: compare two versions (the second raises the value and moves the end date).
    code = f'HD-SS-{STAMP[-6:]}'
    create_contract(manager, code, 'Hợp đồng so sánh phiên bản', service_text(code, '150.000.000'))
    sid = contract_id(manager, code)
    from tc_common import post_form
    new_text = service_text(code, '180.000.000').replace('31/12/2026', '30/06/2027')
    post_form(manager, f'/api/contracts/{sid}/versions/', dict(change_summary='Tăng giá trị, gia hạn', raw_content=new_text))
    r = member.request.get(f'{BASE}/api/ai/contracts/{sid}/summary/changes/', timeout=300000)
    data = body(r)
    text = json.dumps(data, ensure_ascii=False)
    record('TC-TT-08', 'So sánh hai phiên bản', r.ok and data.get('previous_number') == 1 and '180.000.000' in text and '2027' in text,
           'Chỉ nêu phần thay đổi: giá trị 150.000.000 → 180.000.000, ngày kết thúc 31/12/2026 → 30/06/2027',
           f'HTTP {r.status} | {text[:260]}')

    # TC-TT-05: glossary on demand (rendered from the stored analysis, no new model call).
    r = post_json(member, f'/api/ai/contracts/{sid}/summarize/', dict(perspective='general', length='detailed'))
    plain = body(r).get('summary', '') if r.ok else ''
    r2 = post_json(member, f'/api/ai/contracts/{sid}/summarize/', dict(perspective='general', length='detailed', explain_terms=True))
    glossed = body(r2).get('summary', '') if r2.ok else ''
    record('TC-TT-05', 'Bật giải thích thuật ngữ', r.ok and r2.ok and len(glossed) > len(plain) and ('thuật ngữ' in glossed.lower() or 'nghĩa là' in glossed.lower()),
           'Bản tóm tắt có thêm phần giải thích thuật ngữ (ví dụ phạt vi phạm, bất khả kháng); không bật thì không có',
           f'không bật {len(plain)} ký tự, bật {len(glossed)} ký tự | {glossed[-220:]!r}')

    # TC-TT-06: quick summary on the upload form, before anything is saved.
    before = len(manager.request.get(f'{BASE}/api/contracts/').json())
    r = post_json(manager, '/api/ai/summary-lab/text/', dict(text=service_text('HD-NHAP-01', '75.000.000')), )
    after = len(manager.request.get(f'{BASE}/api/contracts/').json())
    record('TC-TT-06', 'Tóm tắt nhanh trên form tải lên (chưa lưu)', r.ok and '75.000.000' in json.dumps(body(r), ensure_ascii=False) and before == after,
           'Trả bản tóm tắt có giá trị 75.000.000; không tạo hợp đồng nào', f'HTTP {r.status} | số hợp đồng {before} → {after}')

    # TC-TT-10: text longer than 500.000 characters.
    r = post_json(manager, '/api/ai/summary-lab/text/', dict(text='Điều 1. ' + 'a' * 500_001))
    record('TC-TT-10', 'Văn bản dài quá 500.000 ký tự', r.status == 413, 'Báo lỗi 413 "Văn bản dài quá 500.000 ký tự", không gọi mô hình',
           f'{r.status} {body(r)}')

    # TC-TT-11: the label on the contract list.
    overview = member.request.get(f'{BASE}/api/ai/summaries/overview/').json()
    label = (overview.get('contracts') or {}).get(str(cid)) or (overview.get('contracts') or {}).get(cid)
    member.goto(f'{BASE}/')
    member.locator('.contract-card', has_text='HD-TC-OFF').first.wait_for()
    card = member.locator('.contract-card', has_text='HD-TC-OFF').first.inner_text()
    record('TC-TT-11', 'Nhãn tóm tắt trên danh sách hợp đồng', bool(label) and 'tóm tắt' in card.lower(),
           'Thẻ hợp đồng hiện trạng thái tóm tắt (Đã tóm tắt)', f'{json.dumps(label, ensure_ascii=False)[:120]} | thẻ: {card.replace(chr(10), " · ")[:160]}')
    browser.close()
