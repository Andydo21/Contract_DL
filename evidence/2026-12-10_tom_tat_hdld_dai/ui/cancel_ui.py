# python cancel_ui.py CONTRACT_ID OUTDIR [vi|en]   (env UI_PW: password of ui_quanli)
# Opens the contract, starts "Tóm tắt lại", clicks "Hủy tóm tắt" after a few seconds and checks the panel state.
import os
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright

sys.stdout.reconfigure(encoding='utf-8')
B = 'http://127.0.0.1:8000'
cid, out = sys.argv[1], Path(sys.argv[2])
lang = sys.argv[3] if len(sys.argv) > 3 else 'vi'
out.mkdir(parents=True, exist_ok=True)
with sync_playwright() as p:
    b = p.chromium.launch(channel='msedge', headless=True)
    pg = b.new_page(viewport={'width': 1440, 'height': 1000})
    errs = []
    pg.on('pageerror', lambda e: errs.append(str(e)))
    pg.goto(B + '/login/')
    pg.evaluate(f"localStorage.setItem('cg-lang', '{lang}')")
    pg.reload()
    pg.fill('#username', 'ui_quanli'); pg.fill('#password', os.environ['UI_PW']); pg.click('.btn-submit')
    pg.wait_for_load_state('networkidle')
    pg.goto(f'{B}/contracts/{cid}/'); pg.wait_for_selector('.summary-panel .sp-head', timeout=20000); pg.wait_for_timeout(1500)
    panel = pg.locator('#detail-summary-panel')
    print('before:', panel.locator('.sp-pill').inner_text())
    if not panel.locator('.sp-cancel').count():  # nothing in progress yet: start a run from the page
        panel.locator('.sp-run').click()
        if panel.locator('.sp-confirm-yes').count():
            panel.locator('.sp-confirm-yes').click()
    pg.wait_for_selector('#detail-summary-panel .sp-cancel', timeout=10000)
    pg.wait_for_timeout(4000)
    print('running:', panel.locator('.sp-pill').inner_text(), '| cancel button:', panel.locator('.sp-cancel').inner_text().strip())
    pg.screenshot(path=str(out / f'1_dang_tom_tat_{lang}.png'))
    panel.locator('.sp-cancel').click()
    pg.wait_for_selector('#detail-summary-panel .sp-cancel', state='detached', timeout=15000)
    pg.wait_for_timeout(1500)
    print('after cancel:', panel.locator('.sp-pill').inner_text())
    print('note:', ' | '.join(panel.locator('.sp-note').all_inner_texts()))
    print('run button enabled:', panel.locator('.sp-run').is_enabled() if panel.locator('.sp-run').count() else 'none')
    pg.screenshot(path=str(out / f'2_da_huy_{lang}.png'))
    status = pg.evaluate(f"fetch('/api/ai/contracts/{cid}/summary/').then(r => r.json()).then(d => d.status)")
    print('server status:', status)
    print('errors:', errs)
    b.close()
