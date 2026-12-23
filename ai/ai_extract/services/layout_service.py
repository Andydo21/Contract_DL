"""Prepare pipeline screens and run the authorized A3 extraction workflow."""

import base64
import hashlib
import io
import logging
import math
from collections import Counter
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import requests
from PIL import Image
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from ai.ai_extract.repositories import layout_repository
from ai.ai_extract.services.contract_pipeline_service import LayoutExtractionService
from ai.legal_ai.repositories.contract_repository import contract_version
from .document_graph_service import graph_payload, page_payload
from .document_structure_service import normalize_layout
from .inference_runtime_service import PipelineProgress, read_progress
from .table_lines_service import TABLE_CELL_POLICY

# Pipeline services are imported inside the stage that uses them: some import this module back, and tests patch
# them at their source module.

logger = logging.getLogger(__name__)

# Appended to run.error_message in this order; {} is the incomplete page list.
INCOMPLETE_MESSAGES = (
    (
        "body",
        "\nBody OCR incomplete on pages: {}. Failed source regions are excluded from retrieval and entities.",
    ),
    (
        "entity",
        "\nEntity extraction incomplete on pages: {}. Source text, structure and dense index retained.",
    ),
    ("related", "\nRelated-passage retrieval unavailable; no similarity links were invented."),
    (
        "document",
        "\nDocument relation analysis incomplete; source structure and local relation proposals retained.",
    ),
    (
        "table",
        "\nPhysical table structure unresolved on pages: {}. Source text retained; candidate rows/cells were not published.",
    ),
    ("graph", "\nNeo4j index unavailable; extracted sources and vector indexes retained."),
)


# ========================================================================================
# MÀN HÌNH: xem trang đã trích xuất và tiến độ
# ========================================================================================


# Được gọi bởi: inspect_page
def image_url(path):
    """Đường dẫn web của một ảnh."""
    return f"/{settings.MEDIA_URL.strip('/')}/{path.lstrip('/')}" if path else ""


# Được gọi bởi: layout_views.page_inspector
def inspect_page(
    user,
    contract_id,
    page_number,
    version_id=None,
    graph_relation="all",
    graph_offset=0,
    graph_node=None,
    run_id=None,
):
    """Dữ liệu cho màn hình xem chi tiết một trang đã trích xuất."""
    if run_id and not str(run_id).isdecimal():
        raise ValueError("Invalid extraction run ID")
    if version_id and (not str(version_id).isdecimal()):
        raise ValueError("Version ID không hợp lệ.")
    contract = layout_repository.contract_for(user, contract_id, include_layout=False)
    version = contract_version(contract, version_id)
    run = (
        layout_repository.run_for_version(version, run_id)
        if run_id
        else layout_repository.latest_run(version, completed=True)
    )
    page = layout_repository.page_for(run, page_number)
    page.preview_url = image_url(page.image_path)
    for block in layout_repository.page_blocks(page):
        if len(block.bbox) == 4:
            x1, y1, x2, y2 = block.bbox
            block.box_style = f"left:{x1 / 10:.2f}%;top:{y1 / 10:.2f}%;width:{max(0, x2 - x1) / 10:.2f}%;height:{max(0, y2 - y1) / 10:.2f}%;"
        else:
            block.box_style = "display:none;"
    numbers = layout_repository.page_numbers(run)
    index = numbers.index(page_number)

    return dict(
        contract=contract,
        version=version,
        run=run,
        page=page,
        graph_page_fixed=True,
        graph_visualization=graph_payload(
            run, contract.pk, version.pk, page_number, graph_relation, graph_offset, graph_node
        ),
        page_visualization=page_payload(run, page),
        previous_page=numbers[index - 1] if index else None,
        next_page=numbers[index + 1] if index + 1 < len(numbers) else None,
    )


# Được gọi bởi: layout_views.api_extraction_status
def get_extraction_status(user, contract_id):
    """Trạng thái và tiến độ trích xuất, để giao diện hỏi định kỳ."""
    from . import bulk_service

    contract = layout_repository.contract_for(user, contract_id, include_layout=False)
    run = layout_repository.latest_run(contract.latest_version, status_only=True)
    if not run:
        queued = bulk_service.waiting_contract(contract.pk)
        return dict(
            success=True,
            status="QUEUED" if queued else "NOT_STARTED",
            queued=queued,
            progress=dict(stage="queued", percent=0),
        )
    identity = dict(state="not_ready")
    graph = run.status_graph or {}
    if run.status == "COMPLETED" and graph.get("status") == "ready":
        from .document_graph_service import graph_scope
        from ai.ai_extract.repositories.document_graph_repository import identity_status

        identity = identity_status(
            graph_scope(run, dict(source_fingerprint=run.status_fingerprint))
        )
    return dict(
        success=True,
        run_id=run.pk,
        status=run.status,
        pages=run.total_pages,
        error="Trích xuất gặp lỗi." if run.error_message else "",
        processing=run.status_processing or {},
        dense_status=run.dense_index_status,
        graph=graph,
        identity=identity,
        progress=read_progress(run.pk, run.status),
        queued=bulk_service.waiting_contract(contract.pk),
        risk=bulk_service.risk_job(contract.pk) if run.status == "COMPLETED" else None,
    )


# ========================================================================================
# XOÁ: dọn đồ thị, vector của hợp đồng bị xoá hoặc lần chạy cũ
# ========================================================================================


# Được gọi bởi: lúc nạp file, contract_operations_service.purge_contract
def delete_contract_indexes(contract):
    """Xoá đồ thị và vector trước khi xoá hợp đồng.

    Before a contract is deleted: drop its knowledge graph (Neo4j) and its vectors (Qdrant), so nothing of it
    can still be retrieved. It does not wait for a background extraction: only this contract's nodes and points are
    removed, and an extraction of this same contract cleans up after itself (bulk_service). Raises when a store is
    unreachable."""
    from .document_graph_service import graph_scope

    keys = [
        graph_scope(run, dict(source_fingerprint=run.reset_source_fingerprint))["key"]
        for run in layout_repository.graph_reset_runs(contract)
        if run.reset_source_fingerprint
    ]
    return delete_indexes(contract.company_id, contract.pk, keys)


# Alias kept for soft-delete/purge callers ported from Hung's CRUD branch.
purge_contract_index = delete_contract_indexes


# Được gọi bởi: delete_contract_indexes, bulk_service._clean_deleted
def delete_indexes(company_id, contract_id, keys=()):
    """Xoá đồ thị và vector của một hợp đồng.

    Drop a contract's graph and vectors; the whole-graph check runs only while no extraction holds the GPU slot."""
    from .contract_pipeline_service import delete_contract_points
    from ai.ai_extract.repositories.document_graph_repository import reset_contract_graph

    with layout_repository.workflow_slot() as idle:
        graph = reset_contract_graph(company_id, contract_id, keys, strict=idle)
        vectors = delete_contract_points(company_id, contract_id)
    return dict(graph=graph, vectors=vectors)


