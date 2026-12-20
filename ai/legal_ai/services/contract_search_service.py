"""Retrieve and answer against one authorized contract version using A3."""

from ai.ai_extract.services.document_structure_service import structure_for_version
import time
from ai.retrieval.retrieval import source_excerpt
from ai.ai_extract.services.contract_pipeline_service import retrieve_hybrid, review_contract
from ai.legal_ai.repositories import contract_repository, knowledge_repository
from .search_job_service import reserve_search, finish_search, update_progress
from .errors import KnowledgeError
from .search_evidence_service import matched_structure_nodes, EXPERT_INSTRUCTION
from .knowledge_answer_service import generate_checked_answer, needs_source_images


COMPARE_QUERY = "So sánh hợp đồng với các quy định và thủ tục pháp lý"
COMPARE_INSTRUCTION = (
    "Sources with evidence_kind contract_under_review are the contract, in any language; sources with evidence_kind legal_provision are stored Vietnamese law. "
    "For each requested part, state what the cited law requires and whether the contract meets it, conflicts with it or does not mention it, citing the contract passage when it says something. "
    "Say a contract is silent only after reading all its passages. Report a conflict only against a mandatory rule, not a default the parties may change. "
    "Say so when a provision may not govern this contract, when the contract chooses another law, or when legal_status or legal_note limits the conclusion. Use no legal knowledge outside the sources."
)
CONTRACT_KNOWLEDGE_INSTRUCTION = (
    "Sources with evidence_kind contract_under_review are passages from the contract currently being reviewed; "
    "other sources come from the stored knowledge base (legal provisions, procedures, expert opinions, and other authorized documents). "
    "Answer the user question about this contract by grounding in both the contract passages and the relevant knowledge base sources, "
    "clearly distinguishing what the contract states versus what the law or knowledge base requires or advises. "
    "If the knowledge base has no applicable provision or conflicts with the contract, state that explicitly. Use no knowledge outside the sources."
)


# ========================================================================================
# LUỒNG 1: hỏi về hợp đồng, dùng cả hợp đồng và kho tài liệu
# ========================================================================================


# Được gọi bởi: answer_with_knowledge
def _contract_review_sources(version, tree, title, query=None):
    """Lấy các đoạn của hợp đồng đang xem: theo câu hỏi nếu có, không thì lấy cả hợp đồng."""
    from ai.ai_extract.services.contract_clause_service import source_text

    if query:
        retrieved, _ = retrieve_hybrid(query, tree, version)
        if retrieved:
            return [
                dict(
                    item,
                    evidence_kind="contract_under_review",
                    source_role="contract",
                    version_id=version.pk,
                    document_id=f"contract-version-{version.pk}",
                    original_name=title,
                    expansion_reason="query_match",
                )
                for item in retrieved
            ]
    text, placed = source_text(tree)
    if not text.strip():
        raise KnowledgeError("Không đọc được nội dung tài liệu. Hãy chạy lại Trích xuất AI.")
    readable = {identity for _, _, identity in placed}
    return [
        dict(
            leaf,
            evidence_kind="contract_under_review",
            source_role="contract",
            version_id=version.pk,
            document_id=f"contract-version-{version.pk}",
            original_name=title,
            expansion_reason="query_match",
        )
        for leaf in tree["leaves"]
        if leaf["chunk_id"] in readable
    ]


# Được gọi bởi: search_job_service._process_job
def answer_with_knowledge(receipt, corpus="knowledge"):
    """Trả lời câu hỏi về một hợp đồng, dùng cả hợp đồng đó và kho tài liệu.

    Answer a user question about the selected contract using both the contract and the knowledge base."""
    from .knowledge_search_service import search_knowledge

    version = receipt.version
    if contract_repository.completed_extraction_run(version) is None:
        raise KnowledgeError("Tài liệu chưa được trích xuất. Hãy bấm Trích xuất AI trước khi hỏi.")
    title = version.contract.title
    tree = structure_for_version(version, contract_repository.version_sources(version), title)
    sources = _contract_review_sources(version, tree, title, query=receipt.query)
    result = search_knowledge(
        receipt.user,
        receipt.query,
        generate=True,
        existing_receipt=receipt,
        corpus=corpus,
        contract=dict(
            sources=sources, instruction=CONTRACT_KNOWLEDGE_INSTRUCTION, require_knowledge=False
        ),
    )
    return dict(result, contract_id=version.contract_id, version_id=version.pk)


# ========================================================================================
# LUỒNG 2: so hợp đồng với luật
# ========================================================================================


