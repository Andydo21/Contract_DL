"""An LLM reviews the mentions gliner found: drops generic words and broken pieces, gives each kept one its role in
the text ("ngày sinh của Trần Thanh X") and what a stand-in name refers to ("Bên Bán" -> "PHAN VĂN Y"). It only
reviews: finding mentions stays with gliner2.5 and Contractner.

One request per document, or per part of about PART_CHARS for a long one: on contract 1000312 one request over the
whole text took 27 s against 380 s for one per clause, and only the whole text tells who "Bên Bán" is
(scratch/contractner-probe/llm_review_one.out). Qwen when its server answers, else Gemini; when neither answers the
mentions stay as gliner found them.
"""

import logging
import time

from ai.ai_summary.services import llm_service as llm
from shared.ai_provider import current, using

logger = logging.getLogger(__name__)
PART_CHARS = 20000
RETRY_WAITS = (0, 20, 60)  # seconds before each try of one provider
SYSTEM = """Bạn duyệt thực thể do một mô hình NER trích từ một văn bản pháp lý (hợp đồng hoặc luật).
Với MỖI ứng viên (theo id), trả về:
- keep: true nếu nó gọi tên MỘT thứ cụ thể: người, công ty, ngân hàng, cơ quan, địa danh, luật hoặc hệ thống pháp luật cụ thể (vd "pháp luật Bang California", "Luật Nhà ở"), văn bản/giấy tờ/phụ lục cụ thể, thuật ngữ được văn bản định nghĩa, ngày, thời hạn, số tiền, tỉ lệ, mã số/số tài khoản/số điện thoại. false nếu là danh từ chung chung (vd "cha", "tổ chức", "pháp luật", "thông báo", "nước láng giềng") hoặc mảnh chữ bị cắt vô nghĩa (vd "Bên Bán chịu", "Bản tiếng").
- role: vai trò của nó trong văn bản, ngắn gọn, lấy từ chính văn bản (vd "ngày sinh của Trần Thanh X", "số tài khoản của Bên Bán", "người thụ hưởng", "luật điều chỉnh hợp đồng"). Rỗng nếu keep=false.
- refers_to: nếu nó là tên gọi tắt/thuật ngữ thay cho MỘT ỨNG VIÊN KHÁC có tên cụ thể (vd "Bên Bán" thay cho "PHAN VĂN Y", "Công ty" thay cho "Jupiter LLC"), ghi đúng nguyên văn tên ứng viên đó; ngược lại để rỗng.
Chỉ duyệt các ứng viên đã cho, không thêm thực thể mới, không bịa."""
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["items"],
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "keep", "role", "refers_to"],
                "properties": {
                    "id": {"type": "integer"},
                    "keep": {"type": "boolean"},
                    "role": {"type": "string"},
                    "refers_to": {"type": "string"},
                },
            },
        }
    },
}


# Được gọi bởi: name_label, review_entities
def flat(name):
    """Gộp khoảng trắng thừa trong tên."""
    return " ".join(str(name or "").split())


# Được gọi bởi: review_entities
def name_label(entity):
    """Cặp (tên, nhãn) để nhận diện một thực thể."""
    return flat(entity["name"]), entity.get("label") or "?"


# Được gọi bởi: review_entities
def parts(leaves):
    """Chia tài liệu thành các phần vừa sức đọc của LLM.

    Leaves in reading order, cut into parts of at most about PART_CHARS: [(text, source ids)]."""
    out, text, ids = [], [], set()
    for leaf in leaves:
        if text and sum(map(len, text)) + len(leaf["text"]) > PART_CHARS:
            out.append(("\n".join(text), ids))
            text, ids = [], set()
        text.append(leaf["text"])
        ids.add(leaf["chunk_id"])
    return out + [("\n".join(text), ids)] if text else out


