"""Chấm mô hình trên bộ 262 điều khoản (data/eval.jsonl), gọi đúng hàm phân tích rủi ro mà hệ thống đang dùng.

    docker exec riskdl_web python -m ai.training.risk_skill.evaluate --label qwen3-8b

Đáp án có sẵn trong dữ liệu do build.py sinh ra; chương trình chỉ so câu trả lời với đáp án, không gọi AI để chấm.
Bốn số được đếm (Bảng 5.6 của báo cáo):
  conflict_recall    điều khoản mâu thuẫn với luật được phát hiện và dẫn đúng điều luật
  false_legal_risks  điều khoản không vi phạm nhưng vẫn bị báo rủi ro pháp lý
  changed_law_twins  cặp cùng một điều khoản nhưng đổi mức trong luật, đúng cả hai câu
  amended_law        có cả luật gốc và luật sửa đổi, trả lời theo luật đang có hiệu lực
"""
import argparse
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import django

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
django.setup()

from ai.ai_extract.services.contract_pipeline_service import request_qwen  # noqa: E402
from ai.analysis.services import clause_risk_service as risk  # noqa: E402

DATA = Path(__file__).resolve().parent / 'data'


# Được gọi bởi: run
def judge(row, confirmed):
    """Chấm một câu: hit (phát hiện đúng), miss (bỏ sót), false_legal (báo nhầm), clean (đúng là không có lỗi)."""
    expect = row['expect']
    legal = [r for r in confirmed if r.get('legal')]
    if not expect['conflict']:
        return 'false_legal' if legal else 'clean'
    found = {law_id for r in legal for law_id in r['law_ids']}
    wanted = set(expect.get('law_ids') or [expect['law_id']])
    return 'hit' if wanted <= found else 'miss'


# Được gọi bởi: main
def run(row):
    """Đưa một câu cho mô hình trả lời rồi chấm."""
    clause = row['clause']
    by_id = {clause['id']: clause, **{other['id']: other for other in row.get('related', [])}}
    try:
        _, confirmed, _ = risk.review_clause(clause, by_id, row['laws'], row['expect']['title'], row['parties'],
                                             request_qwen, rules=row.get('rules', ()))
        return judge(row, confirmed), confirmed
    except Exception as error:  # gọi lỗi thì không được điểm, và được ghi lại
        return 'error', [dict(error=f'{type(error).__name__}: {error}')]


# Được gọi bởi: main
def score(rows, outcomes):
    """Cộng kết quả từng câu thành bốn số của Bảng 5.6, kèm số câu bị lỗi khi gọi mô hình."""
    conflicts, others, amended, twins = [], [], [], {}
    for row, outcome in zip(rows, outcomes):
        expect = row['expect']
        (conflicts if expect['conflict'] else others).append(outcome)
        if expect.get('group') == 'amended':
            amended.append(outcome in ('hit', 'clean'))
        if expect.get('group') in ('max', 'min'):
            twins.setdefault((expect['contract'], expect['position']), []).append(outcome in ('hit', 'clean'))
    pairs = [all(pair) for pair in twins.values() if len(pair) == 2]
    return dict(conflict_recall=f'{conflicts.count("hit")}/{len(conflicts)}',
                false_legal_risks=f'{others.count("false_legal")}/{len(others)}',
                changed_law_twins=f'{sum(pairs)}/{len(pairs)}',
                amended_law=f'{sum(amended)}/{len(amended)}',
                errors=outcomes.count('error'))


def main():
    """Đọc đề, cho mô hình làm bài, in điểm và lưu kết quả vào data/."""
    parser = argparse.ArgumentParser()
    parser.add_argument('--label', default='base', help='tên mô hình được chấm, dùng trong tên tệp kết quả')
    parser.add_argument('--split', default='eval')
    parser.add_argument('--limit', type=int, default=0)
    parser.add_argument('--workers', type=int, default=8)
    args = parser.parse_args()
    rows = [json.loads(line) for line in (DATA / f'{args.split}.jsonl').open(encoding='utf-8')]
    rows = rows[:args.limit] if args.limit else rows
    started = time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(run, rows))
    report = dict(score(rows, [outcome for outcome, _ in results]), label=args.label, clauses=len(rows),
                  seconds=round(time.time() - started, 1))
    print(json.dumps(report, ensure_ascii=False, indent=1))
    out = DATA / f'{args.split}_results_{args.label}.json'
    items = [dict(expect=row['expect'], outcome=outcome, answer=answer) for row, (outcome, answer) in zip(rows, results)]
    out.write_text(json.dumps(dict(report=report, items=items), ensure_ascii=False, indent=1), encoding='utf-8')
    print('saved', out.name)


if __name__ == '__main__':
    main()
