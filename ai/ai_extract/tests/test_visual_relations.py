import tempfile
from pathlib import Path
from PIL import Image
from django.test import SimpleTestCase, override_settings
from ai.ai_extract.services.document_graph_service import (
    valid_bbox,
    spatial_relations,
)
from ai.ai_extract.tests.test_document_graph import fixture


@override_settings(A3_KNOWLEDGE_ENABLED=True)
class VisualRelationsTests(SimpleTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.media = override_settings(MEDIA_ROOT=self.directory.name)
        self.media.enable()
        self.addCleanup(self.media.disable)
        Image.new("RGB", (200, 100), "white").save(Path(self.directory.name) / "page.png")
        self.run, self.tree = fixture()
        for leaf in self.tree["leaves"]:
            leaf["image_path"] = "page.png"

    def test_invalid_spatial_boxes_are_rejected(self):
        for box in (
            [0, 0, 0, 1],
            [-1, 0, 20, 20],
            [0, 0, 1001, 20],
            [0, 0, float("nan"), 20],
            [False, 0, 20, 20],
        ):
            with self.assertRaises(ValueError):
                valid_bbox(box)

    def test_geometry_does_not_assert_connectivity_and_overlap_is_not_near(self):
        a = dict(key="a", bbox=[0, 0, 100, 100])
        b = dict(key="b", bbox=[50, 50, 150, 150])
        self.assertEqual(spatial_relations([a, b]), [])
        b["bbox"] = [0, 200, 100, 300]
        self.assertEqual(spatial_relations([a, b], 80), [])
        self.assertEqual({r["kind"] for r in spatial_relations([a, b], 120)}, {"ABOVE"})

    def test_diagonal_and_distant_boxes_have_no_directional_edges(self):
        a = dict(key="a", bbox=[0, 0, 100, 100])
        diagonal = dict(key="diagonal", bbox=[120, 120, 220, 220])
        far = dict(key="far", bbox=[400, 0, 500, 100])
        self.assertEqual({r["kind"] for r in spatial_relations([a, diagonal])}, {"NEAR"})
        self.assertEqual(spatial_relations([a, far]), [])
        sliver = dict(key="sliver", bbox=[120, 99, 220, 199])
        self.assertNotIn("LEFT_OF", {r["kind"] for r in spatial_relations([a, sliver])})

    def test_intervening_block_prevents_skipped_horizontal_and_vertical_links(self):
        row = [dict(key=str(i), bbox=[i * 30, 0, i * 30 + 20, 20]) for i in range(3)]
        links = {
            (r["from_key"], r["to_key"]) for r in spatial_relations(row) if r["kind"] == "LEFT_OF"
        }
        self.assertEqual(links, {("0", "1"), ("1", "2")})
        column = [dict(key=str(i), bbox=[0, i * 30, 20, i * 30 + 20]) for i in range(3)]
        links = {
            (r["from_key"], r["to_key"]) for r in spatial_relations(column) if r["kind"] == "ABOVE"
        }
        self.assertEqual(links, {("0", "1"), ("1", "2")})

    def test_local_graph_is_sparse_and_independent_of_input_order(self):
        rows = [dict(key=str(i), bbox=[i * 25, 0, i * 25 + 20, 20]) for i in range(20)]
        relations = spatial_relations(rows)
        self.assertEqual(sum(r["kind"] == "LEFT_OF" for r in relations), 19)
        degree = {r["key"]: 0 for r in rows}
        for r in relations:
            if r["kind"] == "NEAR":
                degree[r["from_key"]] += 1
                degree[r["to_key"]] += 1
        self.assertLessEqual(max(degree.values()), 2)
        self.assertEqual(relations, spatial_relations(list(reversed(rows))))

    def test_page_furniture_keeps_layout_blocks_and_neighbor_edges(self):
        from ai.ai_extract.services.document_graph_service import append_layout_edges

        leaves = [
            dict(
                chunk_id=kind,
                source_chunk_id=kind,
                layout_type=kind,
                page_number=1,
                bbox=box,
                text=kind,
                structure_metadata=dict(
                    reading_order=i, reading_order_source="surya_full_page_model"
                ),
            )
            for i, (kind, box) in enumerate(
                [
                    ("page_header", [0, 0, 100, 10]),
                    ("title", [0, 20, 100, 30]),
                    ("paragraph", [0, 40, 100, 80]),
                    ("page_footer", [0, 90, 100, 100]),
                ]
            )
        ]
        nodes = {}
        edges = []
        append_layout_edges(
            dict(leaves=leaves),
            lambda identity, **props: nodes.update({identity: props}),
            lambda a, b, kind, **props: edges.append((a, b, kind)),
        )
        self.assertIn("layout-block:1:page_header", nodes)
        self.assertIn("layout-block:1:page_footer", nodes)
        self.assertIn(("layout-block:1:title", "layout-block:1:paragraph", "NEXT"), edges)