# Được gọi bởi: PageExtractionSession._cleanup_and_link,
#   contract_pipeline_service.LayoutExtractionService._index_plan_a_collections
def cleanup_old_run_data(run):
    """Dọn vector và văn bản của các lần trích xuất cũ.

    Retire derived indexes through the pipeline, preserving original run history."""
    from .contract_pipeline_service import prune_old_run_points

    if getattr(run, "status", None) != "COMPLETED":
        return dict(status="skipped")
    result = {}
    try:
        result["page_contexts_deleted"] = layout_repository.retire_old_page_contexts(run)
        result["vectors"] = prune_old_run_points(run)
        result["status"] = (
            "completed"
            if all(v in {"completed", "skipped", "not_created"} for v in result["vectors"].values())
            else "partial"
        )
    except Exception as error:
        result.update(status="failed", error_type=type(error).__name__)
    run.structure.setdefault("processing", {})["artifact_cleanup"] = result
    layout_repository.save_run(run, ["structure"])
    return result


# ========================================================================================
# CHẠY LẠI mà không đọc lại tệp
# ========================================================================================


# Được gọi bởi: reindex_contract_versions.Command.handle, bulk_service._run_rerun
def rebuild_vector_indexes(version_id=None, *, dense_only=False):
    """Tạo lại vector cho lần trích xuất mới nhất của mỗi phiên bản."""
    seen = set()
    for run in layout_repository.completed_runs(version_id):
        if run.version_id in seen:
            continue
        seen.add(run.version_id)
        LayoutExtractionService()._index_plan_a_collections(run, dense_only=dense_only)
        yield run


# Được gọi bởi: enrich_entity_graph, PageExtractionSession._cleanup_and_link,
#   finish_extraction_batch, bulk_service._run_job
def link_other_documents(run, progress, deferred_contract_ids=()):
    """Nối trích dẫn giữa tài liệu này và các văn bản khác.

    Citation edges to and from the other documents; a failure leaves this document's own graph intact.
    deferred_contract_ids: documents later in the same bulk rerun, which link back to this one when they run."""
    if not getattr(settings, "A3_CROSS_DOCUMENT_LINKS_ENABLED", True):
        return
    from .passage_reference_service import link_documents

    with progress.stage("cross_document_links") as details:
        try:
            details.update(link_documents(run, deferred_contract_ids=deferred_contract_ids))
        except Exception as error:
            logger.exception("Cross-document citation linking failed for run %s", run.id)
            run.structure["cross_document_links"] = dict(
                status="unavailable", error_type=type(error).__name__, links=[]
            )
            details.update(status="unavailable", error_type=type(error).__name__)
        layout_repository.save_run(run, ["structure"])


# Được gọi bởi: sync_document_graph.Command.handle, bulk_service._run_rerun
def enrich_entity_graph(run, deferred_contract_ids=()):
    """Dựng lại thực thể, quan hệ và đồ thị mà không đọc lại tệp.

    Enrich a completed source tree without redoing OCR or changing vector IDs. In a bulk rerun,
    deferred_contract_ids are the documents still waiting for their turn (see link_documents)."""
    from .document_structure_service import attach_reading_streams
    from .document_graph_service import sync_graph

    if run.status != "COMPLETED" or not run.structure.get("source_fingerprint"):
        raise ValueError("A completed source-grounded extraction is required")
    original = run.structure
    tree = deepcopy(original)
    for key in ("pregraph_analysis", "reading_analysis", "identity_resolution"):
        tree.pop(key, None)
    tree = attach_reading_streams(tree)
    run.structure = tree
    progress = PipelineProgress(run.id)
    try:
        analyze_document(run, progress, previous=original)
        with progress.stage("neo4j_entities") as details:
            graph = sync_graph(run)
            if graph["status"] != "ready":
                raise RuntimeError("Neo4j publication unavailable: " + str(graph))
            tree["graph_index"] = graph
            layout_repository.save_run(run, ["structure"])
            details.update(status="ready", nodes=graph.get("nodes"), edges=graph.get("edges"))
    except Exception:
        run.structure = original
        raise
    link_other_documents(run, progress, deferred_contract_ids)
    # Search reads its own snapshot of the tree; rebuilt headings and links reach it only when it is refreshed,
    # as a finished extraction does.
    with progress.stage("retrieval_index") as details:
        try:
            from ai.legal_ai.services.knowledge_search_service import refresh_snapshot

            refresh_snapshot(run.version)
            details.update(status="refreshed")
        except Exception as error:
            logger.exception("Retrieval snapshot refresh failed for run %s", run.id)
            details.update(status="unavailable", error_type=type(error).__name__)
    return run


# ========================================================================================
# BƯỚC ĐỌC BẢNG: đọc lại các bảng trên trang
# cắt ảnh bảng -> máy GPU đọc ô -> kiểm tra lưới -> thay chữ của khối
# ========================================================================================


TABLE_MARKUP_KEYS = (
    "table_rows",
    "table_cells",
    "table_values",
    "table_headers",
    "table_structure_status",
    "table_header_origin",
    "table_structure_review",
    "table_structure_policy",
    "table_cell_bbox_scope",
)


# Được gọi bởi: extract_page_tables
def _drop_table_markup(block, metadata):
    """Bỏ dữ liệu bảng ở khối không phải bảng.

    OCR may use HTML tables for navigation, lists or page furniture; only the layout type makes a table."""
    if any(key in metadata for key in ("table_rows", "table_cells", "table_structure_status")):
        metadata = dict(metadata)
        for key in TABLE_MARKUP_KEYS:
            metadata.pop(key, None)
        metadata["table_markup_status"] = "ignored_non_table_layout"
        block.structure_metadata = metadata


# Được gọi bởi: extract_page_tables
def _table_crop(page, block, metadata, root):
    """Cắt ảnh vùng bảng ra khỏi trang.

    PNG crop of the table region (page-image padded by 1.2% of its width): path, box, page size, crop."""
    path = (root / (metadata.get("structure_image_path") or page.image_path)).resolve()
    if not path.is_relative_to(root):
        raise ValueError("Table image outside media root")
    bbox = block.bbox
    if len(bbox) != 4 or any(not math.isfinite(float(v)) for v in bbox):
        raise ValueError("Invalid table source bbox")
    with Image.open(path) as image:
        width, height = image.size
        pad = round(width * 0.012)
        box = (
            max(0, int(width * bbox[0] / 1000) - pad),
            max(0, int(height * bbox[1] / 1000) - pad),
            min(width, int(width * bbox[2] / 1000) + pad),
            min(height, int(height * bbox[3] / 1000) + pad),
        )
        if box[2] <= box[0] or box[3] <= box[1]:
            raise ValueError("Empty table crop")
        crop = image.crop(box).convert("RGB")
    return path, box, (width, height), crop


