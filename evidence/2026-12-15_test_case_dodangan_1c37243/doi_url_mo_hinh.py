"""TC-TT-12: simulate the model being off without touching the model server. `python doi_url_mo_hinh.py sai` recreates
web and summary-worker with SUMMARY_LLM_URL pointing to a path that does not exist on the same server (HTTP 404);
`python doi_url_mo_hinh.py dung` puts the address from .env back. The address itself is never printed."""
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
url = next(line.split('=', 1)[1].strip().strip('"').strip("'") for line in (REPO / '.env').read_text(encoding='utf-8').splitlines()
           if line.startswith('SUMMARY_LLM_URL='))
env = dict(os.environ)
if sys.argv[1] == 'sai':
    env['SUMMARY_LLM_URL'] = url.rstrip('/') + '/khong-ton-tai'
done = subprocess.run(['docker', 'compose', 'up', '-d', '--no-deps', 'web', 'summary-worker'], cwd=REPO, env=env,
                      capture_output=True, text=True)
print('docker compose:', done.returncode, done.stderr.strip().splitlines()[-2:] if done.stderr else '')
for _ in range(60):
    try:
        urllib.request.urlopen('http://127.0.0.1:8000/login/', timeout=5)
        break
    except Exception:
        time.sleep(2)
check = subprocess.run(['docker', 'exec', 'riskdl_web', 'sh', '-c', 'case "$SUMMARY_LLM_URL" in */khong-ton-tai) echo sai;; "") echo trong;; *) echo dung;; esac'],
                       capture_output=True, text=True)
print('web: SUMMARY_LLM_URL', check.stdout.strip())
