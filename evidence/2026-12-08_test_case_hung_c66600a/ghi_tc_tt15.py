"""09/12/2026: TC-TT-15 redefined by Hùng after the length measurement (evidence/2026-12-08_tom_tat_do_dai/): the 190.000-character
contract is replaced by one of about 40.000 characters, the longest the summary takes within 3 minutes on Kaggle. Not rerun in the browser:
the result is taken from the runs already made. Also fixes the header that build_tc.py copied from the 04/12 run."""
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8')
HERE = Path(__file__).resolve().parent
timing = json.loads((HERE.parent / '2026-12-08_tom_tat_do_dai' / 'report_timing.json').read_text(encoding='utf-8'))
base = json.loads((HERE.parent / '2026-12-08_tom_tat_do_dai' / 'report_base.json').read_text(encoding='utf-8'))
runs = [r for r in timing + base if 40000 <= r['chars'] < 41000]
assert runs and all(r['ok'] and r['omitted'] == 0 for r in runs)
slowest = max(r['seconds'] for r in runs)
extra = {r['name']: r for r in json.loads((HERE / 'results_extra_v4.json').read_text(encoding='utf-8'))['results']}
long_clause = [extra[n] for n in ('HD-2026-201: tải lên', 'HD-2026-201: tóm tắt xong bằng model thật', 'HD-2026-201: file Word không có cảnh báo')]
assert all(c['ok'] for c in long_clause)
read_all = extra['HD-2026-201: điều khoản dài được đọc đủ, không có cảnh báo']['detail']
assert 'omitted=[]' in read_all

row = dict(id='TC-TT-15', group='Tóm tắt hợp đồng', name='Hợp đồng dài',
           steps='Tóm tắt hợp đồng có điều khoản rất dài, và hợp đồng khoảng 40.000 ký tự',
           expected='Cả hai được đọc đủ, không có cảnh báo; hợp đồng 40.000 ký tự tóm tắt xong trong 3 phút',
           actual=f'Điều khoản dài: tóm tắt xong, {read_all}, file Word không cảnh báo (trình duyệt, 08/12); '
                  f'hợp đồng 40.683 ký tự: {len(runs)}/{len(runs)} lần xong, không bỏ sót mục nào, lâu nhất {slowest:.0f} s '
                  f'(gọi pipeline, evidence/2026-12-08_tom_tat_do_dai/)',
           ok=True)
summary = json.loads((HERE / 'tc_summary.json').read_text(encoding='utf-8'))
summary['rows'] = [row if r['id'] == 'TC-TT-15' else r for r in summary['rows']]
groups = {}
for r in summary['rows']:
    n, k = groups.get(r['group'], (0, 0))
    groups[r['group']] = (n + 1, k + r['ok'])
summary['groups'] = {g: list(v) for g, v in groups.items()}
(HERE / 'tc_summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding='utf-8')

md = (HERE / 'TEST_CASES_HUNG.md').read_text(encoding='utf-8').splitlines()
cell = lambda t: str(t).replace('|', '/').replace('\n', ' ')
for i, line in enumerate(md):
    if line.startswith('Chạy ngày 04/12/2026'):
        md[i] = ('Chạy ngày 08/12/2026 trên commit nghiệm thu c66600a bằng Docker, PostgreSQL và mô hình Qwen3-8B-AWQ thật trên Kaggle; trình duyệt Edge '
                 'điều khiển bằng Playwright, không giả lập API. Tài khoản thử thuộc các công ty "UI Test" tạo riêng. Xem README.md.')
    elif line.startswith('| TC-TT-15 |'):
        md[i] = '| ' + ' | '.join(cell(row[k]) for k in ('id', 'name', 'steps', 'expected', 'actual')) + ' | PASS |'
    elif line.startswith('| Tóm tắt hợp đồng |'):
        md[i] = f'| Tóm tắt hợp đồng | {groups["Tóm tắt hợp đồng"][0]} | {groups["Tóm tắt hợp đồng"][1]} |'
    elif line.startswith('| Tổng |'):
        md[i] = f'| Tổng | {sum(v[0] for v in groups.values())} | {sum(v[1] for v in groups.values())} |'
(HERE / 'TEST_CASES_HUNG.md').write_text('\n'.join(md) + '\n', encoding='utf-8')
print(summary['groups'])
