"""API /rag/... của máy GPU, không nạp mô hình thật.

Container web không cài fastapi nên bỏ qua; chạy bằng Python của máy GPU:
  runtime\\windows-env\\Scripts\\python.exe -m unittest ai.ai_extract.tests.test_inference_api
"""

import base64
import importlib.util
import io
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock, patch

from PIL import Image

if importlib.util.find_spec("fastapi"):
    from fastapi.testclient import TestClient

    from ai.ai_extract.inference_app import app
    from ai.ai_extract.services import inference_service

SERVICE = "ai.ai_extract.services.inference_service."


def png():
    buffer = io.BytesIO()
    Image.new("RGB", (2, 2)).save(buffer, "PNG")
    return base64.b64encode(buffer.getvalue()).decode()


@unittest.skipUnless(importlib.util.find_spec("fastapi"), "fastapi chỉ có trên máy GPU")
class InferenceApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app, raise_server_exceptions=False)

    def post(self, route, body, **on_gpu):
        """Gọi một API với on_gpu giả; trả về (câu trả lời, on_gpu giả)."""
        with patch(SERVICE + "on_gpu", Mock(**on_gpu)) as model:
            return self.client.post("/rag/" + route, json=body), model

    def test_bad_requests_never_reach_the_model(self):
        unit = dict(id="1", text="a")
        for route, body in [
            ("embed", dict(texts=[])),
            ("embed", dict(texts=["a"] * 33)),
            ("embed", dict(texts=["a"], purpose="other")),
            ("rerank", dict()),
            ("rerank", dict(pairs=[["only one"]])),
            ("rerank", dict(query="q", passages=["a"] * 31)),
            ("gliner_entities", dict(units=[unit, unit])),
            ("gliner_entities", dict(units=[dict(id=1, text="a")])),
            ("heading_roles", dict(units=[unit], task="other")),
            ("contract_clauses", dict(text=5)),
            ("extract_page", dict(image_base64="")),
            ("extract_page", dict(image_base64="AAAA")),
            ("page_orientation", dict(image_base64="AAAA")),
            ("table_cells", dict(image_base64=png(), vietocr_scale=5)),
            ("table_cells", dict(image_base64=png(), source_cells=[dict(row=True)])),
            ("tokenize", dict(model="m", messages=[])),
            ("tokenize", dict(model="m", messages=[dict(content=[dict(type="image_url")])])),
        ]:
            with self.subTest(route=route, body=str(body)[:60]):
                answer, model = self.post(route, body)
                self.assertEqual(answer.status_code, 422)
                model.assert_not_called()

    def test_errors_become_the_codes_the_callers_expect(self):
        busy = "GPU stage busy; retry after the current page"
        for error, status, detail in [
            (TimeoutError(busy), 503, busy),  # runtime_post waits when it reads "GPU stage busy"
            (ValueError("bad batch"), 422, "bad batch"),
            (RuntimeError("no memory"), 503, "RuntimeError: no memory"),
        ]:
            with self.subTest(error=error):
                answer, _ = self.post("rerank", dict(pairs=[["q", "p"]]), side_effect=error)
                self.assertEqual((answer.status_code, answer.json()["detail"]), (status, detail))

    def test_unit_fields_reach_the_model_as_sent(self):
        units = [dict(id="1", text="a", group="g", page=2), dict(id="2", text="b")]
        _, model = self.post("gliner_entities", dict(units=units, contract=True), return_value={})
        self.assertEqual(model.call_args.args[1], units)
        self.assertIs(model.call_args.kwargs["contract"], True)

    def test_health_answers_while_a_page_is_being_read(self):
        entered, release = Event(), Event()

        def slow_page(*args):
            entered.set()
            release.wait(5)
            return {"layout": []}

        with (
            patch.dict(inference_service.surya_models, surya=object()),
            patch(SERVICE + "surya_inference_service.surya_page", slow_page),
            ThreadPoolExecutor(2) as pool,
        ):
            page = pool.submit(self.client.post, "/rag/extract_page", json=dict(image_base64=png()))
            try:
                self.assertTrue(entered.wait(5))
                health = pool.submit(self.client.get, "/rag/health").result(timeout=5)
                self.assertEqual(health.json()["model_family"], "contract-a3")
                self.assertFalse(page.done())
            finally:
                release.set()
            self.assertEqual(page.result(timeout=5).json(), {"layout": []})