# Được gọi bởi: search_job_service._process_job
def compare_with_law(receipt):
    """So sánh hợp đồng với luật: Qwen đọc hợp đồng, đặt câu hỏi, rồi tìm luật và trả lời.

    Worker entry. Qwen reads the contract and plans the questions; retrieval and the checked answer are the usual ones."""
    from ai.ai_extract.services.contract_clause_service import source_text
    from ai.ai_extract.services.contract_pipeline_service import plan_legal_questions
    from .knowledge_search_service import search_knowledge

    version = receipt.version
    if contract_repository.completed_extraction_run(version) is None:
        raise KnowledgeError(
            "Tài liệu chưa được trích xuất. Hãy bấm Trích xuất AI trước khi so sánh."
        )
    title = version.contract.title
    tree = structure_for_version(version, contract_repository.version_sources(version), title)
    text, placed = source_text(tree)
    if not text.strip():
        raise KnowledgeError("Không đọc được nội dung tài liệu. Hãy chạy lại Trích xuất AI.")
    update_progress(receipt, "planning_questions")
    planning = plan_legal_questions(title, text)
    readable = {identity for _, _, identity in placed}
    sources = [
        dict(
            leaf,
            evidence_kind="contract_under_review",
            source_role="contract",
            version_id=version.pk,
            document_id=f"contract-version-{version.pk}",
            original_name=title,
            expansion_reason="query_match",
        )
        for leaf in tree["leaves"]
        if leaf["chunk_id"] in readable
    ]
    result = search_knowledge(
        receipt.user,
        receipt.query,
        generate=True,
        existing_receipt=receipt,
        corpus="legal",
        planning=planning,
        contract=dict(sources=sources, instruction=COMPARE_INSTRUCTION),
    )
    return dict(result, contract_id=version.contract_id, version_id=version.pk)


# ========================================================================================
# LUỒNG 3: tìm trong nội dung một hợp đồng
# ========================================================================================


# Được gọi bởi: search_contract
def _question_and_version(contract, data):
    """Kiểm tra câu hỏi gửi lên và chọn phiên bản hợp đồng cần tìm."""
    if not isinstance(data.get("query"), str) or not data["query"].strip():
        raise ValueError("Cần câu hỏi dạng chuỗi.")
    if data.get("mode") == "whole_contract" and data.get("generate") is not True:
        raise ValueError(
            "Rà soát toàn bộ cần bật tổng hợp Qwen; tra cứu thường không đọc hết nguồn."
        )
    version = contract_repository.contract_version(contract, data.get("version_id"))
    if version is None:
        raise ValueError("Hợp đồng chưa có phiên bản.")
    return data["query"].strip(), version


# Được gọi bởi: search_contract
def _find_contract_sources(query, tree, version, generate):
    """Tách câu hỏi (nếu cần trả lời) rồi tìm các đoạn liên quan trong hợp đồng, đánh số E1, E2…"""
    planning = {}
    if generate:
        from ai.ai_extract.services.contract_pipeline_service import plan_retrieval_questions

        planning = plan_retrieval_questions(query)
    questions = planning.get("queries")
    citations, coverage = (
        retrieve_hybrid(query, tree, version, queries=questions)
        if questions
        else retrieve_hybrid(query, tree, version)
    )
    if planning:
        parts = planning.get("answer_parts", [])
        coverage["query_planning"] = planning
        coverage["answer_parts"] = parts
        coverage["requested_parts"] = [p["question"] for p in parts] or questions
    for index, citation in enumerate(citations, 1):
        citation["text_is_excerpt"] = False
        citation["evidence_id"] = f"E{index}"
    return citations, coverage, planning


# Được gọi bởi: search_contract
def _review_whole_contract(query, tree, receipt):
    """Cho Qwen đọc hết hợp đồng theo từng phần rồi trả lời; trả về (câu trả lời, nguồn, phạm vi đã đọc)."""
    from ai.ai_extract.services.contract_pipeline_service import request_qwen

    update_progress(receipt, "reviewing_document")
    reviewed, status, citation_check, citations, coverage = review_contract(
        query, tree, request_qwen
    )
    answer = dict(
        answer=reviewed or source_excerpt(citations),
        generation_status=status,
        citation_check=citation_check,
        generation_calls=coverage.get("generation_calls", []),
        qwen_outputs=coverage.get("qwen_outputs", []),
        generation_diagnostics={"state": status},
    )
    return answer, citations, coverage


# Được gọi bởi: search_contract
def _answer_from_citations(query, citations, coverage, planning, receipt):
    """Cho Qwen trả lời từ các đoạn tìm được, có kiểm tra trích dẫn và con số."""
    from ai.ai_extract.services.contract_pipeline_service import request_qwen

    payload = dict(
        query=query,
        evidence=citations,
        coverage=coverage,
        use_images=needs_source_images(planning, citations),
    )
    if any(c.get("evidence_kind") == "expert_opinion" for c in citations):
        payload["expert_policy"] = EXPERT_INSTRUCTION
    generated = generate_checked_answer(
        payload,
        request_model=request_qwen,
        progress=lambda stage: update_progress(receipt, stage),
    )
    return {
        key: generated[key]
        for key in (
            "answer",
            "answer_text",
            "answer_source_ids",
            "answer_quotes",
            "answer_notes",
            "generation_status",
            "citation_check",
            "generation_calls",
            "qwen_outputs",
            "generation_diagnostics",
        )
        if key in generated
    }


