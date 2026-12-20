"""Deterministic contract text handling: sections, exact facts and number verification."""
import re
import unicodedata

# Scans read the I of ĐIỀU as l, 1 or |, and the Đ as Ð (U+00D0); a missed heading merges the clause into the one before.
HEADING = re.compile(r'^[ \t]*(?:[#*]+[ \t]*)?((?:[ĐÐđ][IiLl1|][ỀềÊêEe][Uu]|ARTICLE|Article)[ \t]+(\d+|[IVXLC]+)\b[ \t.:\-–]*(.*))$', re.M)
# Sections whose content decides value, money flow, term and liability are kept first when trimming.
PRIORITY = re.compile(r'giá trị|thanh toán|tạm ứng|thời hạn|hiệu lực|phạt|bồi thường|chấm dứt|đơn phương|'
                      r'bảo hành|nghiệm thu|giao hàng|bất khả kháng|tranh chấp|trách nhiệm|nghĩa vụ|quyền', re.I)

MONEY = re.compile(r'\d{1,3}(?:[.,]\d{3})+(?:[.,]\d+)?[ \t]*(?:đồng|VNĐ|VND|vnđ|USD|EUR|đ\b)'
                   r'|\d+(?:[.,]\d+)?[ \t]*(?:tỷ|triệu|nghìn|ngàn)[ \t]*(?:đồng|VNĐ|VND)?', re.I)
DATE = re.compile(r'\b\d{1,2}[/.\-]\d{1,2}[/.\-]\d{4}\b|ngày[ \t]+\d{1,2}[ \t]+tháng[ \t]+\d{1,2}[ \t]+năm[ \t]+\d{4}', re.I)
DURATION = re.compile(r'(?:trong(?:[ \t]+vòng)?|thời hạn(?:[ \t]+là)?|sau|kể từ|tối đa|chậm nhất)[ \t]+'
                      r'(?:\(?\d+\)?[ \t]*(?:\([^)]{0,20}\)[ \t]*)?)(?:ngày|tháng|năm|tuần)(?:[ \t]+(?:làm việc|dương lịch))?'
                      r'|\d+[ \t]*(?:ngày|tháng|năm|tuần)(?:[ \t]+(?:làm việc|dương lịch))?[ \t]+kể từ[^.;,\n]{0,40}', re.I)
PERCENT = re.compile(r'\d+(?:[.,]\d+)?[ \t]*%')
TAX_CODE = re.compile(r'(?:MST|Mã số thuế|Mã số doanh nghiệp|Tax code|Tax ID|\bTIN\b)[ \t]*[:：]?[ \t]*(\d{10}(?:-\d{3})?)(?!\d)', re.I)
REPRESENTATIVE = re.compile(r'(?:Người đại diện|Đại diện)(?:[ \t]+(?:theo pháp luật|bởi))?[ \t]*[:：][ \t]*([^\n]{2,80})'
                            r'|represented by[ \t]+([^\n,;]{2,80})', re.I)
# "Bà Trần Thị Hoa – Chức vụ: Giám đốc", "Ông A, Tổng Giám đốc": the representative is the name, the title follows it.
TITLE_AFTER_NAME = re.compile(r'\s*(?:[–—-]|,|;|\()\s*(?:chức vụ|chức danh|position|title|tổng giám đốc|phó giám đốc|giám đốc|'
                              r'chủ tịch|trưởng|ceo|director|manager)\b.*$', re.I)
# A form of address before a name. Comparing two names ignores it ("Ông Võ Thành Trung" is the source's
# "Ông/Bà Võ Thành Trung"); reading a party's block drops only the template's unfilled "Ông/Bà".
HONORIFIC = re.compile(r'^\s*(?:Ông\s*/\s*Bà|Bà\s*/\s*Ông|Ông|Bà|Mr\.?|Mrs\.?|Ms\.?)\s+', re.I)
TEMPLATE_HONORIFIC = re.compile(r'^\s*(?:Ông\s*/\s*Bà|Bà\s*/\s*Ông)\s+', re.I)
# "Ông/Bà: Đỗ Thị Hương\nChức vụ: Trưởng phòng\nĐại diện cho: " right before the company name; at most 3 lines between.
REPRESENTING = re.compile(r'(?:Ông/Bà|Ông|Bà)[ \t]*[:：][ \t]*([^\n]{2,60})\n(?:[^\n]*\n){0,3}?[^\n]*\bĐại diện cho[ \t]*[:：]?[ \t]*$',
                          re.I)
