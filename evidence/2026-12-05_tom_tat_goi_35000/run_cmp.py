"""Run the 9 golden cases through the summary pipeline in-process (real model), for one SUMMARY_CHUNK_CHARS value.
Usage: python run_cmp.py <label> [--check]   (env SUMMARY_CHUNK_CHARS set by the caller)"""
import json, os, sys, time
from pathlib import Path
REPO = Path(r'D:/Program Files/Contract_DL')
sys.path.insert(0, str(REPO)); sys.path.insert(0, str(REPO / 'ai/ai_summary/tools'))
for line in (REPO / '.env').read_text(encoding='utf-8').splitlines():
    line = line.strip()
    if line and not line.startswith('#') and '=' in line:
        k, v = line.split('=', 1); os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
os.environ['DJANGO_SETTINGS_MODULE'] = 'config.sqlite_test_settings'
os.environ['SUMMARY_CACHE_DIR'] = str(Path(__file__).parent / ('cache_' + sys.argv[1]))
import django; django.setup()
sys.stdout.reconfigure(encoding='utf-8')
from ai.ai_summary.services import summary_service as pipeline, llm_service as llm
if '--check' in sys.argv:
    print('connected:', llm.is_connected(), '| model:', llm.model_id(), '| CHUNK_CHARS:', pipeline.CHUNK_CHARS); sys.exit()
import eval_summary as ev
cases = json.loads((REPO / 'ai/ai_summary/tools/eval_cases.json').read_text(encoding='utf-8'))
report, passed, total = [], 0, 0
for case in cases:
    text = ev.build_text(case)
    t = time.monotonic()
    try:
        body = pipeline.summarize(text, None, True)
    except Exception as e:
        report.append(dict(id=case['id'], error=repr(e)[:300])); print('✗', case['id'], repr(e)[:200]); continue
    wall = time.monotonic() - t
    checks = ev.evaluate(case, body)
    ok = sum(c['ok'] for c in checks); passed += ok; total += len(checks)
    report.append(dict(id=case['id'], chars=len(text), chunks=body['chunks'], seconds=round(wall, 1), passed=ok,
                       checks_total=len(checks), failed=[c for c in checks if not c['ok']], unverified=body['unverified'],
                       second_look=body.get('second_look'), omitted=body.get('omitted'), summary=body['summary'],
                       structured=body['structured']))
    print(f"{case['id']:<18} {ok}/{len(checks)}  {len(text):>6} ký tự  {body['chunks']} gói  {wall:6.1f}s  loại {len(body['unverified'])}")
    for c in checks:
        if not c['ok']: print(f"    ✗ {c['check']} — nhận: {c['got']!r}")
Path(f'report_{sys.argv[1]}.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
print(f'TỔNG {passed}/{total}')
