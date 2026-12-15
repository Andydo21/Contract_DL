# Runs inside riskdl_web: python /tmp/diag_groups.py <contract_code> [max_tokens]
# Sends the three field-group calls of one contract exactly as analyze() builds them, in parallel, without the retry,
# and prints each call's time, finish reason, token count and the end of its answer (to see which group loops).
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

import requests  # noqa: E402

from ai.ai_extract.services.summary_service import call_summary, version_file  # noqa: E402,F401
from ai.ai_summary.schemas import MAX_PARTIES, summary_schema  # noqa: E402
from ai.ai_summary.services import legal_service as legal  # noqa: E402
from ai.ai_summary.services import llm_service as llm  # noqa: E402
from ai.ai_summary.services import summary_service as svc  # noqa: E402
from ai.ai_summary.services.text_service import party_slots  # noqa: E402
from contract.contracts.models import Contract  # noqa: E402

code = sys.argv[1]
max_tokens = int(sys.argv[2]) if len(sys.argv) > 2 else 2000
contract = Contract.objects.get(contract_code=code, deleted_at__isnull=True)
version = contract.versions.order_by("-version_number").first()
picked = version_file(version)
source = svc.normalize(svc.read_document(picked["data"], picked["name"])["text"])
sections = svc.split_sections(source)
facts = svc.extract_facts(source)
chunks = svc.chunk_sections(sections, svc.CHUNK_CHARS, svc.MAX_CHUNKS)
prompt = svc._user_prompt(chunks[0], facts, {})
labor = legal.is_labor_contract("", source)
slots = party_slots(source, MAX_PARTIES)
print(code, "chars", len(source), "chunks", len(chunks), "labour", labor, "slots", slots)
url = llm.endpoint(None)[0]


def call(group):
    schema = summary_schema(labor, slots, group)
    body = dict(model=llm.model_id(), temperature=0, max_tokens=max_tokens,
                messages=[dict(role="system", content=svc.SYSTEM), dict(role="user", content=prompt)],
                response_format=dict(type="json_schema", json_schema=dict(name="contract_summary", strict=True, schema=schema)),
                chat_template_kwargs=dict(enable_thinking=False))
    started = time.monotonic()
    answer = requests.post(url + "/chat/completions", json=body, headers=llm.HEADERS, timeout=600).json()
    choice = answer["choices"][0]
    return dict(fields=group[:3], seconds=round(time.monotonic() - started, 1), finish=choice.get("finish_reason"),
                tokens=answer.get("usage", {}).get("completion_tokens"), content=choice["message"]["content"])


groups = list(svc.FIELD_GROUPS) if len(sys.argv) <= 3 else [None]
with ThreadPoolExecutor(len(groups)) as pool:
    results = list(pool.map(call, groups))
for r in results:
    content = r.pop("content")
    print(json.dumps(r, ensure_ascii=False))
    print("   head:", content[:300].replace("\n", " "))
    print("   tail:", content[-600:].replace("\n", " "))
json.dump(results, open(f"/tmp/diag_{code}.json", "w"), ensure_ascii=False)