CONTRACT_NO = re.compile(r'(?:Hợp đồng số|HĐ số|Số)[ \t]*[:：][ \t]*([\w][\w/.\-]{2,40})', re.I)
PARTY = re.compile(r'^[ \t]*((?:BÊN|Bên)[ \t]+(?:[A-ZĐ]\b|[^\n:：]{2,25}?))[ \t]*(?:\([^)\n]*\))?[ \t]*[:：][ \t]*(\S[^\n]{2,150})$', re.M)
NUMBER = re.compile(r'\d+(?:[.,]\d+)*')
# "Bên A", "BÊN B": the lettered names of the parties; the letter must be a capital, so "bên đó" is not one.
PARTY_LETTER = re.compile(r'\b[Bb][Êê][Nn][ \t]+([A-ZĐ])\b')


# ========================================================================================
# CHUẨN HOÁ và chia mục văn bản
# ========================================================================================


# Được gọi bởi: split_sections, extract_facts, insights_service.preliminary,
#   insights_service.suggest, summary_service.analyze, summary_service.prepare,
#   summary_service.sections_by_label, summary_service.summarize, make_dataset.generate
def normalize(text):
    """Chuẩn hoá dấu tiếng Việt và khoảng trắng.

    NFC plus collapsed spacing; OCR output often mixes decomposed accents and stray blanks."""
    text = unicodedata.normalize('NFC', text or '').replace('\r\n', '\n').replace('\r', '\n')
    text = re.sub(r'[ \t ]+', ' ', text)
    return re.sub(r'\n{3,}', '\n\n', text).strip()


# Được gọi bởi: effective_dates, signing_effective_date, stated_term, stated_amounts,
#   stated_insurance, insights_service._sentence_with, insights_service.suggest,
#   summary_service._source_context, summary_service._verify
def sentences(text):
    """Sentences, with lines rejoined where a scan or PDF broke one ("kể từ ngày\\n01/03/2025"): a line that does not
    end in punctuation continues on the next when that starts with a lowercase letter, a digit or '('. A line starting
    with a capital (a name, a heading) or a list marker stays on its own."""
    # A blank line is a paragraph break, never a broken sentence.
    joined = re.sub(r'(?<![.;:!?\n])\n(?=(.))', lambda m: ' ' if m[1] == '(' or m[1].isdigit() or m[1].islower() else '\n',
                    text or '')
    return [s.strip() for s in re.split(r'(?<=[.;])\s+|\n', joined) if s.strip()]


# Được gọi bởi: stated_term, insights_service.preliminary, summary_service._fill_from_source,
#   summary_service._source_context, summary_service.analyze, summary_service.prepare,
#   summary_service.sections_by_label, make_dataset.labels_for
def split_sections(text, fallback_size=2500):
    """Split on Điều/Article headings; S0 is the preamble with title and parties."""
    text = normalize(text)
    marks = list(HEADING.finditer(text))
    if not marks:
        parts, current = [], ''
        for paragraph in text.split('\n\n'):
            if current and len(current) + len(paragraph) > fallback_size:
                parts.append(current)
                current = ''
            current = f'{current}\n\n{paragraph}' if current else paragraph
        if current:
            parts.append(current)
        return [dict(id=f'S{i}', label='Phần mở đầu' if i == 0 else f'Đoạn {i}', text=part.strip())
                for i, part in enumerate(parts)]
    sections = []
    if text[:marks[0].start()].strip():
        sections.append(dict(id='S0', label='Phần mở đầu', text=text[:marks[0].start()].strip()))
    for index, mark in enumerate(marks):
        end = marks[index + 1].start() if index + 1 < len(marks) else len(text)
        sections.append(dict(id=f'S{len(sections)}', label=f'Điều {mark.group(2)}', text=text[mark.start():end].strip()))
    return sections


# Được gọi bởi: summary_service.analyze
def party_slots(source, most):
    """How many parties the contract names by letter (Bên A, Bên B, Bên C), between 2 and most; most when it uses
    other names (Bên bán, Bên mua). The model filled every free slot: a two-party labour contract came back with its
    two parties written twice (10/12), and those repeats were a sixth of the answer."""
    letters = set(PARTY_LETTER.findall(source))
    return len(letters) if 2 <= len(letters) <= most else most


