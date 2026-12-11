# python ui_check_summary.py OUTDIR CONTRACT_ID:labour|other ...   (env UI_PW: password of ui_quanli)
# For each contract: open its Tóm tắt tab, run "Tóm tắt lại", read the seconds counter while it runs, wait for the
# result, check the fields shown for its contract type, download the Word file and check it too. Prints one line per
# check and a total.
import io
import os
import re
import sys
import time
from pathlib import Path

from docx import Document
from playwright.sync_api import sync_playwright

sys.stdout.reconfigure(encoding='utf-8')
B = 'http://127.0.0.1:8000'
out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)
targets = [arg.split(':') for arg in sys.argv[2:]]
results = []


def check(name, ok, got=''):
    results.append(ok)
    print(('✓' if ok else '✗'), name, ('' if ok else f'— nhận: {got!r}'), flush=True)


with sync_playwright() as p:
    browser = p.chromium.launch(channel='msedge', headless=True)
    page = browser.new_page(viewport={'width': 1440, 'height': 1000}, accept_downloads=True)
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))
    page.goto(B + '/login/')
    page.evaluate("localStorage.setItem('cg-lang', 'vi')")
    page.reload()
    page.fill('#username', 'ui_quanli')
    page.fill('#password', os.environ['UI_PW'])
    page.click('.btn-submit')
    page.wait_for_load_state('networkidle')
    for cid, kind in targets:
        print(f'--- hợp đồng {cid} ({kind})', flush=True)
        page.goto(f'{B}/contracts/{cid}/')
        page.wait_for_selector('.summary-panel .sp-head', timeout=20000)
        page.wait_for_timeout(1500)
        panel = page.locator('#detail-summary-panel')
        panel.locator('.sp-run').click()
        if panel.locator('.sp-confirm-yes').count():
            panel.locator('.sp-confirm-yes').click()
        started = time.monotonic()
        page.wait_for_selector('#detail-summary-panel .sp-cancel', timeout=15000)
        page.wait_for_timeout(6000)
        pill = panel.locator('.sp-pill').inner_text()
        check('đang chạy: nhãn đếm giây và nút Hủy tóm tắt', bool(re.search(r'Đang tóm tắt… \d+s', pill))
              and panel.locator('.sp-cancel').is_visible(), pill)
        page.screenshot(path=str(out / f'{cid}_1_dang_chay.png'))
        page.wait_for_selector('#detail-summary-panel .sp-cancel', state='detached', timeout=400000)
        page.wait_for_timeout(1500)
        seconds = round(time.monotonic() - started, 1)
        pill = panel.locator('.sp-pill').inner_text()
        check(f'xong sau {seconds} s: nhãn Đã có tóm tắt', 'Đã có tóm tắt' in pill or 'Đã tóm tắt' in pill, pill)
        text = panel.locator('.sp-text').first.inner_text()
        lines = text.splitlines()
        parties = [line for line in lines if line.strip().startswith('• Bên') and '–' in line[:40]]
        if kind == 'labour':
            check('lao động: không có dòng Giá trị hợp đồng', not any(line.startswith('Giá trị') for line in lines),
                  [line for line in lines if line.startswith('Giá trị')])
            check('lao động: có Lương, Công việc, Bảo hiểm',
                  all(any(line.startswith(k) for line in lines) for k in ('Lương', 'Công việc', 'Bảo hiểm')), lines[:12])
            check('lao động: đúng 2 bên, mỗi bên một lần', len(parties) == 2, parties)
        else:
            check('hợp đồng khác: không có Lương, Công việc, Bảo hiểm',
                  not any(line.startswith(('Lương', 'Công việc', 'Bảo hiểm')) for line in lines), lines[:12])
            check('hợp đồng khác: có Giá trị hợp đồng', any(line.startswith('Giá trị') for line in lines), lines[:12])
        raw_labels = [li for li in panel.locator('details.sp-more li').all_inner_texts()
                      if re.match(r'(risks|payment|penalties|termination|obligations|benefits|value)\b', li)]
        check('danh sách giá trị bị loại dùng nhãn tiếng Việt', not raw_labels, raw_labels)
        page.screenshot(path=str(out / f'{cid}_2_ket_qua.png'), full_page=True)
        with page.expect_download(timeout=60000) as wait:
            panel.get_by_text('Tải Word').click()
        download = wait.value
        path = out / f'{cid}_{download.suggested_filename}'
        download.save_as(path)
        word = '\n'.join(par.text for par in Document(io.BytesIO(path.read_bytes())).paragraphs)
        if kind == 'labour':
            check('file Word: không có Giá trị hợp đồng', 'Giá trị hợp đồng' not in word and 'Giá trị:' not in word)
        check('file Word: có nội dung tóm tắt', len(word) > 500, len(word))
    check('không có lỗi JavaScript', not errors, errors)
    browser.close()
print(f'TỔNG {sum(results)}/{len(results)}')
