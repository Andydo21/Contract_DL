# Runs inside riskdl_web: python /tmp/timing_calls.py <contract_code>
# Times every model call of one summary (analyze only, force=True), to see where the seconds go.
import json
import os
import sys
import threading
import time

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from ai.ai_summary.services import llm_service as llm  # noqa: E402
from ai.ai_summary.services import summary_service as svc  # noqa: E402
from ai.ai_extract.services.summary_service import SummarizeService  # noqa: E402
from contract.contracts.models import Contract  # noqa: E402

code = sys.argv[1]
contract = Contract.objects.get(contract_code=code, deleted_at__isnull=True)
version = contract.versions.order_by("-version_number").first()

if os.getenv("NONCE"):  # a cold prefix cache: the server has not read this prompt before
    svc.SYSTEM = svc.SYSTEM + f"\n(lần chạy {os.getenv('NONCE')})"
if os.getenv("GROUPS") == "3":
    svc.FIELD_GROUPS = (svc.FIELD_GROUPS[0], ("payment", "benefits", "obligations"), ("penalties", "termination", "risks"))
print("groups", len(svc.field_groups(None)), "nonce", os.getenv("NONCE"))
T0 = time.monotonic()
calls = []
real = llm.chat_json


def timed(system, user, schema, max_tokens, model=None):
    start = time.monotonic() - T0
    answer = real(system, user, schema, max_tokens, model)
    end = time.monotonic() - T0
    content = answer.get("_content", "") if isinstance(answer, dict) else ""
    calls.append(dict(thread=threading.current_thread().name, start=round(start, 1), end=round(end, 1),
                      seconds=round(end - start, 1), fields=list(schema.get("required", [])),
                      prompt_chars=len(user), out_chars=len(content), out_tokens=len(answer.get("_tokens", []))
                      if isinstance(answer, dict) else 0))
    return answer


llm.chat_json = timed
svc.llm.chat_json = timed
result = SummarizeService().summarize_version(version, force=True)
total = round(time.monotonic() - T0, 1)
for c in sorted(calls, key=lambda c: c["start"]):
    print(json.dumps(c, ensure_ascii=False))
print("total", total, "chars", (result.get("source") or {}).get("chars"), "second_look", result.get("second_look"), (result.get("coverage") or {}))
