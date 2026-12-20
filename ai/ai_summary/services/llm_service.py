"""OpenAI-compatible vLLM client for the summary model.

The summary model can run on its own server (SUMMARY_LLM_URL, ai_summary/tools/kaggle_notebook.py) or on the team's
shared gateway (VLLM_BASE_URL); each request goes to the first of the two that serves it, so either can be started
or stopped without changing settings. It is the same model on both, so moving between them keeps stored summaries
up to date.
"""
import json
import logging
import os
import re
import time

import requests

from shared.ai_provider import GEMINI_BASE, GeminiKeysExhausted, current, gemini_model, post_gemini, simplify_json_schema

from ai.ai_extract.services.inference_runtime_service import logger
HEADERS = {'ngrok-skip-browser-warning': 'true'}
DEFAULT_MODEL = 'Qwen/Qwen3-8B-AWQ'
# How long a server's model list is trusted; a server started or stopped is noticed within this time.
PROBE_SECONDS = 60
_served = {}


# ========================================================================================
# CHỌN MÁY CHỦ và mô hình
# ========================================================================================


# Được gọi bởi: chat_json, entity_review_service.ask, entity_review_service.review_entities,
#   summary_service.call_summary, summary_service._extract_group, summary_service._unusable,
#   summary_service.analyze, summary_views.summary_api
class LLMError(RuntimeError):
    """Lỗi khi gọi mô hình tóm tắt."""


# Được gọi bởi: endpoint, is_connected, chat_json, summary_service._summary_answer,
#   summary_service._cache_key, summary_service.analysis_version, summary_service.analyze,
#   summary_views.health_check
def model_id():
    """Tên mô hình đang dùng để tóm tắt."""
    if current() == 'gemini':
        return gemini_model()
    # Not the shared QWEN_MODEL_ID: the summary keeps Qwen3-8B whichever model the rest of the team serves.
    return os.getenv('SUMMARY_MODEL_ID') or DEFAULT_MODEL


# Được gọi bởi: endpoint
def _servers():
    """Danh sách máy chủ để thử theo thứ tự: máy riêng của tóm tắt trước, máy dùng chung sau.

    (url, dedicated) to try in order: the summary's own server, then the shared gateway."""
    own, shared = (os.getenv(name, '').rstrip('/') for name in ('SUMMARY_LLM_URL', 'VLLM_BASE_URL'))
    return [(url, url == own) for url in dict.fromkeys(u for u in (own, shared) if u)]


# Được gọi bởi: endpoint, is_connected
def _serves(url, model):
    """Kiểm tra máy chủ có đang chạy mô hình này không; kết quả được nhớ trong thời gian ngắn."""
    hit = _served.get((url, model))
    if hit and time.monotonic() - hit[1] < PROBE_SECONDS:
        return hit[0]
    try:
        response = requests.get(url + '/models', headers=HEADERS, timeout=5)
        ok = response.ok and any(item.get('id') == model for item in response.json().get('data', []))
    except (requests.RequestException, ValueError, AttributeError):
        ok = False
    _served[(url, model)] = (ok, time.monotonic())
    return ok


# Được gọi bởi: base_url, is_dedicated, is_connected, chat_json, summary_service.workers
def endpoint(model=None):
    """Chọn máy chủ sẽ gọi: máy đầu tiên đang chạy mô hình cần dùng.

    (url, dedicated) of the server to call: the first serving the model, else the first configured."""
    if current() == 'gemini':
        return GEMINI_BASE, False
    servers = _servers()
    model = model or model_id()
    return next(((url, own) for url, own in servers if _serves(url, model)), servers[0] if servers else ('', False))


# Được gọi bởi: summary_service._summary_answer, summary_views.health_check
def base_url():
    """Địa chỉ của máy chủ đang được chọn."""
    return endpoint()[0]


# Được gọi bởi: chưa có chỗ nào trong hệ thống, chỉ có test dùng
def is_dedicated():
    """Kiểm tra có đang dùng máy chủ riêng của tóm tắt không.

    Whether requests go to the summary's own server, which batches parallel chunks."""
    return endpoint()[1]


# Được gọi bởi: entity_review_service.ask, summary_service._summary_answer,
#   summary_views.health_check
def is_connected(model=None):
    """Kiểm tra lúc này có gọi được mô hình không."""
    if current() == 'off':
        return False
    if current() == 'gemini':
        return True
    url = endpoint(model)[0]
    return bool(url) and _serves(url, model or model_id())


# ========================================================================================
# GỌI MÔ HÌNH và đọc JSON trả về
# ========================================================================================


# Được gọi bởi: chat_json
def _parse(content):
    """Đọc JSON trong câu trả lời của mô hình."""
    fenced = re.search(r'```(?:json)?\s*(.*?)\s*```', content, re.DOTALL)
    if fenced:
        content = fenced.group(1)
    data = json.loads(content)
    if not isinstance(data, dict):
        raise ValueError('expected a JSON object')
    return data


TRAILING_SPACE = re.compile(r'\s{20,}$')