# Được gọi bởi: _read_table_cells
def validate_table_cells(result, image_size):
    """Kiểm tra lưới ô: không hở, không chồng, không tràn ra ngoài.

    Reject holes, duplicate anchors, overlap and coordinates outside the crop."""
    rows = result["table_rows"]
    cells = result["table_cells"]
    review = result["table_structure_review"]
    if result.get("table_structure_status") != "cell_aware" or not rows or not rows[0]:
        raise ValueError("Incomplete physical table")
    height = len(rows)
    width = len(rows[0])
    if (
        height > 200
        or width > 64
        or height * width > 2048
        or len(cells) > 2048
        or review["rows"] != height
        or review["columns"] != width
        or any(len(row) != width or any(not isinstance(text, str) for text in row) for row in rows)
    ):
        raise ValueError("Invalid physical table dimensions")
    occupied = set()
    for cell in cells:
        r, c, rs, cs = (cell[k] for k in ("row", "column", "rowspan", "colspan"))
        if (
            any(type(v) is not int or v < 1 for v in (r, c, rs, cs))
            or r + rs - 1 > height
            or c + cs - 1 > width
        ):
            raise ValueError("Invalid physical table span")
        if rows[r - 1][c - 1] != cell.get("text"):
            raise ValueError("Cell text is not aligned to grid")
        bounds = cell["bbox"]
        if (
            len(bounds) != 4
            or any(not math.isfinite(float(v)) for v in bounds)
            or not 0 <= bounds[0] < bounds[2] <= image_size[0]
            or not 0 <= bounds[1] < bounds[3] <= image_size[1]
        ):
            raise ValueError("Invalid physical cell bbox")
        slots = {(a, b) for a in range(r, r + rs) for b in range(c, c + cs)}
        if occupied & slots:
            raise ValueError("Duplicate or overlapping physical cells")
        occupied.update(slots)
    if len(occupied) != height * width:
        raise ValueError("Physical grid contains holes")


# Được gọi bởi: extract_page_tables
def _read_table_cells(metadata, crop):
    """Gửi ảnh bảng sang máy GPU để đọc ô.

    Send the crop to the Surya table endpoint and check what comes back."""
    buffer = io.BytesIO()
    crop.save(buffer, format="PNG")
    blob = buffer.getvalue()
    endpoint = getattr(settings, "RAG_INFERENCE_URL", "").rstrip("/")
    if not endpoint:
        raise ValueError("Surya table endpoint unavailable")
    # The 300 dpi structure image is halved for VietOCR, which reads 150 dpi best.
    response = requests.post(
    # [TRÍCH XUẤT HỢP ĐỒNG 46] gửi ảnh bảng sang máy GPU. MỞ TỆP views/inference_views.py, hàm table_cells
        endpoint + "/rag/table_cells",
        json=dict(
            image_base64=base64.b64encode(blob).decode(),
            source_cells=metadata.get("table_cells", []),
            vietocr_scale=0.5 if metadata.get("structure_image_path") else 1.0,
        ),
        timeout=(5, 1800),
    )
    if response.status_code == 422:
        raise ValueError(str(response.json().get("detail", "Physical table unresolved"))[:300])
    response.raise_for_status()
    result = response.json()
    validate_table_cells(result, crop.size)
    proof = result.get("table_structure_review", {})
    if result.get("table_structure_policy") != TABLE_CELL_POLICY or proof.get(
        "image_size"
    ) != list(crop.size):
        raise ValueError("Table inference policy or image size mismatch")
    return result, hashlib.sha256(blob).hexdigest()


# Được gọi bởi: extract_page_tables
def _apply_table_cells(block, metadata, result, review):
    """Thay chữ của khối bằng các hàng, ô vừa đọc.

    Replace the OCR text with the physical rows; cell boxes move to page-normalized 1000 coordinates."""
    box, (width, height) = review["crop_bbox_pixels"], review["page_image_size"]
    metadata = dict(metadata, table_original_text=block.text, **result)
    metadata["table_structure_review"] = review
    block.text = "\n".join("\t".join(row) for row in result["table_rows"])
    metadata["text_source"] = "surya_table_cell_ocr"
    for cell in metadata["table_cells"]:
        x0, y0, x1, y1 = cell["bbox"]
        cell["bbox"] = [
            (box[0] + x0) * 1000 / width,
            (box[1] + y0) * 1000 / height,
            (box[0] + x1) * 1000 / width,
            (box[1] + y1) * 1000 / height,
        ]
    metadata["table_cell_bbox_scope"] = "page_normalized_1000"
    metadata.pop("table_values", None)
    metadata["table_source_text_retained"] = True
    return metadata


# Được gọi bởi: extract_page_tables
def _mark_table_unresolved(block, metadata, error):
    """Đánh dấu bảng chưa đọc được, giữ bảng Surya đọc lần đầu làm chữ của khối.

    The text keeps the rows and columns of the page OCR; no cells are published, they are unverified."""
    metadata = dict(
        metadata,
        table_original_text=block.text,
        table_structure_status="unresolved",
        table_structure_policy=TABLE_CELL_POLICY,
        table_structure_review=dict(
            status="unresolved", error_type=type(error).__name__, reason=str(error)[:300]
        ),
    )
    if metadata.get("table_rows"):
        block.text = "\n".join("\t".join(row) for row in metadata["table_rows"])
    for key in ("table_rows", "table_cells", "table_values"):
        metadata.pop(key, None)
    return metadata


# Được gọi bởi: PageExtractionSession.process_page
def extract_page_tables(page, progress):
    """Đọc lại mọi bảng trên trang.

    Reconstruct PDF tables before source persistence, NER and indexing."""
    counts = dict(completed=0, unresolved=0)
    root = Path(settings.MEDIA_ROOT).resolve()
    for block in getattr(page, "blocks", []):
        metadata = getattr(block, "structure_metadata", {}) or {}
        # Native Office tables already supply their physical cell structure.
        if metadata.get("text_source") != "surya_ocr":
            continue
        if normalize_layout(getattr(block, "layout_type", "")) != "table":
            _drop_table_markup(block, metadata)
            continue
        with progress.stage("table_cells", page=page.page_number) as details:
            try:
                path, box, (width, height), crop = _table_crop(page, block, metadata, root)
                result, digest = _read_table_cells(metadata, crop)
                # [TRÍCH XUẤT HỢP ĐỒNG 45] đọc các ô của một bảng
                review = dict(
                    result["table_structure_review"],
                    source_image_sha256=digest,
                    page_image_path=path.relative_to(root).as_posix(),
                    crop_bbox_pixels=list(box),
                    page_image_size=[width, height],
                )
                metadata = _apply_table_cells(block, metadata, result, review)
                counts["completed"] += 1
                details.update(status="cell_aware", rows=review["rows"], columns=review["columns"])
            except (OSError, ValueError, KeyError, TypeError, requests.RequestException) as error:
                metadata = _mark_table_unresolved(block, metadata, error)
                counts["unresolved"] += 1
                details.update(status="unresolved", error_type=type(error).__name__)
            block.structure_metadata = metadata
    if any(counts.values()):
        page.text = "\n\n".join(block.text for block in page.blocks)
    return counts


# ========================================================================================
# PHÂN TÍCH CẢ TÀI LIỆU, sau khi đọc xong mọi trang
# các hàm _stage_* được analyze_document gọi lần lượt
# ========================================================================================


# Được gọi bởi: extract_clauses_stage, analyze_document
def get_reusable_stages(previous, tree):
    """Dùng lại kết quả của bước không thay đổi khi chạy lại.

    A rerun keeps a stage's stored output while the source text, the stage's schema and every earlier stage are
    unchanged: rerunning after one stage changed redid the whole graph (about 40 minutes for 9 laws). Only a tree
    whose earlier pipeline finished counts; the first stage that runs again makes every later one run too."""
    previous = previous or {}
    finished = (previous.get("pregraph_analysis") or {}).get(
        "status"
    ) == "complete" and previous.get("source_fingerprint") == tree.get("source_fingerprint")
    state = dict(changed=not finished)

    def reuse(stored, current_schema):
        if (
            state["changed"]
            or not stored
            or stored.get("schema") != current_schema
            or stored.get("status") not in ("complete", "empty")
        ):
            state["changed"] = True
            return None
        return deepcopy(stored)

    return previous, reuse


