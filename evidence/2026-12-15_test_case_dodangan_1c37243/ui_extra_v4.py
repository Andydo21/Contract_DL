"""Deterministic checks: the extraction container is paused while the summary starts (bug 1) and while a contract
waits in the queue (4a). It is always resumed, whatever happens."""
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
source = (HERE / 'ui_e2e_v4.py').read_text(encoding='utf-8').split('\ndef main():')[0]
exec(compile(source, str(HERE / 'ui_e2e_v4.py'), 'exec'), globals())
OUT = HERE / 'shots_v4' / 'bo_sung'
OUT.mkdir(parents=True, exist_ok=True)


def docker(action):
    done = subprocess.run(['docker', action, 'riskdl_ai'], capture_output=True, text=True)
    print(f'docker {action} riskdl_ai: {done.returncode} {done.stderr.strip()}', flush=True)


def upload(page, code, title):
    dashboard(page)
    fill_upload(page, code, title, 'hop-dong-tom-tat.docx', '150000000', '2026-01-01', '2026-12-31', 'Dịch vụ', summarize=False)
    with page.expect_response(lambda r: '/api/contracts/' in r.url and r.request.method == 'POST', timeout=60000) as info:
        submit(page)
    check(f'chuẩn bị: tải lên {code}', info.value.ok, info.value.status)
    return contract_id(page, code)


@scenario('2.5f Lỗi 1: text trích xuất đến giữa lúc model đang chạy')
def race(manager, member):
    docker('pause')
    try:
        cid = upload(manager, 'HD-2026-103', 'Hợp đồng kiểm tra trích xuất xen giữa')
        url = f'{BASE}/api/ai/contracts/{cid}/summary/'
        member.goto(f'{BASE}/contracts/{cid}/')
        member.wait_for_selector('#summary-tab .sp-run:not([disabled])')
        member.locator('#summary-tab .sp-options select').nth(0).select_option('short')
        member.check('#summary-tab .sp-check input')
        member.wait_for_timeout(500)
        check('lỗi 1: lúc bấm chưa có text trong DB', member.request.get(url).json()['has_text'] is False)
        member.click('#summary-tab .sp-run')
        member.wait_for_timeout(2000)
        check('lỗi 1: model đang chạy', 'Đang' in pill(member), pill(member))
    finally:
        docker('unpause')
    arrived = None
    start = time.time()
    while time.time() - start < 60:
        if member.request.get(url).json()['has_text']:
            arrived = pill(member)
            break
        member.wait_for_timeout(500)
    check('lỗi 1: text được lưu khi model vẫn đang chạy', arrived is not None and 'Đang' in arrived,
          f'sau {time.time() - start:.1f}s, nhãn lúc đó: {arrived}')
    done, _ = wait_summary(member, 90)
    meta = member.locator('#summary-tab .sp-meta').all_inner_texts()
    saved = member.request.get(url).json()
    check('lỗi 1: bản tóm tắt đọc từ file, model thật', (saved['result'] or {}).get('origin') == 'file' and not any(w in ' '.join(meta) for w in ('cache', 'bộ nhớ đệm')),
          f"nguồn={(saved['result'] or {}).get('origin')}, {meta}")
    check('lỗi 1: nhãn Đã có tóm tắt, không phải Text đã đổi', done and saved['has_text'] and not saved['stale'],
          f"nhãn={pill(member)}, has_text={saved['has_text']}, stale={saved['stale']}")
    member.locator('#summary-tab').screenshot(path=str(OUT / '25_loi1_ket_qua.png'))
    with member.expect_download(timeout=60000) as info:
        member.click('#summary-tab button:has-text("Tải Word")')
    check('lỗi 1: thành viên tải được Word của bản đang xem', info.value.suggested_filename == 'tom-tat-HD-2026-103-v1.docx',
          info.value.suggested_filename)
    info.value.save_as(str(OUT / info.value.suggested_filename))
    before = member.request.get(url).json()['summary']
    # A manager's re-run now reads the stored text; the replaced text is kept when the new one differs.
    manager.goto(f'{BASE}/contracts/{cid}/')
    manager.wait_for_selector('#summary-tab .sp-run:not([disabled])')
    manager.click('#summary-tab .sp-run')
    manager.click('#summary-tab .sp-confirm-yes')
    manager.wait_for_timeout(2500)
    done, _ = wait_summary(manager, 120)
    after = manager.request.get(url).json()
    changed = after['summary'] != before
    previous = (after['result'] or {}).get('previous')
    manager.reload()
    manager.wait_for_selector('#summary-tab .sp-body .sp-text')
    manager.wait_for_timeout(800)
    shown = manager.locator('#summary-tab .sp-previous').count()
    check('2.5 (3a) bản trước được giữ khi nội dung mới khác bản cũ', done and bool(previous) == changed == bool(shown),
          f"nội dung khác nhau={changed}, có bản trước={bool(previous)}, hiện trên trang={shown}, nguồn mới={(after['result'] or {}).get('origin')}")
    manager.locator('#summary-tab').screenshot(path=str(OUT / '25_chay_lai.png'))


