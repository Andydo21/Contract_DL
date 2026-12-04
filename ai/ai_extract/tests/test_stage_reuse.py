"""A rerun keeps stored stage outputs only while the text, the schema and every earlier stage are unchanged."""

from django.test import SimpleTestCase
from ai.ai_extract.services.layout_service import get_reusable_stages
from ai.ai_extract.services.document_graph_service import infer_related_passages


def finished(**stages):
    return dict(source_fingerprint="f", pregraph_analysis=dict(status="complete"), **stages)


class StageReuseTests(SimpleTestCase):
    def test_unchanged_stages_are_reused_until_the_first_changed_one(self):
        _, reuse = get_reusable_stages(finished(), dict(source_fingerprint="f"))
        self.assertEqual(
            reuse(dict(schema="a", status="complete", x=1), "a"),
            dict(schema="a", status="complete", x=1),
        )
        self.assertIsNone(reuse(dict(schema="old", status="complete"), "new"))
        # Everything after the first stage that runs again runs again too.
        self.assertIsNone(reuse(dict(schema="b", status="complete"), "b"))

    def test_new_text_or_unfinished_pipeline_reuses_nothing(self):
        for previous, tree in (
            (finished(), dict(source_fingerprint="g")),
            (
                dict(source_fingerprint="f", pregraph_analysis=dict(status="running")),
                dict(source_fingerprint="f"),
            ),
            (None, dict(source_fingerprint="f")),
        ):
            _, reuse = get_reusable_stages(previous, tree)
            self.assertIsNone(reuse(dict(schema="a", status="complete"), "a"))

    def test_failed_stage_output_is_not_reused(self):
        _, reuse = get_reusable_stages(finished(), dict(source_fingerprint="f"))
        self.assertIsNone(reuse(dict(schema="a", status="unavailable"), "a"))

    def test_related_passages_reuse_needs_the_same_fingerprint(self):
        tree = dict(leaves=[])
        first = infer_related_passages(tree)
        self.assertTrue(infer_related_passages(tree, previous=first).get("reused"))
        self.assertFalse(
            infer_related_passages(tree, previous=dict(first, fingerprint="other")).get("reused")
        )
