"""Cross-reference contracts through the summary pipeline (real model), for one SUMMARY_CHUNK_CHARS value."""
import json, os, sys, time
from pathlib import Path
HERE = Path(__file__).parent
REPO = Path(r'D:/Program Files/Contract_DL')
sys.path.insert(0, str(REPO)); sys.path.insert(0, str(REPO / 'ai/ai_summary/tools')); sys.path.insert(0, str(HERE))
for line in (REPO / '.env').read_text(encoding='utf-8').splitlines():
    line = line.strip()
    if line and not line.startswith('#') and '=' in line:
        k, v = line.split('=', 1); os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
os.environ['DJANGO_SETTINGS_MODULE'] = 'config.sqlite_test_settings'
os.environ['SUMMARY_CACHE_DIR'] = str(HERE / ('xcache_' + sys.argv[1]))
import django; django.setup()
sys.stdout.reconfigure(encoding='utf-8')
from ai.ai_summary.services import summary_service as pipeline
import eval_summary as ev
from xref_cases import TEXT_A, TEXT_B
CASES = [
    dict(id='camera_tham_chieu', text=TEXT_A, expect={
        'value': ['4.680.000.000'],
        'payment': ['30%', '60%', '10%'],
        'term': [['120 ngày', '150 ngày']],
        'effective_date': ['15/01/2026'],
        'penalties': ['0,1%', '8%'],
        'termination': ['30 ngày', ['tạm ứng', 'hoàn trả']],
        'any': ['24 tháng', '150 ngày'],
        'party': {'Điện tử Kinh Bắc': {'tax_code': '2300456789', 'representative': 'Nguyễn Văn Hưng'},
                  'An ninh Thăng Long': {'tax_code': '0108765432', 'representative': 'Trần Thu Trang'}}}),
    dict(id='nha_xuong_tham_chieu', text=TEXT_B, expect={
        'any': [['570.000.000', '95.000'], '5%', '1.710.000.000', '01/04/2026', 'theo quý'],
        'term': [['05 năm', '5 năm']],
        'effective_date': ['10/03/2026'],
        'penalties': ['0,05%'],
        'termination': ['60 ngày', '06 tháng', 'đặt cọc'],
        'party': {'Hạ tầng Cảng Đình Vũ': {'tax_code': '0201112233', 'representative': 'Lê Minh Quân'},
                  'Linh kiện Sao Mai': {'tax_code': '0202334455', 'representative': 'Phạm Ngọc Lan'}}}),
]
report, passed, total = [], 0, 0
for case in CASES:
    t = time.monotonic()
    body = pipeline.summarize(case['text'], None, True)
    wall = time.monotonic() - t
    checks = ev.evaluate(case, body)
    ok = sum(c['ok'] for c in checks); passed += ok; total += len(checks)
    report.append(dict(id=case['id'], chars=len(case['text']), chunks=body['chunks'], seconds=round(wall, 1), passed=ok,
                       checks_total=len(checks), failed=[c for c in checks if not c['ok']], unverified=body['unverified'],
                       second_look=body.get('second_look'), summary=body['summary'], structured=body['structured']))
    print(f"{case['id']:<22} {ok}/{len(checks)}  {len(case['text']):>6} ký tự  {body['chunks']} gói  {wall:6.1f}s  loại {len(body['unverified'])}  hỏi lại {body.get('second_look')}")
    for c in checks:
        if not c['ok']: print(f"    ✗ {c['check']} — nhận: {c['got']!r}")
Path(f'xref_{sys.argv[1]}.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
print(f'TỔNG {passed}/{total}')