# Được gọi bởi: analyze_document
def _stage_reading(run, progress):
    """Bước chuẩn bị thứ tự đọc của tài liệu."""
    from .document_structure_service import prepare_reading

    tree = run.structure
    with progress.stage("pregraph_source_reading", pages=run.total_pages) as details:
        prepare_reading(run)
        if tree["reading_analysis"]["status"] != "complete":
            raise RuntimeError(
                "Surya source reading preparation incomplete before graph publication"
            )
        details.update(
            status=tree["reading_analysis"]["status"],
            sources=len(tree["reading_analysis"]["source_ids"]),
            source_order_preserved=True,
            new_reading_edges=0,
            provider="surya_source",
            semantic_review="disabled",
        )
        layout_repository.save_run(run, ["structure"])


# Được gọi bởi: analyze_document
def _stage_entities(run, progress, reuse, stored_graph):
    """Bước tìm thực thể trong toàn tài liệu.

    Every document gets its entities, stored per clause (replace_clause_entities). Laws link to one another
    through the state bodies and legal terms they share; a contract links to no other document. Returns legal."""
    from .gliner_entity_service import extract_graph_entities, ENTITY_SCHEMA, CONTRACT_ENTITY_SCHEMA
    from ai.ai_extract.repositories.extraction_repository import is_legal_document

    tree = run.structure
    with progress.stage(
        "whole_document_entities", pages=run.total_pages, provider="gliner"
    ) as details:
        legal = is_legal_document(run.version)
        contract = not legal
        knowledge = reuse(stored_graph, CONTRACT_ENTITY_SCHEMA if contract else ENTITY_SCHEMA)
        details.update(reused=knowledge is not None)
        knowledge = knowledge or extract_graph_entities(tree, contract=contract)
        # [TRÍCH XUẤT HỢP ĐỒNG 71] TÌM THỰC THỂ: tên người, tổ chức, dự án (GLiNER2)
        if knowledge["status"] not in {"complete", "empty"}:
            raise RuntimeError(
                "Whole-document entity extraction incomplete: " + str(knowledge["errors"])
            )
        tree["knowledge_graph"] = knowledge
        details.update(
            status=knowledge["status"],
            entities=len(knowledge["entities"]),
            sources_completed=len(knowledge["source_coverage"]["completed_ids"]),
        )
        layout_repository.save_run(run, ["structure"])
    return legal


# Được gọi bởi: analyze_document
def _stage_identity(run, progress, reuse, previous, contract):
    """Bước gộp hoặc tách các thực thể trùng tên."""
    from .gliner_identity_classifier import (
        resolve_identities,
        MODEL_ID as IDENTITY_MODEL,
        PREGRAPH_IDENTITY_SCHEMA,
        CONTRACT_IDENTITY_SCHEMA,
        SCHEMA as CLASSIFIER_SCHEMA,
    )

    tree = run.structure
    with progress.stage(
        "pregraph_identity", pages=run.total_pages, model=IDENTITY_MODEL
    ) as details:
        stored = previous.get("identity_resolution") or {}
        result = reuse(
            stored if stored.get("classifier_schema") == CLASSIFIER_SCHEMA else None,
            CONTRACT_IDENTITY_SCHEMA if contract else PREGRAPH_IDENTITY_SCHEMA,
        )
        details.update(reused=result is not None)
        if result is None:
            result = resolve_identities(run, tree, contract=contract)
            # [TRÍCH XUẤT HỢP ĐỒNG 77] GỘP TÊN TRÙNG: các tên có cùng chỉ một đối tượng không (GLiNER2)
        else:
            tree["identity_resolution"] = result
        details.update(
            status=result["status"],
            mentions=result["mentions"],
            linked=result["linked"],
            unresolved=result["unresolved"],
            canonical_entities=result["canonical_entities"],
        )
        layout_repository.save_run(run, ["structure"])


# Được gọi bởi: extract_clauses_stage, analyze_document
def _review_entities(run):
    """Bước LLM duyệt thực thể rồi đánh dấu tên quá phổ biến.

    LLM review of entity candidates, then mark names too common to link; saved with the run."""
    from .contract_clause_service import mark_common_names
    from .entity_review_service import review_entities

    if settings.A3_ENTITY_REVIEW_ENABLED:
        review_entities(run.structure)
        # [TRÍCH XUẤT HỢP ĐỒNG 90] DUYỆT THỰC THỂ: bỏ từ chung chung, ghi vai trò (Qwen). Xong thì quay lại analyze_document
    mark_common_names(run.structure)
    layout_repository.save_run(run, ["structure"])


# Được gọi bởi: analyze_document, finish_extraction_batch
def extract_clauses_stage(run, progress, previous=None):
    """Bước tách điều khoản và duyệt thực thể.

    Run GLiNER2 clause extraction and the LLM entity review for one run (usable standalone in batch Phase 2)."""
    from .contract_clause_service import prepare_contract_clauses, SCHEMA as CLAUSE_SCHEMA

    tree = run.structure
    previous, reuse = get_reusable_stages(previous, tree)
    with progress.stage("contract_clauses", pages=run.total_pages, provider="gliner") as details:
        try:
            clauses = reuse(previous.get("contract_clauses"), CLAUSE_SCHEMA)
            details.update(reused=clauses is not None)
            if clauses is None:
                clauses = prepare_contract_clauses(tree, run.version)
                # [TRÍCH XUẤT HỢP ĐỒNG 83] TÁCH ĐIỀU KHOẢN và lưu vào PostgreSQL (GLiNER2)
            else:
                tree["contract_clauses"] = clauses
        except Exception as error:
            logger.exception("Contract clause extraction failed for run %s", run.id)
            clauses = tree["contract_clauses"] = dict(
                status="unavailable", clauses=[], parties=[], error_type=type(error).__name__
            )
        details.update(
            status=clauses["status"],
            clauses=len(clauses["clauses"]),
            parties=len(clauses["parties"]),
        )
        _review_entities(run)
        # [TRÍCH XUẤT HỢP ĐỒNG 89] bước duyệt lại thực thể
    return clauses


# Được gọi bởi: _stage_headings
def _refresh_clause_entities(run, clauses, details):
    """Cập nhật thực thể của từng điều khoản trong database."""
    from ai.ai_extract.repositories.extraction_repository import replace_clause_entities

    entities = (run.structure.get("knowledge_graph") or {}).get("entities", [])
    details.update(clause_entities=replace_clause_entities(run.version, clauses["clauses"], entities))


