"""Checks for what the 03/12 fixes touch, against the running Docker app (model offline)."""
import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.stdout.reconfigure(encoding='utf-8')
HERE = Path(__file__).resolve().parent
BASE = 'http://127.0.0.1:8000'
USERS = json.loads((HERE / 'seed.json').read_text(encoding='utf-8'))['users']
results = []


def check(name, ok, detail=''):
    results.append(dict(name=name, ok=bool(ok), detail=str(detail)[:300]))
    print(('PASS ' if ok else 'FAIL ') + name + (f' | {str(detail)[:240]}' if detail != '' else ''), flush=True)


def login(browser, username):
    context = browser.new_context(locale='vi-VN')
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)[:200]))
    page.goto(f'{BASE}/login/')
    page.fill('#username', username)
    page.fill('#password', USERS[username])
    page.click('.btn-submit')
    page.wait_for_url(lambda url: '/login' not in url)
    return page, errors


def csrf(page):
    return next(c['value'] for c in page.context.cookies() if c['name'] == 'csrftoken')


with sync_playwright() as p:
    browser = p.chromium.launch(channel='msedge', headless=True)
    manager, js_errors = login(browser, 'ui_quanli')
    api = manager.request
    contracts = api.get(f'{BASE}/api/contracts/').json()
    ids = {c['contract_code']: c['id'] for c in contracts}
    check('danh sách hợp đồng của công ty thử', len(ids) >= 1, sorted(ids))
    cid = ids.get('HD-2026-090')

    # Summary Lab page: managers are refused cleanly (was a 500 after the merge)
    r = api.get(f'{BASE}/ai-extract/summary-lab/')
    check('Summary Lab: quản lý thường nhận 403 (không phải 500)', r.status == 403, r.status)

    # Bulk summary job: starts and runs the new summary service (was an ImportError after the merge)
    r = api.post(f'{BASE}/api/ai/bulk/', data=json.dumps(dict(contract_ids=[cid], mode='summary')),
                 headers={'Content-Type': 'application/json', 'X-CSRFToken': csrf(manager)})
    check('job tóm tắt hàng loạt: tạo được job', r.ok, f'{r.status} {r.text()[:160]}')
    job = r.json() if r.ok else {}
    final = {}
    for _ in range(60):
        final = api.get(f"{BASE}/api/ai/bulk/{(job.get('job') or job).get('id')}/").json(); final = final.get('job', final)
        if final.get('status') in ('complete', 'failed', 'partial', 'completed', 'done'):
            break
        time.sleep(2)
    item_errors = ' '.join(str(i.get('error') or '') for i in final.get('items', []))
    check('job tóm tắt hàng loạt: chạy xong, không lỗi import', final.get('status') and 'SummarizeService' not in item_errors
          and 'ImportError' not in item_errors and 'cannot import' not in item_errors, f"{final.get('status')} | {item_errors[:200]}")
    check('job tóm tắt hàng loạt: lỗi (nếu có) là do mô hình tắt', not item_errors or 'chưa kết nối' in item_errors
          or 'model' in item_errors.lower() or 'Kaggle' in item_errors, item_errors[:200])

    # Other summary endpoints answer
    for path, want in ((f'/api/ai/summaries/overview/', 200), (f'/api/ai/contracts/{cid}/summary/', 200),
                       (f'/api/ai/contracts/{cid}/summary/sections/', 200), (f'/api/ai/contracts/{cid}/summary/suggest/', 200),
                       (f'/api/ai/contracts/{cid}/summary/export/', 200), (f'/api/ai/summary-lab/health/', 200),
                       (f'/api/contracts/{cid}/history/', 200), (f'/api/contracts/trash/', 200)):
        r = api.get(BASE + path)
        check(f'GET {path} → {want}', r.status == want, f'{r.status} {r.headers.get("content-type")}')
    health = api.get(f'{BASE}/api/ai/summary-lab/health/').json()
    check('health không lộ địa chỉ server mô hình cho quản lý', 'llm_url' not in health, sorted(health))
    overview = api.get(f'{BASE}/api/ai/summaries/overview/').json()
    check('tổng quan có nhãn cho hợp đồng', str(cid) in {str(k) for k in overview.get('contracts', {})}, list(overview.get('contracts', {}))[:5])

    # Pages render without JS errors
    for path in ('/', f'/contracts/{cid}/'):
        manager.goto(BASE + path)
        manager.wait_for_timeout(2500)
    check('dashboard và trang chi tiết không có lỗi JS', not js_errors, js_errors)
    browser.close()

print(f"\nTỔNG {sum(r['ok'] for r in results)}/{len(results)} đạt")
(HERE / 'extra_results.json').write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding='utf-8')
