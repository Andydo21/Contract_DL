"""Before the UI scripts: the new UI Test company A holds only HD-2026-095 and HD-2026-081, as in the 04/12 and 08/12 runs."""
from playwright.sync_api import sync_playwright
from tc_common import contract_id, create_contract, login, service_text

with sync_playwright() as p:
    browser = p.chromium.launch(channel='msedge', headless=True)
    manager = login(browser, 'ui_quanli')
    for code, title in (('HD-2026-095', 'Hợp đồng thuê văn phòng'), ('HD-2026-081', 'Hợp đồng mua bán thiết bị')):
        r = create_contract(manager, code, title, service_text(code))
        print(code, r.status, contract_id(manager, code))
    print('số hợp đồng:', len(manager.request.get('http://127.0.0.1:8000/api/contracts/').json()))
    browser.close()