@scenario('2.4d Xóa khi đang chờ trích xuất')
def delete_waiting(page):
    docker('pause')
    try:
        cid = upload(page, 'HD-2026-411', 'Hợp đồng đang chờ trích xuất')
        page.goto(f'{BASE}/contracts/{cid}/')
        page.click('#btn-delete-contract')
        with page.expect_response(lambda r: r.request.method == 'DELETE') as info:
            page.click('.ca-dialog .ca-btn.danger')
        page.wait_for_timeout(700)
        error = page.locator('.ca-error')
        message = error.inner_text() if error.count() and error.is_visible() else ''
        shot(page, '24_2_bi_chan')
        check('2.4 (4a) đang chờ trích xuất thì không cho xóa', info.value.status == 409 and 'đợi xong rồi xóa' in message,
              f'HTTP {info.value.status} | {message}')
        check('2.4 (4a) hợp đồng vẫn còn', contract_id(page, 'HD-2026-411') == cid)
    finally:
        docker('unpause')


@scenario('2.5g Hợp đồng lao động, đổi độ dài')
def labour_general(page):
    cid = contract_id(page, 'HD-2026-090')
    page.goto(f'{BASE}/contracts/{cid}/')
    page.wait_for_selector('#summary-tab .sp-body .sp-text')
    for view, length in (('chung', 'short'), ('chung', 'one_sentence')):
        selects = page.locator('#summary-tab .sp-options select')
        with page.expect_response(lambda r: r.url.endswith('/summarize/'), timeout=60000) as info:
            selects.nth(0).select_option(length)
        page.wait_for_function("() => document.querySelector('#summary-tab .sp-pill').textContent === 'Đã có tóm tắt'")
        page.wait_for_timeout(600)
        labels = page.locator('#summary-tab .sp-text .sp-cite').all_inner_texts()
        print(f'{view}/{length}: HTTP {info.value.status}, trích dẫn {labels}', flush=True)
        page.locator('#summary-tab').screenshot(path=str(OUT / f'25_lao_dong_{view}_{length}.png'))
        if length == 'short':
            check('2.5 lao động, bản ngắn: có trích dẫn bấm được', info.value.ok and bool(labels), labels)
            if labels:
                page.locator('#summary-tab .sp-text .sp-cite').first.click()
                page.wait_for_selector('#summary-tab .sp-citation pre')
                quote = page.inner_text('#summary-tab .sp-citation')
                check('2.5 lao động: trích dẫn mở đúng điều khoản', labels[0] in quote and 'Không' not in quote[:60], quote.replace('\n', ' '))
                page.locator('#summary-tab').screenshot(path=str(OUT / '25_lao_dong_trich_dan.png'))
        else:
            check(f'2.5 lao động: đổi sang {length} hiện được kết quả', info.value.ok, info.value.status)


