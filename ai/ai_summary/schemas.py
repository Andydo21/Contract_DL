from typing import Literal

from pydantic import BaseModel, Field

Length = Literal['one_sentence', 'short', 'detailed']


# Được gọi bởi: SummarizeRequest, CompareRequest, summary_service._summary_answer,
#   summary_views.form_options
class RenderOptions(BaseModel):
    """Tuỳ chọn hiển thị: độ dài bản tóm tắt và có giải thích thuật ngữ hay không."""

    length: Length = 'detailed'
    explain_terms: bool = False


# Được gọi bởi: summary_service._summary_answer, summary_views.prepare_contract,
#   summary_views.summarize_contract
class SummarizeRequest(RenderOptions):
    """Dữ liệu đầu vào khi yêu cầu tóm tắt một hợp đồng."""

    model_config = {'protected_namespaces': ()}

    text: str = Field(min_length=1)
    contract_metadata: dict = {}
    force: bool = False
    model: str | None = None


class SummarizeResponse(BaseModel):
    """Dữ liệu trả về của một bản tóm tắt."""

    model_config = {"protected_namespaces": ()}

    summary: str
    structured: dict
    facts: dict
    unverified: list
    checklist: dict | None
    key_dates: list = []
    analysis_version: str = ''
    model_id: str
    cached: bool
    chunks: int
    elapsed_ms: int


# Được gọi bởi: summary_service._summary_answer, summary_views.compare_versions
class CompareRequest(RenderOptions):
    """Dữ liệu đầu vào khi so sánh hai phiên bản."""

    model_config = {'protected_namespaces': ()}

    old_text: str = Field(min_length=1)
    new_text: str = Field(min_length=1)
    force: bool = False
    model: str | None = None


# maxLength: the same for the text of a value. A labour contract's insurance clause was written over and over until
# max_tokens (10/12, two sentences repeated for 2000 tokens); a value cut off at the limit ends at its last sentence
# (summary_service._end_at_sentence). Gemini drops the limits (shared.ai_provider.simplify_json_schema).
TEXT_MAX = 400
TEXT = {'type': 'string', 'maxLength': TEXT_MAX}
ITEM = {'type': 'object', 'additionalProperties': False, 'required': ['text', 'section'],
        'properties': {'text': TEXT, 'section': {'type': 'string', 'maxLength': 20}}}
# maxItems: guided decoding must close every list, so a small model cannot loop until max_tokens. The prompt asks for
# at most 4 items; the model wrote more when allowed (6 payment items, the two parties listed three times), and the
# answer's length is most of a run's time (10/12: 100-200 s for a 17k-character labour contract).
MAX_ITEMS = 4
MAX_OBLIGATIONS = 6  # three per party
MAX_PARTIES = 4
ITEMS = {'type': 'array', 'items': ITEM, 'maxItems': MAX_ITEMS}

# Guided decoding keeps small models on this shape; every list item cites a section id.
# job/salary/benefits/working_time/insurance are labour-contract fields and stay empty elsewhere.
SUMMARY_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['contract_type', 'purpose', 'parties', 'value', 'term', 'effective_date',
                 'job', 'salary', 'working_time', 'insurance',
                 'payment', 'benefits', 'obligations', 'penalties', 'termination', 'risks'],
    'properties': {
        'contract_type': TEXT,
        'purpose': TEXT,
        'parties': {'type': 'array', 'maxItems': MAX_PARTIES, 'items': {
            'type': 'object', 'additionalProperties': False,
            'required': ['role', 'name', 'representative', 'tax_code'],
            'properties': {k: TEXT for k in ('role', 'name', 'representative', 'tax_code')}}},
        'value': TEXT,
        'term': TEXT,
        'effective_date': TEXT,
        'job': TEXT,
        'salary': TEXT,
        'working_time': TEXT,
        'insurance': TEXT,
        'payment': ITEMS,
        'benefits': ITEMS,
        'obligations': {'type': 'array', 'maxItems': MAX_OBLIGATIONS, 'items': {
            'type': 'object', 'additionalProperties': False, 'required': ['party', 'text', 'section'],
            'properties': {'party': TEXT, 'text': TEXT, 'section': ITEM['properties']['section']}}},
        'penalties': ITEMS,
        'termination': ITEMS,
        'risks': ITEMS,
    },
}

LABOUR_FIELDS = ('job', 'salary', 'benefits', 'working_time', 'insurance')
# A summary is read in parallel calls over the same prompt, each writing some of the fields: the answer's length is
# most of a run's time and the server decodes the calls together, so a run takes about as long as its longest group.
# 10/12, 17k-character labour contracts on one T4: 97 s on average in one call; 84-90 s in three groups and 72-76 s in
# these four, whose longest answers are about the same length (~430-490 tokens).
FIELD_GROUPS = (
    ('contract_type', 'purpose', 'parties', 'value', 'term', 'effective_date', 'job', 'salary', 'working_time', 'insurance'),
    ('payment', 'benefits'),
    ('obligations', 'risks'),
    ('penalties', 'termination'),
)
LABOUR_PAYMENT_ITEMS = 2  # how and when the salary is paid; the amounts are in salary and benefits


# Được gọi bởi: summary_service.analyze
def summary_schema(labour, parties=MAX_PARTIES, fields=None):
    """Tạo khuôn JSON mà mô hình phải điền, tuỳ là hợp đồng lao động hay hợp đồng khác.

    The schema of one call. A labour contract has no contract value (the model wrote the monthly salary there) and
    a short payment list; any other contract has no labour fields. parties: the slots for the parties the contract
    names. fields: only these fields (one group)."""
    keep = [k for k in SUMMARY_SCHEMA['required']
            if (k != 'value' if labour else k not in LABOUR_FIELDS) and (fields is None or k in fields)]
    properties = {k: SUMMARY_SCHEMA['properties'][k] for k in keep}
    if 'parties' in properties:
        properties['parties'] = dict(properties['parties'], maxItems=parties)
    if labour and 'payment' in properties:
        properties['payment'] = dict(properties['payment'], maxItems=LABOUR_PAYMENT_ITEMS)
    return dict(SUMMARY_SCHEMA, required=keep, properties=properties)