# Được gọi bởi: analyze_document
def _stage_headings(run, progress, reuse, previous):
    """Bước tìm tiêu đề phần, chương, mục và dựng lại cây mục.

    Parts, chapters and sections from multilingual GLiNER2, articles from the clause split; a failure keeps
    the tree as the layout built it."""
    from ai.ai_extract.repositories.extraction_repository import update_clause_contents
    from .document_structure_service import RANK, find_headings, SCHEMA as HEADING_SCHEMA
    from .document_structure_service import apply_heading_hierarchy

    tree = run.structure
    with progress.stage("heading_hierarchy", pages=run.total_pages, provider="gliner2") as details:
        stored = reuse(previous.get("heading_hierarchy"), HEADING_SCHEMA)
        details.update(reused=stored is not None)
        tree.pop("heading_hierarchy", None)
        clauses = tree.get("contract_clauses") or {}
        if stored is not None:
            # The copied tree already holds these headings; refresh clause entities when entities changed.
            tree["heading_hierarchy"] = stored
            if clauses.get("status") == "complete":
                _refresh_clause_entities(run, clauses, details)
            details.update(status="complete")
        else:
            try:
                headings = find_headings(tree)
                # [TRÍCH XUẤT HỢP ĐỒNG 92] TÌM TIÊU ĐỀ: phần, chương, mục (GLiNER2)
                apply_heading_hierarchy(tree, headings, RANK)
                details.update(
                    status="complete", headings=dict(Counter(h[0] for h in headings.values()))
                )
                clauses = tree.get("contract_clauses") or {}
                if clauses.get("status") == "complete":
                    # The stored clauses were written before the heading lines left the articles' ends.
                    details.update(
                        clause_rows_updated=update_clause_contents(run.version, clauses["clauses"])
                    )
                    _refresh_clause_entities(run, clauses, details)
                tree["heading_hierarchy"] = dict(schema=HEADING_SCHEMA, status="complete")
            except Exception as error:
                logger.exception("Heading hierarchy failed for run %s", run.id)
                details.update(status="unavailable", error_type=type(error).__name__)
        layout_repository.save_run(run, ["structure"])


# Được gọi bởi: analyze_document
def _stage_layout_references(run, progress, reuse, stored_graph, legal):
    """Bước nối tham chiếu tới bảng, hình, chú thích.

    Table, figure, footnote and numberless references via GLiNER2 label-matching v7; clause numbers are linked
    in the next stage. A failure keeps the document."""
    from .gliner_entity_service import (
        enrich_layout_references,
        CONTRACT_LAYOUT_REFERENCE_SCHEMA,
        LAYOUT_REFERENCE_SCHEMA,
    )

    tree = run.structure
    with progress.stage("layout_references", pages=run.total_pages, provider="gliner2") as details:
        knowledge = tree.get("knowledge_graph") or {}
        # A contract's own schema also re-reads one stored before its clause headings were reference targets.
        stored = reuse(
            stored_graph.get("layout_references"),
            LAYOUT_REFERENCE_SCHEMA if legal else CONTRACT_LAYOUT_REFERENCE_SCHEMA,
        )
        details.update(reused=stored is not None)
        try:
            result = (
                dict(
                    document_relations=stored,
                    source_relations=deepcopy(stored_graph.get("source_relations", [])),
                )
                if stored is not None
                else enrich_layout_references(tree, knowledge, clauses=not legal)
                # [TRÍCH XUẤT HỢP ĐỒNG 97] THAM CHIẾU tới bảng, hình, chú thích (GLiNER2)
            )
            report = result["document_relations"]
            tree["knowledge_graph"] = dict(
                knowledge, source_relations=result["source_relations"], layout_references=report
            )
        except Exception as error:
            logger.exception("Layout references failed for run %s", run.id)
            report = dict(
                status="unavailable",
                error_type=type(error).__name__,
                accepted_reference_relations=0,
            )
            tree["knowledge_graph"] = dict(knowledge, layout_references=report)
        details.update(status=report["status"], references=report["accepted_reference_relations"])
        layout_repository.save_run(run, ["structure"])


# Được gọi bởi: analyze_document
def _stage_document_references(run, progress, reuse, stored_graph, legal):
    """Bước nối tham chiếu "khoản 2 Điều 5" tới điều khoản trong tài liệu."""
    from .passage_reference_service import (
        attach_document_references,
        SCHEMA as REFERENCE_SCHEMA,
    )

    tree = run.structure
    with progress.stage(
        "document_references", pages=run.total_pages, provider="gliner2"
    ) as details:
        references = reuse(stored_graph.get("document_relations"), REFERENCE_SCHEMA) if legal else None
        details.update(reused=references is not None)
        if references is None:
            references = attach_document_references(tree, legal=legal)
            # [TRÍCH XUẤT HỢP ĐỒNG 102] THAM CHIẾU kiểu "khoản 2 Điều 5" trong văn bản luật; hợp đồng bỏ qua vì đã nối ở bước trên. Xong thì quay lại finish
        else:
            tree["knowledge_graph"]["document_relations"] = references
        details.update(
            status=references["status"], references=references["accepted_reference_relations"]
        )
        layout_repository.save_run(run, ["structure"])


# Được gọi bởi: analyze_document, _index_dense_stage
def build_related_passages(run, progress, previous=None):
    """Tìm và lưu các đoạn có nội dung liên quan với nhau."""
    from .document_graph_service import infer_related_passages

    with progress.stage("related_passages", pages=run.total_pages, provider="bge") as details:
        try:
            run.structure["related_passages"] = infer_related_passages(
            # [TRÍCH XUẤT HỢP ĐỒNG 113] tìm và chọn các cặp đoạn liên quan
                run.structure,
                candidate_limit=getattr(settings, "A3_RELATED_PASSAGE_CANDIDATES", 5),
                link_limit=getattr(settings, "A3_RELATED_PASSAGE_LIMIT", 2),
                min_logit=getattr(settings, "A3_RELATED_PASSAGE_MIN_LOGIT", 0.0),
                previous=previous,
            )
        except Exception as error:
            run.structure["related_passages"] = dict(
                status="unavailable",
                links=[],
                error_type=type(error).__name__,
                semantics="content_similarity_navigation_only",
            )
        details.update(
            status=run.structure["related_passages"]["status"],
            links=len(run.structure["related_passages"]["links"]),
        )
    proof = run.structure.get("pregraph_analysis")
    if proof is not None and "related_passages" not in proof["stages"]:
        proof["stages"].append("related_passages")
    layout_repository.save_run(run, ["structure"])


