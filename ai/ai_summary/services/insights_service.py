"""What can be said about a contract without the model: key dates, a preliminary summary, upload form suggestions."""
import calendar
import re
from datetime import date

from ai.ai_summary.services import legal_service as legal
from ai.ai_summary.services.text_service import (amount_in, dates_in, durations_in, extract_facts, normalize, sentences, split_sections,
                                                 stated_term)

NOTICE = re.compile(r'báo trước[^.;\n]{0,20}?(\d+)\s*ngày|(\d+)\s*days?[^.;\n]{0,20}?notice', re.I)
TITLE = re.compile(r'^\W*(hop\s*dong|contract|agreement|thoa\s*thuan|phu\s*luc)')
PERIOD = re.compile(r'(?:từ|from)[^.;\n]{0,12}?(\d{1,2}[/.\-]\d{1,2}[/.\-]\d{4}|\d{1,2}[ \t]+tháng[ \t]+\d{1,2}[ \t]+năm[ \t]+\d{4})'
                    r'[^.;\n]{0,20}?(?:đến|to|until)[^.;\n]{0,12}?(\d{1,2}[/.\-]\d{1,2}[/.\-]\d{4}|\d{1,2}[ \t]+tháng[ \t]+\d{1,2}[ \t]+năm[ \t]+\d{4})', re.I)
VALUE_SENTENCE = re.compile(r'(?:tổng )?giá trị|tổng (?:số )?tiền|total (?:contract )?value', re.I)
MONTHS = {'tháng': 1, 'năm': 12}
LABOR_ROLES = ((re.compile(r'^\W*nguoi\s*su\s*dung\s*lao\s*dong\W*[:：]'), 'Người sử dụng lao động'),
               (re.compile(r'^\W*nguoi\s*lao\s*dong\W*[:：]'), 'Người lao động'))


# ========================================================================================
# CÁC MỐC NGÀY của hợp đồng
# ========================================================================================


# Được gọi bởi: _first_date, key_dates
def _date(parts):
    """Đổi bộ (ngày, tháng, năm) thành ngày; ngày không có thật thì trả về None."""
    try:
        return date(parts[2], parts[1], parts[0])
    except ValueError:
        return None


# Được gọi bởi: key_dates, suggest
def _first_date(text):
    """Ngày đầu tiên có trong đoạn chữ."""
    found = dates_in(text or '')
    return _date(found[0][0]) if found else None


# Được gọi bởi: key_dates
def _after(start, number, unit):
    """Last day of a term starting on start: 12 tháng from 01/03/2025 ends 28/02/2026."""
    if unit in MONTHS:
        months = start.month - 1 + number * MONTHS[unit]
        year, month = start.year + months // 12, months % 12 + 1
        following = date(year, month, min(start.day, calendar.monthrange(year, month)[1]))
    elif unit == 'ngày':
        following = date.fromordinal(start.toordinal() + number)
    elif unit == 'tuần':
        following = date.fromordinal(start.toordinal() + 7 * number)
    else:
        return None
    return date.fromordinal(following.toordinal() - 1)


# Được gọi bởi: summary_service.summarize
def key_dates(structured, source):
    """Lấy ngày bắt đầu, ngày kết thúc và thời hạn báo trước; ngày kết thúc tự tính thì có đánh dấu.

    Start, end and notice period; an end date worked out from a duration is marked computed."""
    term, items = structured.get('term', ''), []
    found = [d for d in (_date(parts) for parts, _ in dates_in(term)) if d]
    start = found[0] if found else _first_date(structured.get('effective_date'))
    end = found[1] if len(found) > 1 else None
    computed = False
    durations = durations_in(term)
    if start and not end and durations:
        end = _after(start, *durations[0])
        computed = end is not None
    if start:
        items.append(dict(kind='start', label='Bắt đầu / hiệu lực', date=start.isoformat(), computed=False))
    if end:
        items.append(dict(kind='end', label='Kết thúc', date=end.isoformat(), computed=computed))
    termination = ' '.join(item.get('text', '') for item in structured.get('termination', []))
    notice = NOTICE.search(termination) or NOTICE.search(source)
    if notice:
        items.append(dict(kind='notice', label=f'Báo trước {notice.group(1) or notice.group(2)} ngày khi chấm dứt', date=None, computed=False))
    return items


# ========================================================================================
# THÔNG TIN SƠ BỘ khi mô hình không chạy được
# ========================================================================================


