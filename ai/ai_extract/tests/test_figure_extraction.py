"""Figure caption and in-image OCR metadata preservation."""

from pathlib import Path
from types import SimpleNamespace as NS

from PIL import Image
from django.test import SimpleTestCase

from ai.ai_extract.services.contract_pipeline_service import IndexResult


class FigureExtractionTests(SimpleTestCase):
    def test_skipped_pages_do_not_mark_successful_index_partial(self):
        result = IndexResult.combine(
            [IndexResult("SKIPPED"), IndexResult("COMPLETED", 1, point_ids=("x",))]
        )
        self.assertEqual(result.status, "COMPLETED")
        self.assertEqual(result.point_ids, ("x",))

    def test_figure_image_to_text_preserves_caption_and_in_image_ocr(self):
        from ai.ai_extract.services.layout_extractor import SuryaExtractor, extraction_metadata

        extractor = SuryaExtractor()
        # Isolated model-output fixture: an explicit source parent owns caption.
        fig_region = NS(
            region_id="fig:1", label="picture", bbox=[100, 100, 400, 300], confidence=0.95
        )
        cap_region = NS(
            region_id="cap:1",
            parent_region_id="fig:1",
            label="figure_caption",
            bbox=[100, 310, 400, 330],
            confidence=0.98,
        )
        lines = [
            dict(region_id="fig:1", text="Driver 1", bbox=[120, 150, 200, 180]),
            dict(region_id="fig:1", text="Port EtherCAT", bbox=[220, 150, 350, 180]),
            dict(
                region_id="cap:1", text="Hình 1. Sơ đồ mạch điều khiển", bbox=[100, 310, 400, 330]
            ),
        ]
        img = Image.new("RGB", (1000, 1000), "white")
        chunks, _ = extractor._chunks_from_surya_regions(
            [fig_region, cap_region],
            lines,
            img,
            page_num=1,
            doc_id=1,
            image_path="page.png",
            image_url="/media/page.png",
            start_chunk_id=1,
        )
        fig_chunk = next(c for c in chunks if c["layout_type"] == "figure")
        self.assertIn("[Hình 1. Sơ đồ mạch điều khiển]", fig_chunk["text"])
        self.assertIn("Port EtherCAT", fig_chunk["text"])
        self.assertEqual(fig_chunk["in_image_text"], ["Driver 1", "Port EtherCAT"])
        self.assertEqual(fig_chunk["caption_text"], "Hình 1. Sơ đồ mạch điều khiển")

        meta = extraction_metadata(fig_chunk, Path("."))
        self.assertTrue(meta["display_only"])
        self.assertEqual(meta["text_source"], "visual_display_label")
        from ai.ai_extract.services.document_structure_service import build_document_structure

        tree = build_document_structure(
            [
                dict(
                    chunk_id="figure",
                    text=fig_chunk["text"],
                    layout_type="figure",
                    structure_metadata=meta,
                )
            ]
        )
        self.assertEqual(tree["leaves"][0]["text"], "")
        self.assertEqual(tree["leaves"][0]["structure_metadata"]["display_text"], fig_chunk["text"])
        self.assertEqual(meta["caption_text"], "Hình 1. Sơ đồ mạch điều khiển")
        self.assertEqual(meta["in_image_text"], ["Driver 1", "Port EtherCAT"])
        del cap_region.parent_region_id
        unlinked, _ = extractor._chunks_from_surya_regions(
            [fig_region, cap_region],
            lines,
            img,
            page_num=1,
            doc_id=1,
            image_path="page.png",
            image_url="/media/page.png",
            start_chunk_id=1,
        )
        figure = next(c for c in unlinked if c["layout_type"] == "figure")
        self.assertNotIn("caption_text", figure)
        self.assertTrue(
            any(c["layout_type"] == "figure_caption" and "Hình 1." in c["text"] for c in unlinked)
        )
