"""Host side of the seed and the cleanup. Usage: python seed_runner.py seed <label> | python seed_runner.py cleanup.
seed: new UI Test companies, ui_* accounts moved there with random passwords written to seed.json (gitignored, deleted by cleanup).
cleanup: every ui_* account goes back to the company it was in before the first seed, gets a random password nobody
knows and is locked; seed.json is deleted."""
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SEED, BEFORE = HERE / 'seed.json', HERE / 'truoc_seed.json'
ENV = dict(os.environ, MSYS_NO_PATHCONV='1')


def shell(code, extra_env=()):
    cmd = ['docker', 'exec', '-i', '-w', '/app'] + [a for k, v in extra_env for a in ('-e', f'{k}={v}')] + \
          ['riskdl_web', 'python', 'manage.py', 'shell']
    done = subprocess.run(cmd, input=code, capture_output=True, text=True, encoding='utf-8', env=ENV)
    if done.returncode:
        sys.exit(done.stderr[-2000:])
    return done.stdout


CLEANUP = '''
import json, secrets
from django.contrib.auth import get_user_model
User = get_user_model()
before = json.loads(%r)
for username, was in before.items():
    user = User.objects.get(username=username)
    user.company_id = was['company']
    user.is_active = False
    user.set_password(secrets.token_urlsafe(24))
    user.save()
    print(username, 'company', was['company'], 'locked')
'''

if sys.argv[1] == 'seed':
    out = shell((HERE / 'seed.py').read_text(encoding='utf-8'), [('SEED_LABEL', sys.argv[2])])
    data = json.loads(next(line[5:] for line in out.splitlines() if line.startswith('SEED=')))
    if not BEFORE.exists():  # only the state before the first seed of this run counts
        BEFORE.write_text(json.dumps(data['before'], indent=1), encoding='utf-8')
    SEED.write_text(json.dumps({k: data[k] for k in ('users', 'company_a', 'company_b')}), encoding='utf-8')
    print('seeded', sys.argv[2], 'company A', data['company_a'], 'company B', data['company_b'], sorted(data['users']))
else:
    before = json.loads(BEFORE.read_text(encoding='utf-8'))
    print(shell(CLEANUP % json.dumps(before)))
    SEED.unlink(missing_ok=True)
    print('seed.json deleted')