# Được gọi bởi: enrich_entity_graph, PageExtractionSession.finish, finish_extraction_batch
def analyze_document(
    run, progress, *, defer_related_passages=False, previous=None, skip_clauses=False
):
    """Phân tích cả tài liệu theo thứ tự: thực thể, trùng tên, điều khoản, tiêu đề, tham chiếu."""
    from .document_graph_service import PREGRAPH_PIPELINE_SCHEMA

    tree = run.structure
    if not tree.get("source_fingerprint"):
        raise ValueError("Original whole-document source fingerprint is required")
    previous, reuse = get_reusable_stages(previous, tree)
    stored_graph = previous.get("knowledge_graph") or {}
    tree["graph_index"] = dict(status="analysis_pending")
    tree["entity_index"] = dict(status="DISABLED", points=0, reason="entity_embeddings_removed")
    for key in ("pregraph_analysis", "identity_resolution", "knowledge_graph", "related_passages"):
        tree.pop(key, None)
    _stage_reading(run, progress)
    # [TRÍCH XUẤT HỢP ĐỒNG 69] tính lại thứ tự đọc khi đã đủ mọi trang
    legal = _stage_entities(run, progress, reuse, stored_graph)
    # [TRÍCH XUẤT HỢP ĐỒNG 70] bước tìm thực thể
    _stage_identity(run, progress, reuse, previous, contract=not legal)
    # [TRÍCH XUẤT HỢP ĐỒNG 76] bước xử lý các tên trùng nhau
    if not skip_clauses:
        extract_clauses_stage(run, progress, previous=previous)
        # [TRÍCH XUẤT HỢP ĐỒNG 82] bước tách điều khoản
    elif not legal:
        _review_entities(run)
    _stage_headings(run, progress, reuse, previous)
    # [TRÍCH XUẤT HỢP ĐỒNG 91] bước tìm tiêu đề và dựng lại cây mục
    _stage_layout_references(run, progress, reuse, stored_graph, legal)
    # [TRÍCH XUẤT HỢP ĐỒNG 96] bước nối tham chiếu tới bảng, hình
    _stage_document_references(run, progress, reuse, stored_graph, legal)
    # [TRÍCH XUẤT HỢP ĐỒNG 101] bước nối tham chiếu tới điều khoản
    related = getattr(settings, "A3_RELATED_PASSAGES_ENABLED", True)
    if related and not defer_related_passages:
        build_related_passages(run, progress, previous.get("related_passages"))
    elif not related:
        tree["related_passages"] = dict(status="disabled", links=[])
    tree["pregraph_analysis"] = dict(
        schema=PREGRAPH_PIPELINE_SCHEMA,
        status="complete",
        source_fingerprint=tree["source_fingerprint"],
        stages=["surya_source_reading"]
        + ["whole_document_entities", "same_name_context_identity"]
        + ["contract_clauses", "layout_references", "document_references"]
        + (["related_passages"] if related and not defer_related_passages else []),
        disabled_stages=[],
        graph_used_as_analysis_input=False,
    )
    return tree


# ========================================================================================
# ========================================================================================


# Được gọi bởi: PageExtractionSession.process_page
def _ocr_gaps(records):
    """Đếm các vùng không đọc được chữ.

    Per-page counts of regions whose OCR failed or stayed unreadable."""
    metas = [record.get("structure_metadata") or {} for record in records]
    visual_states = [m["visual_ocr_status"] for m in metas if m.get("visual_ocr_status")]
    return dict(
        visual_ocr=dict(
            regions=len(visual_states),
            failed=visual_states.count("failed"),
            unreadable=sum(v in {"unreadable", "partial", "unresolved"} for v in visual_states),
        ),
        body_ocr_failed_regions=sum(
            not m.get("visual_depth") and m.get("ocr_status") in {"failed", "rejected", "unresolved"}
            for m in metas
        ),
    )


# Được gọi bởi: PageExtractionSession.finish, finish_extraction_batch
def _disable_graphs(run):
    """Đặt đồ thị về rỗng trước khi bước phân tích cả tài liệu điền vào."""
    run.structure["knowledge_graph"] = dict(
        status="disabled",
        provider="source_layout",
        entities=[],
        relations=[],
        source_relations=[],
        errors=[],
    )
    run.structure["visual_graph"] = dict(
        status="disabled", images=[], objects=[], relations=[], text_links=[]
    )


# Được gọi bởi: PageExtractionSession.finish, finish_extraction_batch
def _index_dense_stage(run, session):
    """Bước tạo vector, rồi nối các đoạn liên quan nếu chưa có."""
    run.dense_index_status = "RUNNING"
    session._save_progress("indexing_dense")
    with session.progress.stage(
        "dense_index", pages=run.total_pages, chunks=len(run.structure.get("leaves", []))
    ) as details:
        dense = LayoutExtractionService.index_dense(run)
        # [TRÍCH XUẤT HỢP ĐỒNG 104] TẠO VECTOR cho từng đoạn, ghi vào Qdrant (BGE-M3)
        dense.apply_to(run)
        details.update(status=dense.status, points=dense.indexed_count)
    if (
        getattr(settings, "A3_RELATED_PASSAGES_ENABLED", True)
        and "related_passages" not in run.structure
    ):
        build_related_passages(run, session.progress)
        # [TRÍCH XUẤT HỢP ĐỒNG 112] ĐOẠN LIÊN QUAN: nối các đoạn có nội dung gần nhau


# Được gọi bởi: PageExtractionSession.finish, finish_extraction_batch
def _finalize_graph_stage(run, session, sync_graph, link_cross_documents=False):
    """Bước đưa đồ thị vào Neo4j và kết thúc lần trích xuất."""
    session.page_states = (run.structure.get("processing") or {}).get("pages", [])
    session.expected_pages = (run.structure.get("processing") or {}).get("pages_total")
    session._save_progress("publishing_graph")
    with session.progress.stage(
        "neo4j_final",
        pages=run.total_pages,
        chunks=len(run.structure.get("leaves", [])),
        structure_review={},
    ) as details:
        run.structure["graph_index"] = sync_graph(run)
        # [TRÍCH XUẤT HỢP ĐỒNG 118] GHI ĐỒ THỊ: đưa node và quan hệ vào Neo4j (sync_graph trong document_graph_service.py)
        details.update(status=run.structure["graph_index"]["status"])
    session.finalize_graph(link_cross_documents=link_cross_documents)
    # [TRÍCH XUẤT HỢP ĐỒNG 132] ghi trạng thái cuối, dọn dữ liệu lượt cũ