# Được gọi bởi: summary_service._check_parties
def party_details(source, names):
    """Tìm mã số thuế và người đại diện của từng bên.

    Tax code and representative read from the source block of each party.

    A party's block runs from a mention of its name to the next mention of another party (or 800 characters).
    Values outside the block belong to someone else and are never attributed. The first mention whose block holds a
    tax code or a representative is used: the name often appears earlier, in the recitals ("Căn cứ Nội quy lao
    động của Công ty X"), far from the party's own details.
    """
    def pattern(name):
        # Any whitespace between the words: OCR and PDF text break names across lines.
        return r'\s+'.join(map(re.escape, name.split()))

    mentions = {name: [m.start() for m in re.finditer(pattern(name), source, re.I)] if name.strip() else [] for name in names}
    details = {}
    for name, starts in mentions.items():
        if not starts:
            details[name] = None
            continue
        others = [p for other, found in mentions.items() if other != name for p in found]
        blocks = [(start, source[start:min([p for p in others if p > start] + [start + 800])]) for start in starts]
        start, block = next(((s, b) for s, b in blocks if TAX_CODE.search(b) or REPRESENTATIVE.search(b)), blocks[0])
        tax = TAX_CODE.search(block)
        rep = REPRESENTATIVE.search(block)
        person = rep and (rep.group(1) or rep.group(2))
        # The labour contract template names the person first: "Ông/Bà: X / Chức vụ: ... / Đại diện cho: <company>".
        if not person and (before := REPRESENTING.search(source[max(0, start - 400):start])):
            person = before.group(1)
        details[name] = dict(tax_code=tax.group(1) if tax else '',
                             representative=TEMPLATE_HONORIFIC.sub('', TITLE_AFTER_NAME.sub('', person)).strip(' .;,') if person else '')
    return details


# ========================================================================================
# CHIA PHẦN vừa sức đọc của mô hình
# ========================================================================================


