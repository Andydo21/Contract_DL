# Runs inside riskdl_web: python /tmp/run_summaries.py
# Creates one contract per file in /tmp/hdld (company of ui_quanli, code TEST-HDLD-0x, no automatic summary),
# then summarizes each with the stored default view and writes /tmp/hdld_results.json.
import json
import os
import time

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from django.contrib.auth import get_user_model  # noqa: E402
from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: E402

from ai.ai_extract.services.summary_service import SummarizeService  # noqa: E402
from contract.contracts.models import Contract  # noqa: E402
from contract.contracts.services.contract_service import ContractService  # noqa: E402

user = get_user_model().objects.get(username="ui_quanli")
company = user.company
results = []
for index, name in enumerate(sorted(os.listdir("/tmp/hdld")), 1):
    code = f"TEST-HDLD-{index:02d}"
    contract = Contract.objects.filter(contract_code=code, company=company, deleted_at__isnull=True).first()
    if contract is None:
        data = open(f"/tmp/hdld/{name}", "rb").read()
        title = "Hợp đồng lao động (mẫu dài) – " + name.split("_", 2)[2].rsplit(".", 1)[0].replace("_", " ")
        contract = ContractService().create_and_analyze_contract(
            code, title, "Lao động", None, None, None, file_obj=SimpleUploadedFile(name, data),
            company=company, summarize=False,
        )
    version = contract.versions.order_by("-version_number").first()
    started = time.monotonic()
    row = dict(file=name, contract_id=contract.pk, code=code, version_id=version.pk)
    try:
        answer = SummarizeService().summarize_version(version, force=True)
        row.update(ok=True, seconds=round(time.monotonic() - started, 1), model=answer.get("model_id"),
                   chunks=answer.get("chunks"), chars=(answer.get("source") or {}).get("chars"),
                   summary=answer.get("summary"), unverified=answer.get("unverified"),
                   checklist=answer.get("checklist"), key_dates=answer.get("key_dates"))
    except Exception as error:  # noqa: BLE001 - recorded per contract
        row.update(ok=False, seconds=round(time.monotonic() - started, 1), error=f"{type(error).__name__}: {error}")
    results.append(row)
    print(code, name, row["ok"], row["seconds"], row.get("chars"), row.get("error", ""), flush=True)
    json.dump(results, open("/tmp/hdld_results.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1, default=str)