# Được gọi bởi: finish_extraction_batch,
#   contract_pipeline_service.LayoutExtractionService._extract_version,
#   contract_pipeline_service.LayoutExtractionService._resume_graph_publication
class PageExtractionSession:
    """Một lượt trích xuất đang chạy: xử lý từng trang, rồi phân tích cả tài liệu khi đọc xong."""

    def __init__(self, run, *, force_ocr=False):
        """Theo dõi một lượt trích xuất: trang đã xong, trang lỗi, tiến độ."""
        self.run = run
        self.force_ocr = force_ocr
        self.page_states = []
        self.progress = PipelineProgress(run.pk)
        self.expected_pages = None
        self.records = []
        self.failed_pages = []
        self.completed_pages = set()

    def __enter__(self):
        """Cho phép dùng với lệnh with."""
        return self

    def __exit__(self, *exc):
        """Không nuốt lỗi khi ra khỏi lệnh with."""
        return False

    # Được gọi bởi: contract_pipeline_service.LayoutExtractionService._extract_version
    def start_page_image(self, page_number, image_path, width, height, *, total_pages=None):
        """Lưu ảnh trang và đánh dấu trang bắt đầu được đọc."""
        if page_number in self.completed_pages or any(
            s["page_number"] == page_number for s in self.page_states
        ):
            raise ValueError("Duplicate extraction page")
        if any(s.get("structure") == "RUNNING" for s in self.page_states):
            raise RuntimeError("Finish the previous page first")
        relative = (
            Path(image_path).resolve().relative_to(Path(settings.MEDIA_ROOT).resolve()).as_posix()
        )
        layout_repository.persist_rendered_page(self.run, page_number, relative, width, height)
        self.expected_pages = total_pages or self.expected_pages
        self.progress.emit(
            "render",
            "completed",
            page=page_number,
            total_pages=self.expected_pages,
            width=width,
            height=height,
        )
        self.page_states.append(
            dict(page_number=page_number, structure="RUNNING", graph="PENDING", dense="DEFERRED")
        )
        self._save_progress("pages")

    # Được gọi bởi: contract_pipeline_service.LayoutExtractionService._extract_version
    def fail_page(self, page_number, error):
        """Ghi nhận một trang lỗi rồi đọc tiếp các trang khác."""
        self.failed_pages.append(
            dict(page_number=page_number, stage="surya", error_type=type(error).__name__)
        )
        state = next(s for s in self.page_states if s["page_number"] == page_number)
        state.update(structure="FAILED", graph="SKIPPED", error_type=type(error).__name__)
        self._save_progress("pages")
        self.progress.emit(
            "page",
            "failed_continuing",
            page=page_number,
            total_pages=self.expected_pages,
            error_type=type(error).__name__,
        )

    # Được gọi bởi: contract_pipeline_service.LayoutExtractionService._extract_version
    def process_page(self, page):
        """Xử lý một trang vừa đọc: đọc bảng, lưu khối chữ, dựng cây mục."""
        from ai.ai_extract.services.document_structure_service import analyze_document_structure

        if page.page_number in self.completed_pages:
            raise ValueError("Duplicate extraction page")
        run = self.run
        table_counts = extract_page_tables(page, self.progress)
        # [TRÍCH XUẤT HỢP ĐỒNG 44] ĐỌC BẢNG: đọc chữ từng ô của các bảng trong trang
        records = self._persist_page(page)
        # [TRÍCH XUẤT HỢP ĐỒNG 55] LƯU TRANG và các khối chữ vào PostgreSQL
        state = next((s for s in self.page_states if s["page_number"] == page.page_number), None)
        if state is None:
            state = dict(page_number=page.page_number, dense="DEFERRED")
            self.page_states.append(state)
        with self.progress.stage(
            "structure", page=page.page_number, total_pages=self.expected_pages
        ) as details:
            run.structure = analyze_document_structure(self.records, run.version.contract.title)
            # [TRÍCH XUẤT HỢP ĐỒNG 60] CÂY MỤC TẠM: dựng từ các trang đã đọc
            details.update(
                status=run.structure["structure_status"], chunks=len(run.structure["leaves"])
            )
        state.update(
            structure=run.structure["structure_status"],
            entities="DEFERRED_UNTIL_ALL_PAGES",
            graph="DEFERRED_UNTIL_ANALYSIS",
            dense="DEFERRED",
        )
        state["table_cells"] = table_counts
        state.update(_ocr_gaps(records))
        run.total_pages += 1
        run.total_blocks += len(page.blocks)
        run.structure["graph_index"] = dict(
            status="analysis_pending",
            reason="Whole-document reading and entity identity must finish before Neo4j publication",
        )
        self._save_progress("pages")
        self.progress.emit(
            "page",
            "completed",
            page=page.page_number,
            total_pages=self.expected_pages,
            blocks=len(page.blocks),
            graph=state["graph"],
            dense="DEFERRED",
        )
        self.completed_pages.add(page.page_number)

    # Được gọi bởi: PageExtractionSession.process_page
    def _persist_page(self, page):
        """Lưu một trang vào database."""
        layout_repository.ensure_write_connection()
        with transaction.atomic():
            records, _ = layout_repository.persist_pages(
            # [TRÍCH XUẤT HỢP ĐỒNG 56] lưu trang và các khối trong một transaction
                self.run, SimpleNamespace(pages=[page]), incremental=True, cumulative=False
            )
        self.records.extend(records)
        return records

    # Được gọi bởi: _index_dense_stage, _finalize_graph_stage,
    #   PageExtractionSession.start_page_image, PageExtractionSession.fail_page,
    #   PageExtractionSession.process_page, PageExtractionSession._close_failed,
    #   PageExtractionSession.finish, PageExtractionSession.finalize_graph,
    #   contract_pipeline_service.LayoutExtractionService._extract_version
    def _save_progress(self, phase):
        """Lưu trạng thái từng trang và bước đang chạy."""
        self.run.structure["processing"] = dict(
            phase=phase,
            pages=self.page_states,
            force_ocr=self.force_ocr,
            pages_total=self.expected_pages,
            dense_policy="after_complete_structure",
            failed_pages=list(self.failed_pages),
            table_structure_incomplete_pages=[
                s["page_number"]
                for s in self.page_states
                if s.get("table_cells", {}).get("unresolved")
            ],
            global_relations="PENDING" if phase == "pages" else phase,
        )
        layout_repository.save_run(
            self.run,
            [
                "structure",
                "total_pages",
                "total_blocks",
                "dense_index_status",
                "dense_points_count",
                "dense_index_error",
            ],
        )

    # Được gọi bởi: PageExtractionSession.finish
    def _close_failed(self, message, phase, graph_index=None, **event):
        """Kết thúc lần trích xuất ở trạng thái lỗi, không xuất đồ thị.

        A run whose OCR failed keeps its rendered pages but publishes no graph."""
        run = self.run
        if graph_index:
            run.structure["graph_index"] = dict(status=graph_index)
        run.status = "FAILED"
        run.error_message = message
        run.completed_at = timezone.now()
        self._save_progress(phase)
        layout_repository.save_run(run, ["status", "error_message", "completed_at"])
        self.progress.emit("pipeline", "partial", failed_pages=self.failed_pages, **event)

    # Được gọi bởi: contract_pipeline_service.LayoutExtractionService._extract_version
    def finish(self):
        """Đọc hết các trang thì phân tích cả tài liệu, tạo vector và đồ thị; có trang lỗi thì dừng."""
        from .document_graph_service import sync_graph

        run = self.run
        if not self.records and self.failed_pages:
            self._close_failed(
                "OCR failed on every page; rendered pages retained.", "finished", pages=0
            )
            return
        if self.failed_pages:
            self._close_failed(
                "OCR incomplete; final graph was not published. Failed pages: "
                + ",".join(str(p["page_number"]) for p in self.failed_pages),
                "incomplete_ocr_no_graph",
                graph_index="incomplete_ocr",
                graph="not_published",
            )
            return
        self._save_progress("finalizing")
        # Only the whole-document pass extracts entities and relations.
        _disable_graphs(run)
        if getattr(settings, "A3_KNOWLEDGE_ENABLED", False):
            if getattr(settings, "A3_ENTITY_PROVIDER", "disabled") != "gliner":
                raise RuntimeError(
                    "The current whole-document pipeline requires the configured GLiNER provider"
                )
            analyze_document(run, self.progress, defer_related_passages=True)
            # [TRÍCH XUẤT HỢP ĐỒNG 68] phân tích cả tài liệu: thực thể, điều khoản, tiêu đề, tham chiếu
            for state in self.page_states:
                state["entities"] = run.structure["knowledge_graph"]["status"]
            self._save_progress("analysis_complete_before_graph")
        # Dense text uses the completed source hierarchy.
        _index_dense_stage(run, self)
        # [TRÍCH XUẤT HỢP ĐỒNG 103] bước tạo vector
        _finalize_graph_stage(run, self, sync_graph, link_cross_documents=True)
        # [TRÍCH XUẤT HỢP ĐỒNG 117] bước tạo đồ thị và kết thúc

    # Được gọi bởi: PageExtractionSession.finalize_graph
    def _processing_gaps(self):
        """Ghi lại những trang còn thiếu chữ hoặc thực thể.

        Record which pages are incomplete in `processing`; returns the lists the error message needs."""
        processing = self.run.structure["processing"]
        structure = self.run.structure
        visual = [
            s["page_number"]
            for s in self.page_states
            if s.get("visual_ocr", {}).get("failed") or s.get("visual_ocr", {}).get("unreadable")
        ]
        body = [s["page_number"] for s in self.page_states if s.get("body_ocr_failed_regions")]
        entity = [
            s["page_number"]
            for s in self.page_states
            if s.get("entities") in {"partial", "unavailable"}
        ]
        processing["visual_ocr_incomplete_pages"] = visual
        processing["body_ocr_incomplete_pages"] = body
        processing["entity_incomplete_pages"] = entity
        relations = processing["global_relations"] = dict(
            graph=structure.get("graph_index", {}).get("status"),
            knowledge=structure.get("knowledge_graph", {}).get("status"),
            visual=structure.get("visual_graph", {}).get("status"),
        )
        relations["document_relations"] = structure.get("knowledge_graph", {}).get(
            "document_relations", {}
        )
        related = structure.get("related_passages", {})
        relations["related_passages"] = {k: v for k, v in related.items() if k != "links"}
        relations["structure_review"] = {}
        return visual, body, entity, related.get("status") in {"unavailable", "partial"}

    # Được gọi bởi: _finalize_graph_stage,
    #   contract_pipeline_service.LayoutExtractionService._resume_graph_publication
    def finalize_graph(self, *, link_cross_documents=True):
        """Kết thúc lần trích xuất: ghi trạng thái, cảnh báo và dọn dữ liệu cũ.

        Finish a prepared run, including one resumed after graph publication failure."""
        run = self.run
        if (
            getattr(settings, "A3_KNOWLEDGE_ENABLED", False)
            and run.structure["graph_index"]["status"] != "ready"
        ):
            run.status = "FAILED"
            run.error_message = "Prepared graph could not be published: " + str(
                run.structure["graph_index"]
            )
            run.completed_at = timezone.now()
            self._save_progress("graph_publication_failed")
            layout_repository.save_run(run, ["status", "error_message", "completed_at"])
            self.progress.emit(
                "pipeline", "graph_publication_failed", graph=run.structure["graph_index"]
            )
            return
        self._save_progress("finished")
        visual_missing, body_missing, entity_missing, related_missing = self._processing_gaps()
        run.status = "FAILED" if self.failed_pages else "COMPLETED"
        # [TRÍCH XUẤT HỢP ĐỒNG 133] XONG: đánh dấu COMPLETED (hoặc FAILED nếu có trang lỗi)
        if self.failed_pages:
            run.error_message = (
                "OCR incomplete on pages: "
                + ", ".join(str(p["page_number"]) for p in self.failed_pages)
                + ". Successful pages retained; rerun reuses completed OCR cache."
            )
        elif visual_missing:
            run.error_message = (
                "Visual-region OCR incomplete on pages: "
                + ", ".join(map(str, visual_missing))
                + ". Readable text retained; failed requests retry on rerun, unreadable crops remain marked."
            )
        graph_ready = run.structure["graph_index"]["status"] == "ready"
        document_missing = run.structure.get("knowledge_graph", {}).get(
            "document_relations", {}
        ).get("status") in {"partial", "unavailable"}
        table_missing = run.structure["processing"].get("table_structure_incomplete_pages", [])
        gaps = dict(
            body=body_missing,
            entity=entity_missing,
            related=related_missing,
            document=document_missing,
            table=table_missing,
            graph=not graph_ready,
        )
        for key, message in INCOMPLETE_MESSAGES:
            if gaps[key]:
                pages = ", ".join(map(str, gaps[key])) if isinstance(gaps[key], list) else ""
                run.error_message = (getattr(run, "error_message", "") + message.format(pages)).strip()
        run.completed_at = timezone.now()
        layout_repository.save_run(run, ["structure", "status", "error_message", "completed_at"])
        self._cleanup_and_link(graph_ready, link_cross_documents)
        indexes_ready = graph_ready and run.dense_index_status == "COMPLETED"
        if self.failed_pages:
            outcome = "partial"
        elif visual_missing or any(gaps[key] for key in ("body", "entity", "document", "related", "table")):
            outcome = "completed_with_source_warnings"
        else:
            outcome = "completed" if indexes_ready else "completed_with_index_errors"
        self.progress.emit(
            "pipeline",
            outcome,
            pages=run.total_pages,
            blocks=run.total_blocks,
            indexes_ready=indexes_ready,
            dense=run.dense_index_status,
            graph=run.structure["graph_index"]["status"],
        )

    # Được gọi bởi: PageExtractionSession.finalize_graph
    def _cleanup_and_link(self, graph_ready, link_cross_documents):
        """Dọn dữ liệu cũ, nối với văn bản khác và làm mới chỉ mục tìm kiếm."""
        from .document_graph_service import cleanup_old_run_graphs

        run = self.run
        with self.progress.stage("neo4j_cleanup") as details:
            details.update(cleanup_old_run_graphs(run))
        if link_cross_documents and graph_ready and run.status == "COMPLETED":
            link_other_documents(run, self.progress)
        with self.progress.stage("artifact_cleanup") as details:
            details.update(cleanup_old_run_data(run))
        if run.status == "COMPLETED":
            with self.progress.stage("retrieval_index"):
                from ai.legal_ai.services.knowledge_search_service import refresh_snapshot

                refresh_snapshot(run.version)