# Được gọi bởi: chat_json
def close_json(content):
    """Cứu câu trả lời JSON bị cắt giữa chừng vì mô hình viết toàn khoảng trắng; không cứu được thì trả về None.

    The object an answer cut off in a run of whitespace was writing, or None. The grammar lets the model put any
    whitespace between tokens, and it sometimes writes nothing else until max_tokens once a value is done (10/12:
    after a value closed at its length limit). Everything before that run is complete: close the open lists and
    objects. An answer cut off anywhere else is not repaired: a value would be missing or half written."""
    if not TRAILING_SPACE.search(content):
        return None
    stack, in_string, escaped = [], False, False
    for char in content:
        if in_string:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in '{[':
            stack.append('}' if char == '{' else ']')
        elif char in '}]' and stack:
            stack.pop()
    head = content.rstrip()
    if in_string or not stack or head.endswith(':'):
        return None
    try:
        data = json.loads(head.rstrip(',') + ''.join(reversed(stack)))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


# Được gọi bởi: entity_review_service.ask, summary_service._extract_chunk
def chat_json(system, user, schema, max_tokens, model=None):
    """Gọi mô hình một lần và nhận JSON đúng khuôn; trả lời hỏng thì thử lại một lần.

    One schema-constrained call; a malformed reply is retried once before failing.

    The parsed object also carries '_content' (the raw JSON text) and '_tokens' ([(token, logprob)]),
    used to grade per-field confidence; callers strip both before use.
    """
    model = model or model_id()
    url = endpoint(model)[0]
    if not url:
        raise LLMError('SUMMARY_LLM_URL / VLLM_BASE_URL is not configured')
    body = dict(model=model, temperature=0, max_tokens=max_tokens,
                messages=[dict(role='system', content=system), dict(role='user', content=user)],
                response_format=dict(type='json_schema', json_schema=dict(name='contract_summary', strict=True, schema=schema)),
                # Hybrid Qwen3 checkpoints would otherwise spend tokens on <think>; other templates ignore it.
                chat_template_kwargs=dict(enable_thinking=False),
                logprobs=os.getenv('SUMMARY_LOGPROBS', '1') == '1')
    if current() == 'off':
        raise LLMError('Đang tắt LLM — hãy chọn Qwen hoặc Gemini ở thanh bên trái.')
    gemini = current() == 'gemini'
    if gemini:
        del body['chat_template_kwargs'], body['logprobs']
        body['reasoning_effort'] = 'none'
        body['response_format']['json_schema']['schema'] = simplify_json_schema(schema)
    timeout = float(os.getenv('SUMMARY_LLM_TIMEOUT', '420'))
    error = None
    for attempt in range(2):
        try:
            response = (post_gemini(body, timeout) if gemini else
                        requests.post(url + '/chat/completions', json=body, headers=HEADERS, timeout=timeout))
            response.raise_for_status()
        except GeminiKeysExhausted as exc:
            raise LLMError(str(exc)) from exc
        except requests.RequestException as exc:
            status = getattr(exc.response, 'status_code', None)
            # A server stopped or unreachable (connection error, ngrok 404 for an offline tunnel, 502-504): forget that it served the model, so
            # the retry goes to the other server if that one serves it. A timeout is not retried: it would double the wait.
            if attempt == 0 and (status in (404, 502, 503, 504) or (status is None and not isinstance(exc, requests.Timeout))):
                _served.pop((url, model), None)
                url, error = endpoint(model)[0], exc
                if gemini:
                    time.sleep(2)  # the same server again: it is overloaded for a moment
                continue
            # The full error names the model server's URL (an ngrok tunnel): keep it in the log, out of the message,
            # which is stored with the run and shown to every user of the company.
            logger.warning('summary model request failed: %s', exc)
            reason = f'HTTP {status}' if status else type(exc).__name__
            raise LLMError(f"{'Gemini' if gemini else 'summary model'} request failed: {reason}") from exc
        try:
            choice = response.json()['choices'][0]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            error = exc
            continue
        # Not retried: at temperature 0 the same request writes the same answer again, which only doubled the wait
        # (10/12: 491 s for a labour contract whose answer looped until max_tokens).
        content = (choice.get('message') or {}).get('content') or ''
        data = close_json(content) if choice.get('finish_reason') == 'length' else None
        if choice.get('finish_reason') == 'length' and data is None:
            raise LLMError('summary model returned unusable output: summary model hit max_tokens before finishing the JSON')
        if data is not None:
            logger.warning('summary model wrote only whitespace until max_tokens; the answer before it is used')
        try:
            data = data if data is not None else _parse(content)
            tokens = ((choice.get('logprobs') or {}).get('content')) or []
            data['_content'] = content
            # Byte pieces, not token strings: one Vietnamese character can span several tokens.
            data['_tokens'] = [(bytes(t['bytes']) if t.get('bytes') is not None else t['token'].encode('utf-8'), t['logprob'])
                               for t in tokens if 'logprob' in t]
            pretty = json.dumps({k: v for k, v in data.items() if not k.startswith('_')}, ensure_ascii=False, indent=2)
            logger.info('[LLM OUTPUT via %s (%s)] %d chars\n%s', current(), model, len(content), pretty[:3500])
            return data
        # A body that is not JSON (requests' JSONDecodeError is a ValueError) is retried like a malformed reply.
        except (LLMError, ValueError, KeyError, IndexError, TypeError) as exc:
            error = exc
    raise LLMError(f'summary model returned unusable output: {error}')