# Được gọi bởi: knowledge_worker.process_one, knowledge_views.ask, knowledge_views.search_contract
def search_contract(user, contract_id, data, existing_receipt=None):
    """Hỏi đáp trong một hợp đồng: tìm các đoạn liên quan rồi cho Qwen trả lời nếu được yêu cầu."""
    from ai.ai_extract.services.contract_pipeline_service import QwenGatewayError
    from ai.ai_extract.services.document_graph_service import tree_payload

    contract = contract_repository.get_visible_contract(user, contract_id)
    started = time.perf_counter()
    query, version = _question_and_version(contract, data)
    generate = data.get("generate") is True
    receipt = existing_receipt
    try:
        if receipt is None:
            receipt = reserve_search(user, query, version, generate)
        elif (receipt.user_id, receipt.version_id, receipt.query) != (user.pk, version.pk, query):
            raise ValueError("Search job scope mismatch.")
        if receipt is None:
            raise KnowledgeError("Đã đạt giới hạn tra cứu; thử lại sau một phút.", 429)
        update_progress(receipt, "retrieving", documents_total=1)
        records = contract_repository.version_sources(version)
        tree = structure_for_version(version, records, contract.title)
        citations, coverage, planning = _find_contract_sources(query, tree, version, generate)
        found = bool(citations)
        matched_nodes = matched_structure_nodes(
            tree, citations, version, contract_repository.completed_extraction_run(version)
        )
        retrieval_ms = round((time.perf_counter() - started) * 1000, 2)
        answer = dict(
            answer=source_excerpt(citations)
            if found
            else "Chưa tìm thấy bằng chứng trong phiên bản hợp đồng này. Hãy chạy trích xuất tài liệu hoặc bổ sung câu hỏi.",
            generation_status="source_excerpt" if found else "abstained",
            citation_check={"valid": False, "scope": "identifier_validation_only"},
            generation_calls=[],
            qwen_outputs=[],
            generation_diagnostics={"state": "insufficient_evidence" if generate else "not_requested"},
        )
        whole_document = (
            data.get("mode") == "whole_contract"
            or planning.get("intent", {}).get("scope") == "whole_document"
        )
        # Generation is opt-in so missing gateway config cannot trigger a legacy external call.
        if generate and tree["leaves"] and (found or whole_document):
            try:
                if whole_document:
                    written, citations, coverage = _review_whole_contract(query, tree, receipt)
                else:
                    written = _answer_from_citations(query, citations, coverage, planning, receipt)
                answer.update(written)
            except (QwenGatewayError, KeyError, TypeError) as error:
                answer["generation_diagnostics"] = {
                    "state": "gateway_unavailable",
                    "error_type": type(error).__name__,
                }
        generation_calls = answer.pop("generation_calls")
        result = dict(
            answer,
            success=True,
            structure_visualization=tree_payload(tree, contract.pk, version.pk),
            retrieval_trace=dict(
                streams=coverage.get("retrieval_streams", {}),
                selected=[
                    dict(
                        evidence_id=c["evidence_id"],
                        chunk_id=c["chunk_id"],
                        source_id=c.get("source_chunk_id"),
                        reason=c.get("expansion_reason", "review_batch"),
                        heading_path=c.get("heading_path", []),
                    )
                    for c in citations
                ],
                generation_calls=generation_calls,
                generation_status=answer["generation_status"],
            ),
            citations=citations,
            context_coverage=coverage,
            quality_gate=dict(
                accepted=found, scope="source_availability_not_semantic_verification"
            ),
            structure_outline=[
                {k: n[k] for k in ("id", "parent_id", "kind", "title")} for n in tree["nodes"]
            ],
            matched_nodes=matched_nodes,
            contract_id=contract.pk,
            version_id=version.pk,
            retrieval_latency_ms=retrieval_ms,
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
            score_kind="retrieval_ranking_not_accuracy",
            search_id=receipt.pk,
            expert_handoff_recommended=not found,
            evidence_sources=[
                dict(
                    chunk_id=r["chunk_id"],
                    source_location=r["source_location"],
                    text=r["text"][:180],
                )
                for r in records
            ],
        )
        finish_search(receipt, result)
        return result
    finally:
        if receipt and receipt.status == "RUNNING":
            receipt.status = "FAILED"
            knowledge_repository.save_search(receipt, "status")
