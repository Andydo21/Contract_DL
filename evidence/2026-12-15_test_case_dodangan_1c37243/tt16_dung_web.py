"""TC-TT-16 by hand (15/12/2026): the extracted text is saved while the model still runs, made certain by holding the
summary run. Steps:
 1. riskdl_ai paused (no extraction yet); the manager uploads a .docx with "summarize now" off;
 2. the member asks for the summary (POST /summarize/, served synchronously by riskdl_web);
 3. once the run is claimed and waiting for the model, riskdl_web is paused: the run is held mid-way;
 4. riskdl_ai is resumed and extracts the document; the database gets a COMPLETED extraction run;
 5. riskdl_web is resumed: the held run gets the model's answer and saves it.
Expected (TC-TT-16): the summary is read from the file, the label is "Đã có tóm tắt", not marked stale."""
import json
import subprocess
import threading
import time
from pathlib import Path

import docx
import requests
from playwright.sync_api import sync_playwright
from tc_common import BASE, HERE, STAMP, USERS, contract_id, post_form, login, service_text

results = []
def check(name, ok, detail=''):
    results.append(dict(name=name, ok=bool(ok), detail=str(detail)[:300]))
    print(('PASS ' if ok else 'FAIL ') + name + ' | ' + str(detail)[:250], flush=True)
def docker(action, name):
    r = subprocess.run(['docker', action, name], capture_output=True, text=True)
    print(f'{time.strftime("%H:%M:%S")} docker {action} {name}: {r.returncode} {r.stderr.strip()}', flush=True)
def state(name):
    return subprocess.run(['docker', 'inspect', '-f', '{{.State.Status}}', name], capture_output=True, text=True).stdout.strip()
def sql(q):
    return subprocess.run(['docker', 'exec', 'contract_postgres', 'psql', '-U', 'postgres', '-d', 'contract_db', '-tAc', q],
                          capture_output=True, text=True).stdout.strip()
def session_of(page):
    s = requests.Session()
    for c in page.context.cookies():
        s.cookies.set(c['name'], c['value'])
    s.headers.update({'X-CSRFToken': s.cookies.get('csrftoken'), 'Referer': BASE + '/'})
    return s

CODE = 'HD-2026-106'
path = HERE / 'hop-dong-tt16-tay.docx'
d = docx.Document()
for line in service_text(CODE).split('\n'):
    d.add_paragraph(line)
d.save(str(path))
answer = {}
try:
    with sync_playwright() as p:
        browser = p.chromium.launch(channel='msedge', headless=True)
        manager, member = login(browser, 'ui_quanli'), login(browser, 'ui_thanhvien')
        docker('pause', 'riskdl_ai')
        r = post_form(manager, '/api/contracts/', dict(contract_code=CODE, title='Hợp đồng kiểm tra trích xuất xen giữa (chạy tay)',
                                                       summarize='false', fields_checked='1'),
                      files={'file': (path.name, path.read_bytes(), 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')})
        check('chuẩn bị: tải lên ' + CODE, r.ok, r.status)
        cid = contract_id(manager, CODE)
        url = f'{BASE}/api/ai/contracts/{cid}/summary/'
        check('lúc bấm chưa có văn bản trích xuất', member.request.get(url).json()['has_text'] is False)
        ms = session_of(member)
        browser.close()
    def run():
        t = time.time()
        resp = ms.post(f'{BASE}/api/ai/contracts/{cid}/summarize/', json=dict(length='detailed', explain=False, force=False), timeout=900)
        answer.update(status=resp.status_code, body=resp.json() if resp.headers.get('content-type', '').startswith('application/json') else resp.text[:200], seconds=time.time() - t)
    thread = threading.Thread(target=run); thread.start()
    time.sleep(3)
    status = sql(f"select s.run_status from ai_extract_contractsummary s join contracts_contractversion v on v.id=s.version_id where v.contract_id={cid}")
    check('lượt tóm tắt đã chạy (running) trước khi giữ lại', status == 'running', status)
    docker('pause', 'riskdl_web')
    docker('unpause', 'riskdl_ai')
    t0 = time.time(); done = ''
    while time.time() - t0 < 420:
        done = sql(f"select r.status from ai_extract_layoutextractionrun r join contracts_contractversion v on v.id=r.version_id where v.contract_id={cid} order by r.id desc limit 1")
        if done in ('COMPLETED', 'FAILED'):
            break
        time.sleep(3)
    check('văn bản trích xuất được lưu khi lượt tóm tắt vẫn đang chạy', done == 'COMPLETED' and not answer and thread.is_alive(),
          f'trích xuất {done} sau {time.time() - t0:.0f}s; lượt tóm tắt chưa trả lời: {not answer}')
finally:
    for name in ('riskdl_web', 'riskdl_ai'):
        if state(name) == 'paused':
            docker('unpause', name)
thread.join(900)
check('lượt tóm tắt bị giữ trả về bình thường sau khi chạy tiếp', answer.get('status') == 200, {k: answer.get(k) for k in ('status', 'seconds')})
with sync_playwright() as p:
    browser = p.chromium.launch(channel='msedge', headless=True)
    member = login(browser, 'ui_thanhvien')
    saved = member.request.get(url).json()
    res = saved.get('result') or {}
    check('bản tóm tắt đọc từ file, mô hình thật', res.get('origin') == 'file' and not res.get('cached'), f"nguồn={res.get('origin')}, cached={res.get('cached')}")
    check('nhãn Đã có tóm tắt, không bị coi là cũ', saved.get('summary') and saved['has_text'] and not saved['stale'],
          f"has_text={saved['has_text']}, stale={saved['stale']}, run_status={saved.get('run_status')}")
    member.goto(f'{BASE}/contracts/{cid}/')
    member.wait_for_selector('#summary-tab .sp-body .sp-text', timeout=60000)
    pill = member.locator('#summary-tab .sp-pill').first.inner_text().strip()
    meta = ' '.join(member.locator('#summary-tab .sp-meta').all_inner_texts())
    check('trang hiện nhãn Đã có tóm tắt, mô hình chạy thật (không từ bộ nhớ đệm)', pill == 'Đã có tóm tắt' and 'bộ nhớ đệm' not in meta, f'{pill} | {meta}')
    (HERE / 'shots_v4' / 'tt16_tay').mkdir(parents=True, exist_ok=True)
    member.locator('#summary-tab').screenshot(path=str(HERE / 'shots_v4' / 'tt16_tay' / 'ket_qua_dung_web.png'))
    browser.close()
print(f"\nTỔNG TT-16 chạy tay (giữ lượt tóm tắt) {sum(r['ok'] for r in results)}/{len(results)} đạt")
(HERE / 'results_tt16_dung_web.json').write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding='utf-8')