def long_files():
    head = ['HỢP ĐỒNG DỊCH VỤ', f'Mã tra cứu: {STAMP}', 'Bên A: Công ty TNHH Minh An, đại diện: Ông Trần Văn Minh.',
            'Bên B: Công ty Cổ phần Công nghệ Sao Việt, đại diện: Bà Lê Thu Hà.']
    doc = docx.Document()
    for line in head + ['Điều 1. Nghĩa vụ của Bên B'] + [f'Bên B thực hiện hạng mục kiểm tra định kỳ số {n} theo kế hoạch đã thống nhất.' for n in range(1, 260)] \
            + ['Bên B phải bàn giao toàn bộ mã nguồn trong vòng 45 ngày kể từ ngày nghiệm thu.', 'Điều 2. Giá trị hợp đồng',
               'Tổng giá trị hợp đồng là 250.000.000 đồng.', 'Điều 3. Thời hạn hợp đồng', 'Hợp đồng có hiệu lực từ ngày 01/01/2026 đến hết ngày 31/12/2026.']:
        doc.add_paragraph(line)
    doc.save(HERE / 'dieu-khoan-dai.docx')
    # TC-TT-15 since 09/12 (Hùng): a contract of about 40.000 characters, built like the length runs of
    # evidence/2026-12-08_tom_tat_do_dai/run_len.py, must be read in full within 3 minutes.
    topics = ['bảo trì máy chủ', 'sao lưu dữ liệu', 'hỗ trợ người dùng', 'cập nhật phần mềm', 'giám sát an ninh mạng',
              'đào tạo nhân sự', 'kiểm thử hệ thống', 'quản lý tài khoản', 'báo cáo định kỳ', 'xử lý sự cố']
    lines = ['CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM', 'HỢP ĐỒNG DỊCH VỤ CÔNG NGHỆ THÔNG TIN', 'Số: HD-2026-202', f'Mã tra cứu: {STAMP}',
             'Bên A (bên sử dụng dịch vụ): Công ty TNHH Minh An, mã số thuế 0101234567, đại diện: Ông Trần Văn Minh.',
             'Bên B (bên cung cấp dịch vụ): Công ty Cổ phần Công nghệ Sao Việt, mã số thuế 0309876543, đại diện: Bà Lê Thu Hà.',
             'Điều 1. Giá trị và thời hạn hợp đồng',
             'Tổng giá trị hợp đồng là 2.400.000.000 đồng (đã gồm thuế GTGT). Hợp đồng có hiệu lực từ ngày 01/01/2026 đến hết ngày 31/12/2027.']
    n = 2
    while sum(len(line) + 1 for line in lines) < 40000:
        topic, money = topics[n % len(topics)], f'{(n * 7 % 90 + 10) * 1_000_000:,}'.replace(',', '.')
        lines += [f'Điều {n}. Hạng mục {topic} (phần {n})',
                  f'{n}.1. Bên B thực hiện hạng mục {topic} cho hệ thống của Bên A theo phụ lục kỹ thuật số {n}, bảo đảm thời gian phản hồi '
                  f'không quá {n % 8 + 2} giờ làm việc kể từ khi nhận yêu cầu qua cổng hỗ trợ.',
                  f'{n}.2. Chi phí của hạng mục này là {money} đồng, thanh toán một lần trong vòng {n % 20 + 10} ngày kể từ ngày hai bên ký '
                  f'biên bản nghiệm thu hạng mục, hạn nghiệm thu chậm nhất ngày {n % 28 + 1:02d}/{n % 12 + 1:02d}/2026.',
                  f'{n}.3. Nếu Bên B chậm thực hiện, Bên B chịu phạt {n % 5 + 1}% giá trị hạng mục cho mỗi tuần chậm, tổng mức phạt không '
                  f'vượt quá 8% giá trị phần nghĩa vụ bị vi phạm; Bên A có quyền khấu trừ vào khoản thanh toán kế tiếp.',
                  f'{n}.4. Hai bên lập biên bản ghi nhận kết quả, mỗi bên giữ một bản; tài liệu hướng dẫn vận hành được bàn giao kèm theo.']
        n += 1
    doc = docx.Document()
    for line in lines:
        doc.add_paragraph(line)
    doc.save(HERE / 'hop-dong-40000.docx')
    print('hợp đồng dài:', sum(len(line) + 1 for line in lines), 'ký tự', flush=True)


