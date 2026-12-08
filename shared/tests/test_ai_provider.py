import os
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from shared import ai_provider


def answer(status, text=""):
    return SimpleNamespace(status_code=status, text=text)


@patch.dict(os.environ, GEMINI_API_KEYS="k1, k2,k3")
class AIProviderTests(TestCase):
    def setUp(self):
        ai_provider._paused.clear()
        self.addCleanup(ai_provider._paused.clear)

    def post(self, answers):
        """post_gemini with each key answering as given; returns (response or error, keys called)."""
        called = []

        def send(url, json, headers, timeout):
            called.append(headers["Authorization"].removeprefix("Bearer "))
            return answers[called[-1]]

        with patch.object(ai_provider.requests, "post", send):
            try:
                return ai_provider.post_gemini({}, 5), called
            except ai_provider.GeminiKeysExhausted as error:
                return error, called

    def test_expired_and_used_up_keys_hand_over_and_stay_aside(self):
        answers = dict(
            k1=answer(400, "API key expired. Please renew the API key."),
            k2=answer(429, "GenerateRequestsPerDayPerProject"),
            k3=answer(200),
        )
        self.assertEqual(self.post(answers), (answers["k3"], ["k1", "k2", "k3"]))
        self.assertEqual(self.post(answers), (answers["k3"], ["k3"]))

    def test_an_error_that_is_not_the_keys_is_returned(self):
        response = answer(400, "Invalid schema")
        self.assertEqual(self.post(dict(k1=response)), (response, ["k1"]))

    def test_an_overloaded_model_hands_over_to_the_fallback_model(self):
        models = []

        def send(url, json, headers, timeout):
            models.append(json["model"])
            lite_refuses = json["model"] != "gemini-3.5-flash" and "reasoning_effort" in json
            return answer(503 if json["model"] == "gemini-3.5-flash" else 400 if lite_refuses else 200)

        with patch.object(ai_provider.requests, "post", send):
            asked = dict(model="gemini-3.5-flash", reasoning_effort="none")
            self.assertEqual(ai_provider.post_gemini(asked, 5).status_code, 200)
            self.assertEqual(ai_provider.post_gemini(dict(model="gemini-3.5-flash-lite"), 5).status_code, 200)
        self.assertEqual(models, ["gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-3.5-flash-lite"])
        overloaded = answer(503)
        with patch.object(ai_provider.requests, "post", lambda *a, **k: overloaded):  # the fallback too: returned
            self.assertIs(ai_provider.post_gemini(dict(model="gemini-3.5-flash"), 5), overloaded)

    def test_all_keys_refused_is_one_clear_error_without_a_key(self):
        error, called = self.post({k: answer(403) for k in ("k1", "k2", "k3")})
        self.assertIsInstance(error, ai_provider.GeminiKeysExhausted)
        self.assertEqual(called, ["k1", "k2", "k3"])
        self.assertNotIn("k1", str(error))

    def test_per_minute_limit_on_every_key_waits_for_the_first_to_return(self):
        waits = []
        limited = dict(k1=answer(429), k2=answer(429, '{"retryDelay": "17s"}'), k3=answer(429))

        def sleep(seconds):
            waits.append(seconds)
            ai_provider._paused.clear()
            limited["k1"] = answer(200)

        with patch.object(ai_provider.time, "sleep", sleep):
            response, called = self.post(limited)
        self.assertEqual((response.status_code, called), (200, ["k1", "k2", "k3", "k1"]))
        self.assertAlmostEqual(waits[0], 18, delta=2)

    def test_choice_reaches_pool_threads_and_ends_with_the_block(self):
        with ai_provider.using("gemini"), ai_provider.ContextPool(2) as pool:
            self.assertEqual(list(pool.map(lambda _: ai_provider.current(), range(3))), ["gemini"] * 3)
        self.assertEqual(ai_provider.current(), "qwen")

    def test_middleware_reads_the_cookie_and_needs_keys(self):
        def seen(cookie):
            request = SimpleNamespace(COOKIES={ai_provider.COOKIE: cookie})
            return ai_provider.AIProviderMiddleware(lambda r: ai_provider.current())(request)

        self.assertEqual([seen("gemini"), seen("other"), seen(None)], ["gemini", "qwen", "qwen"])
        with patch.dict(os.environ, GEMINI_API_KEYS=""):
            self.assertEqual(seen("gemini"), "qwen")
