"""Which model answers an AI request: the team's own Qwen server (default) or Google's Gemini API.

The user picks one in the sidebar (cookie ai_provider). The choice follows the request through a context variable;
background jobs store it and restore it with using(). Gemini is called with the keys of GEMINI_API_KEYS in turn: a key
that has expired or used up its quota is set aside and the next one takes over.
"""

import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar

import requests

logger = logging.getLogger(__name__)
COOKIE = "ai_provider"
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/openai"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash"
# Answers when the model above is overloaded (HTTP 503 for every key, 2026-12-07); override with GEMINI_FALLBACK_MODEL.
DEFAULT_GEMINI_FALLBACK = "gemini-3.5-flash-lite"
# How long a key is set aside, in seconds: over its per-minute limit, or expired / out of its daily quota.
MINUTE_PAUSE, LONG_PAUSE = 60, 3600
# A request waits this long in total for a key over its per-minute limit before it fails.
MAX_WAIT = 150

_provider = ContextVar("ai_provider", default="qwen")
_lock = threading.Lock()
_paused = {}  # key -> time.monotonic() when it may be used again
# shortcut: each process learns for itself which keys are used up, share it in the cache if many processes call Gemini.


class GeminiKeysExhausted(requests.RequestException):
    """A RequestException, so that the model clients report it like any other failed request."""

    def __init__(self):
        super().__init__(
            "Tất cả API key Gemini đã hết hạn hoặc hết hạn mức. Hãy thử lại sau, thêm key mới, hoặc chuyển sang Qwen."
        )


def keys():
    return [key.strip() for key in os.environ.get("GEMINI_API_KEYS", "").split(",") if key.strip()]


def gemini_model():
    return os.environ.get("GEMINI_MODEL_ID") or DEFAULT_GEMINI_MODEL


def gemini_fallback():
    return os.environ.get("GEMINI_FALLBACK_MODEL") or DEFAULT_GEMINI_FALLBACK


def current():
    return _provider.get()


@contextmanager
def using(name):
    """Answer with this provider inside the block; 'off' disables LLM, unknown or Gemini without keys falls back to Qwen."""
    resolved = "off" if name == "off" else ("gemini" if name == "gemini" and keys() else "qwen")
    token = _provider.set(resolved)
    try:
        yield
    finally:
        _provider.reset(token)


def _call_using(name, function, *args, **kwargs):
    with using(name):
        return function(*args, **kwargs)


class ContextPool(ThreadPoolExecutor):
    """A thread pool whose workers answer with the provider of the code that submitted the work."""

    def submit(self, fn, /, *args, **kwargs):
        return super().submit(_call_using, current(), fn, *args, **kwargs)


def simplify_json_schema(obj):
    """Gemini refuses a schema with too many states; the length limits are what multiplies them."""
    if isinstance(obj, dict):
        return {
            k: simplify_json_schema(v)
            for k, v in obj.items()
            if k not in ("minItems", "maxItems", "minLength", "maxLength", "pattern")
        }
    if isinstance(obj, list):
        return [simplify_json_schema(x) for x in obj]
    return obj


def _pause(response):
    """Seconds to set the key aside after this answer; 0 when the key is not the problem."""
    if response.status_code == 429:
        if "perday" in response.text.lower():
            return LONG_PAUSE
        told = re.search(r'"retryDelay":\s*"(\d+)', response.text)
        return int(told.group(1)) + 1 if told else MINUTE_PAUSE
    if response.status_code in (401, 402, 403):  # 402: the prepaid credit of a paid key is used up
        return LONG_PAUSE
    # An invalid or expired key is answered with 400, like a bad request, and only the message tells them apart.
    return LONG_PAUSE if response.status_code == 400 and "api key" in response.text.lower() else 0


def post_gemini(body, timeout):
    """POST a chat request with the first usable key, moving on to the next when one is refused, and to the
    fallback model when the asked one is overloaded."""
    configured = keys()
    give_up = time.monotonic() + MAX_WAIT
    while configured:
        with _lock:
            key = min(configured, key=lambda k: max(_paused.get(k, 0), time.monotonic()))
            wait = _paused.get(key, 0) - time.monotonic()
        if wait > 0:
            if time.monotonic() + wait > give_up:
                break
            time.sleep(wait)
            continue
        response = requests.post(
            f"{GEMINI_BASE}/chat/completions",
            json=body,
            headers={"Authorization": f"Bearer {key}"},
            timeout=timeout,
        )
        pause = _pause(response)
        # 503 is the model overloaded, whatever the key: ask its lighter sibling instead.
        if response.status_code == 503 and body.get("model") != gemini_fallback():
            logger.warning("Gemini model %s overloaded (HTTP 503), asking %s", body.get("model"), gemini_fallback())
            body = dict(body, model=gemini_fallback())
            body.pop("reasoning_effort", None)  # the lite model answers 400 to it
            continue
        if not pause:
            return response
        with _lock:
            _paused[key] = time.monotonic() + pause
        # The position only: a key must never reach the log.
        logger.warning(
            "Gemini key %d/%d refused (HTTP %s), set aside for %d s",
            configured.index(key) + 1,
            len(configured),
            response.status_code,
            pause,
        )
    raise GeminiKeysExhausted()


class AIProviderMiddleware:
    """Applies the user's choice (cookie) to every model call made while answering the request."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        with using(request.COOKIES.get(COOKIE)):
            request.ai_provider, request.gemini_ready = current(), bool(keys())
            return self.get_response(request)