@scenario('2.5h Hợp đồng dài')
def long_contracts(page):
    for code, title, file, cut in (('HD-2026-201', 'Hợp đồng có điều khoản dài', 'dieu-khoan-dai.docx', False),
                                   ('HD-2026-202', 'Hợp đồng khoảng 40.000 ký tự', 'hop-dong-40000.docx', False)):
        dashboard(page)
        fill_upload(page, code, title, file, kind='Dịch vụ', summarize=False)
        with page.expect_response(lambda r: '/api/contracts/' in r.url and r.request.method == 'POST', timeout=120000) as info:
            submit(page)
        cid = contract_id(page, code)
        check(f'{code}: tải lên', info.value.ok and bool(cid), info.value.status)
        page.goto(f'{BASE}/contracts/{cid}/', timeout=60000)
        page.wait_for_selector('#summary-tab .sp-run:not([disabled])', timeout=60000)
        start = time.time()
        page.click('#summary-tab .sp-run')
        page.wait_for_timeout(2500)
        done, _ = wait_summary(page, 400)
        saved = page.request.get(f'{BASE}/api/ai/contracts/{cid}/summary/').json()
        result = saved.get('result') or {}
        omitted = result.get('omitted')
        print(f"{code}: {time.time() - start:.0f}s, {result.get('chunks')} lượt, {len(omitted or [])} mục chưa đọc hết, "
              f"nguồn={result.get('origin')}, có '45 ngày': {'45 ngày' in (saved.get('summary') or '')}, lỗi={page.locator('#summary-tab .sp-error').all_inner_texts()}", flush=True)
        took = time.time() - start
        check(f'{code}: tóm tắt xong bằng model thật', done and 'Qwen' in (saved.get('model_id') or ''), f'{took:.0f}s')
        if code == 'HD-2026-202':
            check(f'{code}: xong trong 3 phút, đúng giá trị 2.400.000.000', took < 180 and '2.400.000.000' in (saved.get('summary') or ''),
                  f'{took:.0f}s')
        notes = page.locator('#summary-tab .sp-omitted').all_inner_texts()
        if cut:
            check(f'{code}: cảnh báo AI chưa đọc hết', bool(omitted) and len(notes) == 1 and 'chưa đọc hết' in notes[0], notes)
        else:
            # Since 05/12 a call takes up to 35.000 characters, so this contract fits one call: "read in full" is shown by
            # nothing omitted, no warning, and the detail at the end of the long clause (45 ngày) in the summary.
            check(f'{code}: điều khoản dài được đọc đủ, không có cảnh báo', omitted == [] and not notes
                  and ('45 ngày' in (saved.get('summary') or '') if code == 'HD-2026-201' else True),
                  f"{result.get('chunks')} lượt, omitted={omitted}, có '45 ngày': {'45 ngày' in (saved.get('summary') or '')}")
        with page.expect_download(timeout=60000) as info:
            page.click('#summary-tab button:has-text("Tải Word")')
        path = OUT / info.value.suggested_filename
        info.value.save_as(str(path))
        words = '\n'.join(p.text for p in docx.Document(str(path)).paragraphs)
        check(f'{code}: file Word ' + ('có' if cut else 'không có') + ' cảnh báo', ('AI chưa đọc hết' in words) == cut)
        page.locator('#summary-tab .sp-body').scroll_into_view_if_needed()
        if notes:
            page.locator('#summary-tab .sp-omitted').scroll_into_view_if_needed()
        shot(page, f'25_dai_{code}')


with sync_playwright() as p:
    browser = p.chromium.launch(channel='msedge', headless=True)
    long_files()
    make_files()  # a new stamp, so the race runs the real model
    manager, member = session(browser, 'ui_quanli'), session(browser, 'ui_thanhvien')
    try:
        race(manager, member)
        delete_waiting(manager)
        labour_general(member)
        member.wait_for_timeout(65000)
        long_contracts(manager)
    finally:
        state = subprocess.run(['docker', 'inspect', '-f', '{{.State.Status}}', 'riskdl_ai'], capture_output=True, text=True).stdout.strip()
        if state == 'paused':
            docker('unpause')
    browser.close()
print(f"\nTỔNG bổ sung {sum(r['ok'] for r in results)}/{len(results)} đạt")
for line in dict.fromkeys(problems):
    print(f'{problems.count(line)}x {line}')
(HERE / 'results_extra_v4.json').write_text(json.dumps({'results': results, 'problems': problems}, ensure_ascii=False, indent=1), encoding='utf-8')
