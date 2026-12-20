"""PDF pages are read one by one from rendered pixels; a failed page does not stop the others."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import fitz
import requests
from django.test import SimpleTestCase, override_settings
from PIL import Image

from ai.ai_extract.services.contract_pipeline_service import A3ContractPipeline
from ai.ai_extract.services.layout_extractor import pdf_pages, remote_page

EXTRACTOR = "ai.ai_extract.services.layout_extractor."


def ocr_page(*texts):
    return dict(layout=[], ocr_lines=[dict(text=text, bbox=[0, 0, 100, 20]) for text in texts])


class PDFPageOptimizationTests(SimpleTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        settings_override = override_settings(
            MEDIA_ROOT=self.directory, RAG_INFERENCE_URL="http://ocr.test"
        )
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        # Pages here are upright; turning pages is tested in OrientationTests.
        upright = patch(
            "ai.ai_extract.services.ocr_service.detect",
            return_value=dict(angle=0, confidence=1.0, model="test"),
        )
        upright.start()
        self.addCleanup(upright.stop)

    def pdf(self, pages, rotate_first=0):
        path = self.directory / "source.pdf"
        with fitz.open() as document:
            for _ in range(pages):
                document.new_page().insert_text((50, 70), "Payment is due within thirty days.")
            document[0].set_rotation(rotate_first)
            document.save(path)
        return path

    def test_pipeline_yields_each_page_before_reading_the_next(self):
        with patch(EXTRACTOR + "read_page", return_value=ocr_page("Original source")) as read:
            pages = A3ContractPipeline().extract(self.pdf(2), document_key="stream_test")
            first = next(pages)
            self.assertEqual((first.page_number, first.text), (1, "Original source"))
            self.assertEqual(read.call_count, 1)
            self.assertEqual([page.page_number for page in pages], [2])

    def test_text_parser_does_not_load_surya(self):
        path = self.directory / "source.txt"
        path.write_text("Original source text.", encoding="utf-8")
        with patch(EXTRACTOR + "check_surya") as check:
            [page] = A3ContractPipeline().extract(path, document_key="text_test")
        check.assert_not_called()
        self.assertIn("Original source text.", page.text)

    def test_failed_ocr_page_does_not_discard_other_pages_or_stop_document(self):
        replies = [ocr_page("one"), RuntimeError("backend unavailable"), ocr_page("three")]
        on_page_error = Mock()
        with patch(EXTRACTOR + "read_page", side_effect=replies):
            pages = list(pdf_pages(self.pdf(3), 1, on_page_error=on_page_error))
        self.assertEqual([number for number, _ in pages], [1, 3])
        on_page_error.assert_called_once()
        self.assertEqual(on_page_error.call_args.args[0], 2)

    def test_pages_are_read_from_rendered_images_only(self):
        images, on_page_image = [], Mock()

        def read(image, sharp):
            images.append(image)
            self.assertEqual(image.mode, "RGB")
            self.assertEqual(on_page_image.call_count, len(images))  # stored before OCR
            self.assertTrue(on_page_image.call_args.args[1].is_file())
            return ocr_page("OCR result")

        path = self.pdf(2, rotate_first=90)
        with (
            patch.object(fitz.Page, "get_text", side_effect=AssertionError("native text used")),
            patch(EXTRACTOR + "read_page", side_effect=read),
        ):
            pages = list(pdf_pages(path, 123, on_page_image=on_page_image))
        records = [record for _, page in pages for record in page]
        self.assertEqual([r["chunk_id"] for r in records], [1, 2])
        self.assertEqual([r["text"] for r in records], ["OCR result", "OCR result"])
        self.assertTrue(
            all(r["text_source"] == "surya_ocr" and r["layout_source"] == "surya" for r in records)
        )
        self.assertGreater(images[0].width, images[0].height)
        self.assertLess(images[1].width, images[1].height)

    def test_ocr_failure_without_an_error_callback_is_raised(self):
        with patch(EXTRACTOR + "read_page", side_effect=RuntimeError("OCR unavailable")):
            with self.assertRaisesRegex(RuntimeError, "OCR unavailable"):
                list(pdf_pages(self.pdf(1), 123))

    def test_a_slow_runtime_is_reported_with_its_reason(self):
        with patch(EXTRACTOR + "requests.post", side_effect=requests.ReadTimeout()):
            with self.assertRaisesRegex(RuntimeError, "Surya OCR chưa trả kết quả"):
                remote_page(Image.new("RGB", (20, 20)))
