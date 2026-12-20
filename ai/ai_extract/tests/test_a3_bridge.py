from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from types import SimpleNamespace

from django.test import SimpleTestCase, override_settings
from PIL import Image

from ai.ai_extract.services.contract_pipeline_service import A3ContractPipeline
from ai.ai_extract.services.contract_pipeline_service import (
    IndexResult,
    LayoutExtractionService,
)


class A3BridgeTests(SimpleTestCase):
    def test_dense_retry_keeps_source_structure_unchanged(self):
        structure = {"leaves": [{"text": "Existing source"}]}
        run = SimpleNamespace(structure=structure)
        index_dense = Mock()
        index_dense.return_value = IndexResult("COMPLETED", 121)
        with (
            patch(
                "ai.ai_extract.services.contract_pipeline_service.LayoutExtractionService.index_dense",
                index_dense,
            ),
            patch("ai.ai_extract.repositories.layout_repository.indexed_run", return_value=run),
            patch("ai.ai_extract.repositories.layout_repository.save_run") as save,
        ):
            LayoutExtractionService()._index_plan_a_collections(run, dense_only=True)
        index_dense.assert_called_once_with(run)
        self.assertIs(run.structure, structure)
        self.assertEqual(run.dense_index_status, "COMPLETED")
        self.assertTrue(all("structure" not in call.args[1] for call in save.call_args_list))

    def test_uses_a3_and_preserves_page_image_bbox_and_text(self):
        with TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=Path(directory)):
            output = Path(directory) / "extracted_images"
            output.mkdir()
            Image.new("RGB", (300, 600)).save(output / "pdf_page_contract_run_8_p2.png")
            record = dict(
                page_number=2,
                bbox=[0, 0, 1000, 500],
                text="Payment 30 days",
                layout_type="table",
                confidence=0.87,
            )
            with (
                patch("ai.ai_extract.services.layout_extractor.check_surya"),
                patch("ai.ai_extract.services.layout_extractor.pdf_pages", return_value=[(2, [record])]),
            ):
                [page] = A3ContractPipeline().extract(
                    Path(directory) / "contract.pdf", document_key="contract_run_8"
                )
            self.assertEqual((page.page_number, page.width, page.height), (2, 300, 600))
            self.assertEqual(page.blocks[0].bbox, [0, 0, 1000, 500])
            self.assertEqual(page.text, "Payment 30 days")
            self.assertEqual(page.image_path, "extracted_images/pdf_page_contract_run_8_p2.png")

    @override_settings(RAG_INFERENCE_URL="")
    def test_missing_surya_cannot_report_success(self):
        with patch("ai.ai_extract.services.layout_extractor.local_predictor", side_effect=ImportError("surya")):
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                list(A3ContractPipeline().extract(Path("contract.pdf"), document_key="run"))

    def test_office_content_does_not_claim_physical_page_image(self):
        with (
            TemporaryDirectory() as directory,
            override_settings(MEDIA_ROOT=Path(directory)),
            patch("ai.ai_extract.services.layout_extractor.extract_docx", return_value=[dict(text="Article 1", bbox=[])]),
        ):
            [page] = A3ContractPipeline().extract(Path("contract.docx"), document_key="run")
        self.assertEqual(page.image_path, "")
        self.assertEqual(page.blocks[0].bbox, [])
