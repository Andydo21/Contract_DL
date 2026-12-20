# Run inside the web container through `manage.py shell` (see chay_seed.sh). Makes two new "UI Test" companies and moves
# the throwaway ui_* accounts into them with new random passwords. Touches no other account; quanli01 is never touched.
# The companies the accounts were in before are written to truoc_seed.json so don_dep.py can put them back.
import json
import os
import secrets

from django.contrib.auth import get_user_model
from django.db import transaction

User = get_user_model()
Company = User._meta.get_field('company').related_model
Role = User._meta.get_field('role').related_model
LABEL = os.environ['SEED_LABEL']
ACCOUNTS = (('ui_quanli', 'A', 'MANAGER', True), ('ui_thanhvien', 'A', 'STAFF', True),
            ('ui_quanli_b', 'B', 'MANAGER', True), ('ui_tc_khoa', 'A', 'VIEWER', False))

before, out = {}, {}
with transaction.atomic():
    companies = {k: Company.objects.create(company_name=f'UI Test {k} {LABEL}', tax_code=f'UITEST-{k}-{LABEL}') for k in 'AB'}
    for username, key, role, active in ACCOUNTS:
        user = User.objects.filter(username=username).first() or User(username=username)
        before[username] = dict(company=user.company_id, active=user.is_active, role=user.role.role_name if user.role_id else None)
        user.company, user.is_active = companies[key], active
        user.role = Role.objects.get_or_create(role_name=role)[0]
        password = secrets.token_urlsafe(14)
        user.set_password(password)
        user.save()
        out[username] = password
print('SEED=' + json.dumps({'users': out, 'company_a': companies['A'].pk, 'company_b': companies['B'].pk, 'before': before}))