# Được gọi bởi: bulk_service._run_staged_extract
def finish_extraction_batch(runs, *, on_phase=None):
    """Làm các bước sau khi đọc chữ cho cả lô, lần lượt từng pha.

    Finish OCR-completed runs stage-by-stage so each GPU model loads once per batch."""
    from .document_graph_service import sync_graph

    active = []
    errors = {}
    for run in runs:
        _disable_graphs(run)
        active.append((run, PageExtractionSession(run)))

    def linkable(run):
        return (
            run.status == "COMPLETED"
            and (run.structure.get("graph_index") or {}).get("status") == "ready"
        )

    def later_in_batch(run):
        # Each pair of the batch is linked once, by the later document, which links both directions.
        index = next(i for i, (r, _) in enumerate(active) if r is run)
        return {r.version.contract_id for r, _ in active[index + 1 :] if linkable(r)} - {
            run.version.contract_id
        }

    knowledge = getattr(settings, "A3_KNOWLEDGE_ENABLED", False)
    for phase, fn in (
        ("clauses", lambda r, s: knowledge and extract_clauses_stage(r, s.progress)),
        (
            "analysis",
            lambda r, s: knowledge
            and analyze_document(r, s.progress, defer_related_passages=True, skip_clauses=True),
        ),
        ("dense", _index_dense_stage),
        ("graph", lambda r, s: _finalize_graph_stage(r, s, sync_graph)),
        (
            "cross_links",
            lambda r, s: linkable(r)
            and link_other_documents(r, s.progress, deferred_contract_ids=later_in_batch(r)),
        ),
    ):
        survivors = []
        for run, session in active:
            if on_phase:
                on_phase(run, phase)
            try:
                fn(run, session)
                survivors.append((run, session))
            except Exception as error:
                errors[run.pk] = error
                run.status = "FAILED"
                run.error_message = str(error)
                run.completed_at = timezone.now()
                layout_repository.save_run(run, ["status", "error_message", "completed_at"])
        active = survivors
    return errors