# Được gọi bởi: preliminary
def _labor_parties(source):
    """Tìm tên người lao động và người sử dụng lao động trong hợp đồng lao động."""
    found = []
    for line in source.splitlines():
        for pattern, role in LABOR_ROLES:
            if pattern.match(legal.fold(line)) and re.search(r'[:：]', line):
                found.append(f"{role}: {re.split(r'[:：]', line, maxsplit=1)[1].strip()}")
    return found


# Được gọi bởi: summary_service._summary_answer, summary_views.read_file
def preliminary(text):
    """Lấy nhanh vài thông tin chép từ hợp đồng, dùng khi không gọi được mô hình.

    Values copied from the source by regex, shown when the model is unreachable. Not a summary of meaning."""
    source = normalize(text)
    facts = extract_facts(source)
    # Labour contracts name their parties by role, which the Bên A/Bên B pattern in extract_facts does not cover.
    facts['parties'] = facts['parties'] or _labor_parties(source)
    facts['durations'] = facts['durations'] or [term for term in [stated_term(source)] if term]
    lines = []
    for label, key in (('Số hợp đồng', 'contract_numbers'), ('Các bên', 'parties'), ('Mã số thuế', 'tax_codes'),
                       ('Số tiền', 'money'), ('Ngày', 'dates'), ('Thời hạn', 'durations'), ('Tỷ lệ', 'percents')):
        if facts[key]:
            lines.append(f"{label}: {'; '.join(facts[key])}")
    if legal.is_labor_contract('', source):
        checklist = legal.labor_checklist(split_sections(source))
        gaps = [item['message'] for item in checklist['items'] if item['status'] != 'found']
        if gaps:
            lines += [f"Thiếu nội dung bắt buộc ({checklist['basis']}):"] + [f'  • {gap}' for gap in gaps]
    return '\n'.join(lines)


# ========================================================================================
# GỢI Ý điền form tải lên
# ========================================================================================


# Được gọi bởi: suggest
def _contract_type(title):
    """'HỢP ĐÔNG LAO ĐỘNG' -> 'Lao động', by position because OCR may have damaged the first words."""
    words = title.split()
    start = 2 if legal.fold(' '.join(words[:2])).replace(' ', '') == 'hopdong' else 1 if legal.fold(' '.join(words[:1])) == 'contract' else 0
    return ' '.join(words[start:]).capitalize()


# Được gọi bởi: suggest
def _sentence_with(source, part):
    """Câu trong hợp đồng có chứa đoạn cho trước.

    The sentence of source that contains part (a regex match or a copied phrase), or part itself."""
    return next((s.strip() for s in sentences(source) if part.strip() and part.strip() in s), part.strip())


# Được gọi bởi: summary_service._summary_answer, summary_views.read_file
def suggest(text):
    """Gợi ý sẵn các ô trong form tải hợp đồng; người dùng xem lại trước khi lưu.

    Upload form values read from the document; the person reviews them before saving."""
    source = normalize(text)
    facts = extract_facts(source)
    # The title starts with the document type, so a clause like 'Điều 2. Thời hạn hợp đồng' is never taken for it.
    title = next((line.strip() for line in source.splitlines()[:15] if TITLE.match(legal.fold(line)) and 5 < len(line.strip()) <= 120), '')
    period = PERIOD.search(source)
    start, end = (_first_date(period.group(1)), _first_date(period.group(2))) if period else (None, None)
    # The sentence each value was read from, so the person can see at a glance whether the rule picked the right one.
    sources = {}
    if period:
        sources['start_date'] = sources['end_date'] = _sentence_with(source, period.group(0))
    # A labour contract has a salary, not a contract value: the summary has no value line for it either.
    value = None
    if not legal.is_labor_contract(title, source):
        for s in sentences(source):
            found = VALUE_SENTENCE.search(s)
            value = amount_in(s[found.start():]) if found else None
            if value:
                sources['contract_value'] = s.strip()
                break
    if not end and start is None:
        term = stated_term(source)
        start = _first_date(term)
        if start:
            sources['start_date'] = _sentence_with(source, term)
    return dict(contract_code=facts['contract_numbers'][0] if facts['contract_numbers'] else '', title=title,
                contract_type=_contract_type(title),
                contract_value=value, start_date=start.isoformat() if start else '', end_date=end.isoformat() if end else '',
                sources={name: text[:300] for name, text in sources.items() if text})