# Được gọi bởi: chunk_sections, unsent_sections, summary_service.analyze
def split_long(sections, max_chars):
    """Cắt điều khoản quá dài thành nhiều phần, cắt ở cuối dòng hoặc cuối câu.

    Sections cut into parts of at most max_chars, at a line or sentence end when there is one. A part keeps its
    section's id, so citations still point to the clause; the parts after the first repeat the clause's heading."""
    parts = []
    for section in sections:
        text, number = section['text'], 0
        lead = text.splitlines()[0] if HEADING.match(text) else ''
        lead = f'{lead}\n' if lead and len(lead) < max_chars // 3 else ''
        while True:
            prefix = lead if number else ''
            room = max_chars - len(prefix)
            if len(text) <= room:
                parts.append(dict(section, text=prefix + text, part=number))
                break
            # Not in the first half: a part should not be needlessly short.
            ends = [m.end() for m in re.finditer(r'\n|[.;]\s', text[:room]) if m.end() > room // 2]
            cut = ends[-1] if ends else text.rfind(' ', 1, room) + 1 or room
            parts.append(dict(section, text=prefix + text[:cut].rstrip(), part=number))
            text, number = text[cut:].lstrip(), number + 1
    return parts


# Được gọi bởi: chunk_sections
def _pack(sections, max_chars):
    """Gom các điều khoản liền nhau thành phần không vượt độ dài tối đa."""
    chunks, current, size = [], [], 0
    for section in sections:
        if current and size + len(section['text']) > max_chars:
            chunks.append(current)
            current, size = [], 0
        current.append(section)
        size += len(section['text'])
    if current:
        chunks.append(current)
    return chunks


# Được gọi bởi: summary_service.analyze, summary_service.prepare, make_dataset.labels_for
def chunk_sections(sections, max_chars, max_chunks):
    """Chia hợp đồng thành các phần để gửi mô hình; quá nhiều thì giữ phần mở đầu và điều khoản quan trọng trước.

    Group sections (long ones in parts, see split_long) into chunks; over the cap, keep the preamble and priority
    sections first. unsent_sections tells what was left out."""
    parts = split_long(sections, max_chars)
    ranked = sorted(range(len(parts)), key=lambda i: (parts[i]['id'] != 'S0', not PRIORITY.search(parts[i]['text'][:300]),
                                                      -len(PRIORITY.findall(parts[i]['text']))))
    keep, used = set(), 0
    for i in ranked:
        if used + len(parts[i]['text']) <= max_chars * max_chunks:
            keep.add(i)
            used += len(parts[i]['text'])
    while True:
        chunks = _pack([part for i, part in enumerate(parts) if i in keep], max_chars)
        if len(chunks) <= max_chunks:
            return chunks
        # Whole parts leave gaps when packed; shed the lowest-ranked one and repack.
        keep.discard(next(i for i in reversed(ranked) if i in keep))


# Được gọi bởi: summary_service.analyze, summary_service.prepare
def unsent_sections(sections, chunks, max_chars):
    """Liệt kê các điều khoản không được gửi hoặc chỉ gửi một phần.

    [{'id', 'label', 'partial'}] for the sections the chunks do not hold in full."""
    sent = {(s['id'], s['part']) for chunk in chunks for s in chunk}
    found = []
    for section in sections:
        held = [(p['id'], p['part']) in sent for p in split_long([section], max_chars)]
        if not all(held):
            found.append(dict(id=section['id'], label=section['label'], partial=any(held)))
    return found


# ========================================================================================
# GIÁ TRỊ ĐỌC NGUYÊN VĂN từ hợp đồng
# ========================================================================================


# Được gọi bởi: extract_facts
def _unique(values, limit=12):
    """Bỏ giá trị trùng và giới hạn số lượng."""
    seen, result = set(), []
    for value in values:
        value = ' '.join(value.split()).strip(' .,;')
        if value and value.lower() not in seen:
            seen.add(value.lower())
            result.append(value)
    return result[:limit]


# Được gọi bởi: insights_service.preliminary, insights_service.suggest, summary_service.analyze,
#   summary_service.prepare, make_dataset.generate
def extract_facts(text):
    """Lấy các số liệu chép đúng từ hợp đồng để làm mốc cho mô hình.

    Exact values copied from the source; the model gets them as anchors, never as claims to invent from."""
    text = normalize(text)
    return dict(
        contract_numbers=_unique(CONTRACT_NO.findall(text[:3000]), 3),
        parties=_unique(f'{role.strip()}: {name.strip()}' for role, name in PARTY.findall(text)),
        tax_codes=_unique(TAX_CODE.findall(text)),
        money=_unique(MONEY.findall(text)),
        dates=_unique(DATE.findall(text)),
        durations=_unique(DURATION.findall(text)),
        percents=_unique(PERCENT.findall(text)),
    )


# ========================================================================================
# NGÀY và thời hạn
# ========================================================================================


DATE_PARTS = re.compile(r'\b(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})\b|(?:ngày[ \t]+)?\b(\d{1,2})[ \t]+tháng[ \t]+(\d{1,2})[ \t]+năm[ \t]+(\d{4})', re.I)
EFFECTIVE = re.compile(r'hiệu lực|effective', re.I)


# Được gọi bởi: effective_dates, signing_effective_date, insights_service._first_date,
#   insights_service.key_dates, summary_service._check_effective_date, summary_service._not_a_term,
#   summary_service.render
def dates_in(text):
    """Tìm mọi ngày tháng trong đoạn chữ.

    (day, month, year) for each numeric or spelled-out Vietnamese date, with its source text."""
    return [((int(m[1] or m[4]), int(m[2] or m[5]), int(m[3] or m[6])), m.group(0)) for m in DATE_PARTS.finditer(text)]


# Được gọi bởi: summary_service._check_effective_date
def effective_dates(source):
    """Tìm ngày có hiệu lực, và xem hợp đồng có tính hiệu lực từ ngày ký không.

    Dates stated in sentences about when the contract takes effect, and whether signing is the trigger."""
    stating = [s for s in sentences(source) if EFFECTIVE.search(s)]
    return ([d for s in stating for d in dates_in(s)],
            any(re.search(r'ngày ký|date of signing|upon signing', s, re.I) for s in stating))


SIGNED_ON = re.compile(r'ngày ký(?:[ \t]+(?:kết[ \t]+)?hợp đồng(?:[ \t]+này)?)?[ \t]*(?:là|:|,)?[ \t]*(?=\S)', re.I)


# Được gọi bởi: summary_service._check_effective_date
def signing_effective_date(source):
    """The date written right after "ngày ký" in a sentence about when the contract takes effect ("có hiệu lực kể
    từ ngày ký 10/03/2026"), as ((day, month, year), text); None when no such date is written. A date further on in
    the sentence ("từ ngày ký đến ngày 31/12/2026") is the end, not the start, and is never taken."""
    for sentence in sentences(source):
        if not EFFECTIVE.search(sentence):
            continue
        for signed in SIGNED_ON.finditer(sentence):
            date = DATE_PARTS.match(sentence, signed.end())
            if date:
                return dates_in(date.group(0))[0]
    return None


DURATION_PARTS = re.compile(r'(\d+)[ \t]*(ngày|tháng|năm|tuần|days?|months?|years?)', re.I)
UNITS = {'day': 'ngày', 'days': 'ngày', 'month': 'tháng', 'months': 'tháng', 'year': 'năm', 'years': 'năm'}


# Được gọi bởi: insights_service.key_dates, summary_service._describe
def durations_in(text):
    """Tìm các khoảng thời gian (số và đơn vị).

    [(number, unit)] with English units mapped to Vietnamese."""
    return [(int(n), UNITS.get(u.lower(), u.lower())) for n, u in DURATION_PARTS.findall(text or '')]


TERM_SENTENCE = re.compile(r'thời hạn (?:của )?hợp đồng|thời gian (?:thực hiện|thi công)|hợp đồng có hiệu lực|'
                           r'thời hạn thuê|has a term of', re.I)


# A clause titled for the contract's duration; not a payment, warranty or delivery deadline.
TERM_HEADING = re.compile(r'thời hạn(?! (?:thanh toán|bảo hành|giao hàng|bảo mật))|thời gian (?:thực hiện|thi công)|\bterm\b|duration', re.I)


# Được gọi bởi: insights_service.preliminary, insights_service.suggest, summary_service._check_term
def stated_term(source):
    """'180 ngày kể từ ngày bàn giao mặt bằng' from the sentence that states the contract's duration, or ''."""
    for sentence in sentences(source):
        keyword = TERM_SENTENCE.search(sentence)
        duration = DURATION_PARTS.search(sentence, keyword.end()) if keyword else None
        if duration:
            return sentence[duration.start():].strip().rstrip('.;')[:160]
    # "Điều 4. Thời gian thực hiện / Bên B hoàn thành trong 120 ngày ...": the heading names it, the body says how long.
    for section in split_sections(source):
        lines = section['text'].splitlines()
        if section['label'] != 'Phần mở đầu' and lines and TERM_HEADING.search(HEADING.sub(r'\3', lines[0])):
            for sentence in sentences('\n'.join(lines[1:])):
                if (duration := DURATION_PARTS.search(sentence)):
                    return sentence[duration.start():].strip().rstrip('.;')[:160]
    return ''


# ========================================================================================
# TIỀN và con số
# ========================================================================================


AMOUNT = re.compile(r'(\d{1,3}(?:[.,]\d{3})+|\d+(?:[.,]\d+)?)[ \t]*(tỷ|triệu|nghìn|ngàn)?', re.I)
SCALE = {'tỷ': 10 ** 9, 'triệu': 10 ** 6, 'nghìn': 10 ** 3, 'ngàn': 10 ** 3}


# Được gọi bởi: summary_service._describe
def money(value):
    """Viết số tiền có dấu chấm ngăn cách hàng nghìn."""
    return f'{value:,}'.replace(',', '.')


# Được gọi bởi: summary_service.stored_vs_document, insights_service.suggest,
#   summary_service._describe, summary_service._verify
def amount_in(text):
    """First money-sized amount in text: '12.500.000 đ' -> 12500000, '1,5 tỷ' -> 1500000000; None if absent."""
    for match in AMOUNT.finditer(text or ''):
        digits, scale = match.group(1), SCALE.get((match.group(2) or '').lower(), 1)
        if re.fullmatch(r'\d{1,3}(?:[.,]\d{3})+', digits):
            value = int(re.sub(r'[.,]', '', digits))
        else:
            value = float(digits.replace(',', '.'))
        value *= scale
        if value >= 1000:
            return int(value)
    return None


CURRENCY_FIRST = re.compile(r'\b(?:USD|EUR|VND|US\$)[ \t]*\d{1,3}(?:[.,]\d{3})+(?:[.,]\d+)?', re.I)


# Được gọi bởi: summary_service.analyze
def stated_amounts(sections, mentioned, skip=None, limit=5):
    """Tìm các câu nêu số tiền mà bản tóm tắt còn thiếu.

    [{'text', 'section'}] for source sentences stating an amount of money whose number no summary field has.

    A sale price in a deposit agreement or a licence fee paid to a third party is easy for the model to drop, and
    an amount of money is never a detail a reader can do without."""
    found = []
    for section in sections:
        for sentence in sentences(section['text']):
            if skip is not None and skip.search(sentence):
                continue
            amounts = [m.group(0) for m in MONEY.finditer(sentence)] + [m.group(0) for m in CURRENCY_FIRST.finditer(sentence)]
            if any(not number_tokens(a) <= mentioned for a in amounts):
                found.append(dict(text=sentence.strip().rstrip('.;'), section=section['id']))
    return found[:limit]


# Được gọi bởi: stated_amounts, unsupported_numbers, summary_service._drop_items_listed_elsewhere,
#   summary_service._verify, summary_service._without_repeats, summary_service.analyze,
#   summary_service.compare, make_dataset.generate
def number_tokens(text):
    """Lấy các số trong chữ, viết về cùng một dạng để so sánh.

    Numbers without grouping separators or leading zeros: '1.500.000' -> '1500000', '03' -> '3'."""
    return {re.sub(r'[.,]', '', token).lstrip('0') or '0' for token in NUMBER.findall(text or '')}


# Được gọi bởi: summary_service._numbers_in_source, make_dataset.generate
def unsupported_numbers(text, source_numbers):
    """Các số có trong đoạn chữ nhưng không có trong hợp đồng."""
    return sorted(number_tokens(text) - source_numbers)


# ========================================================================================
# CÁC CÂU được nêu rõ: sửa đổi, bảo hiểm, chấm dứt
# ========================================================================================


# "phí dịch vụ ... được điều chỉnh thành 52.000.000 đồng/tháng": a later change of a term the contract states.
AMENDMENT = re.compile(r'(?:điều chỉnh|sửa đổi|thay đổi|gia hạn|bổ sung)\b[^.;\n]{0,80}?\bthành\b|'
                       r'\b(?:is|are|shall be) (?:amended|changed|extended|increased|reduced) to\b', re.I)
APPENDIX_LINE = re.compile(r'^\s*(?:phụ lục|appendix|annex|amendment)\b', re.I)


# Được gọi bởi: summary_service.analyze
def stated_amendments(sections, limit=5):
    """Tìm các câu sửa đổi một điều khoản đã có.

    [{'text', 'section'}] for sentences that change a stated term; section '' when they sit in an appendix."""
    found = []
    for section in sections:
        in_appendix = False
        for line in section['text'].splitlines():
            in_appendix = in_appendix or bool(APPENDIX_LINE.match(line))
            for sentence in re.split(r'(?<=[.;])\s+', line):
                if AMENDMENT.search(sentence):
                    found.append(dict(text=sentence.strip().rstrip('.;'), section='' if in_appendix else section['id']))
    return found[:limit]


INSURANCE_SENTENCE = re.compile(r'bảo hiểm (?:xã hội|y tế|thất nghiệp)|\bBH(?:XH|YT|TN)\b', re.I)


# Được gọi bởi: summary_service._fill_from_source
def stated_insurance(source):
    """Tìm câu nói về bảo hiểm xã hội.

    The sentence stating social insurance, or ''; a clause heading alone says nothing."""
    for sentence in sentences(source):
        if INSURANCE_SENTENCE.search(sentence) and len(sentence.split()) >= 6:
            return sentence.strip().rstrip('.;')[:200]
    return ''


TERMINATION_HEADING = re.compile(r'chấm dứt|thanh lý hợp đồng|termination', re.I)


# Được gọi bởi: summary_service._fill_from_source
def stated_termination(sections, limit=3):
    """Chép các câu trong điều khoản về chấm dứt hợp đồng.

    [{'text', 'section'}] copied from the clause whose heading is about ending the contract; [] if there is none."""
    for section in sections:
        lines = section['text'].splitlines()
        if section['label'] != 'Phần mở đầu' and lines and TERMINATION_HEADING.search(lines[0]):
            body = ' '.join(lines[1:])
            sentences = [s.strip().rstrip('.;') for s in re.split(r'(?<=[.;])\s+', body) if s.strip()]
            return [dict(text=s, section=section['id']) for s in sentences[:limit]]
    return []
