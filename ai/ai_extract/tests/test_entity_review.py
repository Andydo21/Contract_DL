from unittest import TestCase
from unittest.mock import patch

from ai.ai_extract.services import entity_review_service as review
from ai.ai_summary.services import llm_service as llm


def tree():
    leaves = [dict(chunk_id="a", text="Bên Bán: PHAN VĂN Y, ngày sinh 07/3/1986."), dict(chunk_id="b", text="Bên Bán chịu phạt.")]
    entities = [
        dict(key="k1", name="PHAN VĂN Y", label="họ tên người", source_id="a", start=9, end=19),
        dict(key="k2", name="Bên Bán", label="thuật ngữ định nghĩa", source_id="a", start=0, end=7),
        dict(key="k3", name="07/3/1986", label="ngày tháng", source_id="a", start=31, end=40),
        dict(key="k4", name="Bên Bán chịu", label="thuật ngữ định nghĩa", source_id="b", start=0, end=12),
        dict(key="k5", name="Bên  Bán", label="thuật ngữ định nghĩa", source_id="b", start=0, end=7),
    ]
    return dict(leaves=leaves, knowledge_graph=dict(entities=entities))


ANSWER = dict(items=[
    dict(id=0, keep=True, role="Bên Bán", refers_to=""),
    dict(id=1, keep=True, role="bên bán", refers_to="PHAN VĂN Y"),
    dict(id=2, keep=True, role="ngày sinh của PHAN VĂN Y", refers_to=""),
    dict(id=3, keep=False, role="", refers_to=""),
])


@patch.object(review, "RETRY_WAITS", (0, 0))
class EntityReviewTests(TestCase):
    @patch.object(llm, "is_connected", return_value=True)
    @patch.object(llm, "chat_json", return_value=ANSWER)
    def test_drops_broken_names_sets_roles_and_joins_a_stand_in_to_its_name(self, chat, _):
        t = tree()
        review.review_entities(t)
        graph = t["knowledge_graph"]
        self.assertEqual([e["key"] for e in graph["entities"]], ["k1", "k2", "k3", "k5"])
        by = {e["key"]: e for e in graph["entities"]}
        self.assertEqual(by["k3"]["role"], "ngày sinh của PHAN VĂN Y")
        # "Bên Bán" in both blocks names the person, but stays its own node: the graph joins only names the
        # identity stage joined.
        self.assertEqual((by["k2"]["refers_to"], by["k5"]["refers_to"]), ("PHAN VĂN Y", "PHAN VĂN Y"))
        self.assertTrue(all("canonical_key" not in by[k] for k in ("k1", "k2", "k5")))
        self.assertTrue(all(e.get("reviewed") for e in graph["entities"]))
        self.assertEqual(graph["llm_review"], dict(status="done", providers=["qwen"], dropped=1))
        self.assertEqual(chat.call_count, 1)  # the whole document in one request

    @patch.object(llm, "is_connected", return_value=True)
    @patch.object(llm, "chat_json", return_value=ANSWER)
    def test_a_stand_in_carries_its_names_identity_key(self, *_):
        t = tree()
        t["knowledge_graph"]["entities"][0]["canonical_key"] = "c1"
        review.review_entities(t)
        by = {e["key"]: e for e in t["knowledge_graph"]["entities"]}
        self.assertEqual((by["k2"]["refers_to_key"], by["k5"]["refers_to_key"]), ("c1", "c1"))

    @patch.object(llm, "is_connected", return_value=True)
    def test_one_name_with_two_labels_gets_one_verdict_per_label(self, _):
        leaves = [dict(chunk_id="a", text="Hà Nội. Hà Nội.")]
        entities = [
            dict(key="k1", name="Hà Nội", label="địa danh", source_id="a", start=0, end=6),
            dict(key="k2", name="Hà Nội", label="tổ chức", source_id="a", start=8, end=14),
        ]
        t = dict(leaves=leaves, knowledge_graph=dict(entities=entities))
        answer = dict(items=[dict(id=0, keep=True, role="nơi ký", refers_to=""), dict(id=1, keep=False, role="", refers_to="")])
        with patch.object(llm, "chat_json", return_value=answer):
            review.review_entities(t)
        self.assertEqual([e["key"] for e in t["knowledge_graph"]["entities"]], ["k1"])

    @patch.dict("os.environ", GEMINI_API_KEYS="k1")
    @patch.object(llm, "is_connected", return_value=False)
    def test_gemini_answers_when_qwen_is_down(self, _):
        seen = []
        with patch.object(llm, "chat_json", side_effect=lambda *a, **k: seen.append(review.current()) or ANSWER):
            t = tree()
            review.review_entities(t)
        self.assertEqual(seen, ["gemini"])
        self.assertEqual(t["knowledge_graph"]["llm_review"]["providers"], ["gemini"])

    @patch.dict("os.environ", GEMINI_API_KEYS="")
    @patch.object(llm, "is_connected", return_value=False)
    def test_mentions_stay_when_no_model_answers(self, _):
        t = tree()
        review.review_entities(t)
        self.assertEqual(len(t["knowledge_graph"]["entities"]), 5)
        self.assertEqual(t["knowledge_graph"]["llm_review"]["status"], "unavailable")

    def test_long_documents_are_cut_into_parts(self):
        leaves = [dict(chunk_id=str(i), text="x" * 9000) for i in range(5)]
        self.assertEqual([len(ids) for _, ids in review.parts(leaves)], [2, 2, 1])

    @patch.dict("os.environ", GEMINI_API_KEYS="k1")
    @patch.object(llm, "is_connected", return_value=False)
    def test_an_overloaded_model_is_asked_again(self, _):
        replies = iter([llm.LLMError("Gemini request failed: HTTP 503"), ANSWER])
        def chat(*a, **k):
            reply = next(replies)
            if isinstance(reply, Exception):
                raise reply
            return reply
        with patch.object(llm, "chat_json", side_effect=chat):
            t = tree()
            review.review_entities(t)
        self.assertEqual(t["knowledge_graph"]["llm_review"]["status"], "done")