# Được gọi bởi: review_entities
def ask(user):
    """Hỏi Qwen; Qwen không chạy thì hỏi Gemini.

    (provider, answer) from Qwen when its server answers, else from Gemini."""
    errors = []
    for name in ("qwen", "gemini"):
        with using(name):
            if current() != name or (name == "qwen" and not llm.is_connected()):
                continue  # Gemini without keys falls back to Qwen in using(); Qwen down is skipped
            # Gemini answers 503 for minutes when it is overloaded (run 1000501): wait and ask again.
            for wait in RETRY_WAITS:
                time.sleep(wait)
                try:
                    return name, llm.chat_json(SYSTEM, user, SCHEMA, 12000)
                except llm.LLMError as error:
                    errors.append(f"{name}: {error}")
    raise llm.LLMError("; ".join(errors) or "no model server answers")


# Được gọi bởi: layout_service._review_entities
def review_entities(tree):
    """LLM duyệt thực thể: bỏ từ chung, gán vai trò, nối "Bên A" với tên thật.

    Drop the mentions the model judges generic or broken, set role on the rest, and give a stand-in name the
    name it refers to (refers_to). Records the outcome in knowledge_graph.llm_review.
    shortcut: one role per name in a part, and a name gliner cut in two ("Thành phố Hồ" + "Chí Minh") is judged piece
    by piece."""
    graph = tree.get("knowledge_graph") or {}
    entities = graph.get("entities") or []
    if not entities or (graph.get("llm_review") or {}).get("status") == "done":
        return
    if current() == "off":
        graph["llm_review"] = dict(status="disabled")
        return
    leaves = [leaf for leaf in tree.get("leaves") or [] if leaf.get("text") and leaf.get("chunk_id")]
    dropped, providers = set(), set()
    try:
        for text, ids in parts(leaves):
            mine = [e for e in entities if e.get("source_id") in ids and flat(e.get("name"))]
            names = list(dict.fromkeys(name_label(e) for e in mine))
            if not names:
                continue
            user = "VĂN BẢN:\n" + text + "\n\nỨNG VIÊN:\n" + "\n".join(f"{i}. {n} [{l}]" for i, (n, l) in enumerate(names))
            provider, answer = ask(user)
            providers.add(provider)
            verdict = {}  # keyed like the numbered candidates: one name can carry two labels
            for item in answer.get("items", []):
                if isinstance(item.get("id"), int) and 0 <= item["id"] < len(names):
                    verdict[names[item["id"]]] = item
            by_key, by_name = {}, {}
            for entity in mine:
                by_key.setdefault(name_label(entity), []).append(entity)
                by_name.setdefault(flat(entity["name"]), []).append(entity)
            for pair, group in by_key.items():
                item = verdict.get(pair)
                if item is None:
                    continue  # a name the model skipped stays as gliner found it
                if not item["keep"]:
                    dropped.update(id(e) for e in group)
                    continue
                target = by_name.get(flat(item.get("refers_to")))
                target_kept = target and flat(item["refers_to"]) != pair[0] and verdict.get(name_label(target[0]), {}).get("keep")
                for entity in group:
                    entity["reviewed"] = True
                    if item.get("role"):
                        entity["role"] = item["role"]
                    # An attribute only: two different names never share a graph node unless the identity stage
                    # joined them (document_graph_service.validate_prepared); a party and its role word already do.
                    if target_kept:
                        entity["refers_to"] = target[0]["name"]
                        # The key "mentioned elsewhere" groups by (clause_links), so "Bên Bán" links PHAN VĂN Y's clauses.
                        entity["refers_to_key"] = target[0].get("canonical_key")
    except llm.LLMError as error:
        # Nothing is dropped from a half-read document: mentions of the parts already read keep their roles only.
        logger.warning("Entity review unavailable: %s", error)
        graph["llm_review"] = dict(status="unavailable", error=str(error)[:300])
        return
    graph["entities"] = [e for e in entities if id(e) not in dropped]
    graph["llm_review"] = dict(status="done", providers=sorted(providers), dropped=len(dropped))
