"""Read extraction runs, page blocks and contract files; persist A3 extraction results."""

import logging
from contextlib import contextmanager
from decimal import Decimal
from threading import Event, Thread, local

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.db.models.fields.json import KeyTextTransform, KeyTransform

from ai.ai_extract.models import (
    LayoutExtractionRun,
    LayoutExtractionPage,
    LayoutExtractionBlock,
    LegalDocument,
    RetrievalSnapshot,
)
from ai.legal_ai.repositories.contract_repository import visible_contracts
from contract.contracts.models import Contract, ContractContext

WORKFLOW_LOCK_KEY = 1093870915
WORKFLOW_HEARTBEAT_SECONDS = 20
_workflow_state = local()


# ========================================================================================
# KHOÁ GPU và kết nối database
# ========================================================================================


# Được gọi bởi: sync_document_graph.Command.handle,
#   contract_pipeline_service.LayoutExtractionService.extract_version, layout_service.delete_indexes
@contextmanager
def workflow_slot():
    """Khoá để mỗi lúc chỉ một lượt trích xuất dùng GPU.

    Serialize extraction/identity on the shared GPU; crashes release the lease.

    Use a dedicated transaction, which also works behind transaction-pooling
    proxies; session advisory locks are unsafe with that pooling mode.
    """
    from django.db import connections  # lazy: tests patch django.db.connections

    database = connections["default"]
    if database.vendor != "postgresql":
        yield True
        return
    ready, stop = Event(), Event()
    state = dict(acquired=False, error=None)

    def maintain_lease():
        # This thread owns the connection from creation through close; Django
        # connections are never shared concurrently across threads.
        lease = None
        try:
            lease = database.copy(alias="a3_workflow_lease")
            lease.settings_dict = dict(
                lease.settings_dict,
                OPTIONS=dict(
                    lease.settings_dict.get("OPTIONS", {}),
                    connect_timeout=5,
                    keepalives=1,
                    keepalives_idle=10,
                    keepalives_interval=5,
                    keepalives_count=2,
                    tcp_user_timeout=10000,
                ),
            )
            lease.set_autocommit(False)
            with lease.cursor() as cursor:
                cursor.execute("SET LOCAL idle_in_transaction_session_timeout = '0'")
                cursor.execute("SET LOCAL statement_timeout = '5s'")
                cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", [WORKFLOW_LOCK_KEY])
                state["acquired"] = bool(cursor.fetchone()[0])
            ready.set()
            if state["acquired"]:
                while not stop.wait(WORKFLOW_HEARTBEAT_SECONDS):
                    with lease.cursor() as cursor:
                        cursor.execute("SELECT 1")
        except Exception as error:
            state["error"] = error
            ready.set()
        finally:
            # A lost connection during cleanup cannot turn already committed
            # extraction results into a spurious API/batch failure.
            if lease is not None:
                try:
                    lease.rollback()
                except Exception:
                    logging.getLogger(__name__).warning(
                        "Workflow lease rollback unavailable; closing connection", exc_info=True
                    )
                finally:
                    try:
                        lease.close()
                    except Exception:
                        logging.getLogger(__name__).warning(
                            "Workflow lease close failed", exc_info=True
                        )

    thread = Thread(target=maintain_lease, name="a3-workflow-lease", daemon=True)
    previous = getattr(_workflow_state, "active", None)
    thread.start()
    try:
        if not ready.wait(15):
            raise TimeoutError("Workflow lease acquisition timed out")
        if state["error"] is not None:
            raise state["error"]
        if state["acquired"]:
            _workflow_state.active = state
        yield state["acquired"]
    finally:
        _workflow_state.active = previous
        stop.set()
        thread.join(timeout=15)


# Được gọi bởi: save_run, persist_rendered_page, contract_clause_service.prepare_contract_clauses,
#   layout_service.PageExtractionSession._persist_page
def ensure_write_connection():
    """Nối lại PostgreSQL nếu kết nối đã hết hạn trong lúc chờ mô hình.

    Reconnect an idle PostgreSQL connection before starting a write unit.

    OCR/model requests can outlive a pooled SSL connection. Never reconnect
    inside a transaction or replay a write whose commit result is unknown.
    """
    state = getattr(_workflow_state, "active", None)
    if state and state.get("error") is not None:
        raise RuntimeError("Workflow lease lost; refusing further writes") from state["error"]
    from django.db import connections  # lazy: tests patch django.db.connections

    database = connections["default"]
    if database.vendor != "postgresql" or database.in_atomic_block:
        return
    if database.connection is not None and not database.is_usable():
        database.close()
    database.ensure_connection()


# ========================================================================================
# HỢP ĐỒNG, người dùng, văn bản luật
# ========================================================================================


# Được gọi bởi: bulk_service.cancel_extraction, bulk_service.start,
#   layout_service.get_extraction_status, layout_service.inspect_page
def contract_for(user, contract_id, *, include_layout=True):
    """Lấy hợp đồng mà người dùng được xem, có thể kèm trang và khối chữ."""
    rows = visible_contracts(user)
    if include_layout:
        rows = rows.prefetch_related(
            "versions__files", "versions__layout_extraction_runs__pages__blocks"
        )
    return rows.get(pk=contract_id)


# Được gọi bởi: bulk_service._run_job
def contracts_by_ids(contract_ids):
    """Lấy các hợp đồng của một job theo mã.

    The contracts of a bulk job, by id."""
    return {
        contract.pk: contract for contract in Contract.objects.filter(pk__in=list(contract_ids))
    }


# Được gọi bởi: bulk_service._clean_deleted, bulk_service._skip_gone_item
def contract_exists(contract_id):
    """Hợp đồng còn tồn tại không."""
    return Contract.objects.filter(pk=contract_id).exists()


# Được gọi bởi: bulk_service._run_risk, bulk_service._run_summary,
#   bulk_service.analyze_after_extraction, ai_service_client.search_for_user
def user_by_id(user_id):
    """Lấy người dùng theo mã."""
    return get_user_model().objects.get(pk=user_id)


# Được gọi bởi: contract_pipeline_service.LayoutExtractionService._extract_version
def latest_file(version):
    """Tệp tải lên mới nhất của phiên bản."""
    return version.files.order_by("-uploaded_at").first()


# Được gọi bởi: bulk_service.analyze_after_extraction, bulk_service.start,
#   passage_reference_service.link_documents
def is_legal_contract(contract_id):
    """Tài liệu này có phải văn bản pháp luật không.

    A document marked as a legal text; any other stored document is a contract."""
    return LegalDocument.objects.filter(contract_id=contract_id).exists()


# Được gọi bởi: passage_reference_service.library
def legal_contract_ids(contract_ids):
    """Lọc ra những mã tài liệu là văn bản pháp luật."""
    return set(
        LegalDocument.objects.filter(contract_id__in=list(contract_ids)).values_list(
            "contract_id", flat=True
        )
    )


# Được gọi bởi: bulk_service.analyze_after_extraction
def has_risk_analysis(version):
    """Phiên bản đã có phân tích rủi ro chưa."""
    return version.ai_analyses.exclude(model_name="N/A").exists()


# ========================================================================================
# TÌM lần trích xuất
# ========================================================================================


# Được gọi bởi: admin.LegalDocumentAdmin.latest_run, admin.extraction_label, bulk_service._run_item,
#   contract_pipeline_service.LayoutExtractionService._extract_version,
#   contract_pipeline_service.expand_retrieval_context,
#   contract_pipeline_service.retrieve_hybrid_candidates,
#   document_structure_service.structure_for_version, layout_service.get_extraction_status,
#   layout_service.inspect_page, analysis_service.analyze_contract,
#   administration_service._legal_row
def latest_run(version, completed=False, *, status_only=False):
    """Lần trích xuất mới nhất; completed=True thì chỉ lấy lần đã hoàn tất."""
    if not version:
        return None
    if completed and not status_only:
        cached = getattr(version, "_prefetched_objects_cache", {}).get("layout_extraction_runs")
        if cached is not None:
            return next((run for run in cached if run.status == "COMPLETED"), None)
    rows = version.layout_extraction_runs
    if status_only:
        # Polling must not download the full OCR/model traces or old page trees.
        rows = rows.defer("structure").annotate(
            status_graph=KeyTransform("graph_index", "structure"),
            status_processing=KeyTransform("processing", "structure"),
            status_fingerprint=KeyTextTransform("source_fingerprint", "structure"),
        )
    return rows.filter(status="COMPLETED").first() if completed else rows.first()


# Được gọi bởi: layout_service.inspect_page
def run_for_version(version, run_id):
    """Lấy một lần trích xuất của phiên bản theo mã."""
    return version.layout_extraction_runs.get(pk=run_id)


# Được gọi bởi: contract_pipeline_service.LayoutExtractionService._index_plan_a_collections
def indexed_run(run):
    """Đọc lại lần trích xuất kèm hợp đồng để tạo chỉ mục."""
    return LayoutExtractionRun.objects.select_related("version__contract").get(pk=run.pk)


# Được gọi bởi: bulk_service._run_job, bulk_service._run_rerun
def run_with_contract(run_id):
    """Lấy lần trích xuất kèm phiên bản và hợp đồng.

    The run with its version and contract; raises LayoutExtractionRun.DoesNotExist."""
    return LayoutExtractionRun.objects.select_related("version__contract").get(pk=run_id)


# Được gọi bởi: export_layout_relation_dataset.Command.handle
def first_completed_run(version_id):
    """Lần trích xuất hoàn tất gần nhất của phiên bản."""
    return LayoutExtractionRun.objects.filter(version_id=version_id, status="COMPLETED").first()


# Được gọi bởi: sync_document_graph.Command.handle
def completed_run(run_id, **scope):
    """Lấy một lần trích xuất đã hoàn tất.

    A completed run with its contract, optionally limited to a version / company."""
    return (
        LayoutExtractionRun.objects.select_related("version__contract")
        .filter(pk=run_id, status="COMPLETED", **scope)
        .first()
    )


# Được gọi bởi: layout_service.rebuild_vector_indexes
def completed_runs(version_id=None):
    """Duyệt các lần trích xuất hoàn tất theo từng lô, để tốn ít bộ nhớ."""
    rows = (
        LayoutExtractionRun.objects.filter(status="COMPLETED")
        .select_related("version__contract")
        .order_by("-started_at", "-pk")
    )
    if version_id:
        rows = rows.filter(version_id=version_id)
    # Transaction-pooled Postgres connections cannot retain named cursors
    # across fetches. Keyset batches use ordinary queries and bounded memory.
    cursor = None
    while True:
        query = (
            rows
            if cursor is None
            else rows.filter(
                Q(started_at__lt=cursor.started_at)
                | Q(started_at=cursor.started_at, pk__lt=cursor.pk)
            )
        )
        batch = list(query[:10])
        if not batch:
            return
        yield from batch
        cursor = batch[-1]


# Được gọi bởi: passage_reference_service.library
def latest_company_runs(company_id, exclude_contract_id=None):
    """Lần trích xuất mới nhất của từng tài liệu trong một công ty.

    The newest completed run of each document of one company, for linking documents to each other."""
    rows = (
        LayoutExtractionRun.objects.filter(
            status="COMPLETED", version__contract__company_id=company_id
        )
        .select_related("version__contract")
        .order_by("pk")
    )
    if exclude_contract_id is not None:
        rows = rows.exclude(version__contract_id=exclude_contract_id)
    latest = {}
    for run in rows:
        latest[run.version.contract_id] = run
    return list(latest.values())


# Được gọi bởi: layout_service.delete_contract_indexes
def graph_reset_runs(contract):
    """Các lần trích xuất của hợp đồng, dùng khi xoá đồ thị."""
    return (
        LayoutExtractionRun.objects.filter(version__contract=contract)
        .select_related("version__contract")
        .defer("structure")
        .annotate(reset_source_fingerprint=KeyTextTransform("source_fingerprint", "structure"))
    )


# ========================================================================================
# GHI lần trích xuất, trang và khối chữ
# ========================================================================================


# Được gọi bởi: contract_pipeline_service.LayoutExtractionService._extract_version
def create_run(version, pipeline_name):
    """Tạo một lần trích xuất mới ở trạng thái RUNNING."""
    return LayoutExtractionRun.objects.create(
        version=version, pipeline_name=pipeline_name, status="RUNNING"
    )


# Được gọi bởi: sync_document_graph.Command.handle,
#   contract_pipeline_service.LayoutExtractionService._extract_version,
#   contract_pipeline_service.LayoutExtractionService._index_plan_a_collections,
#   extraction_service.ClauseExtractService.extract_version,
#   layout_service.PageExtractionSession._close_failed,
#   layout_service.PageExtractionSession._save_progress,
#   layout_service.PageExtractionSession.finalize_graph, layout_service._review_entities,
#   layout_service._stage_document_references, layout_service._stage_entities,
#   layout_service._stage_headings, layout_service._stage_identity,
#   layout_service._stage_layout_references, layout_service._stage_reading,
#   layout_service.build_related_passages, layout_service.cleanup_old_run_data,
#   layout_service.enrich_entity_graph, layout_service.finish_extraction_batch,
#   layout_service.link_other_documents
def save_run(run, fields):
    """Lưu các trường được nêu của lần trích xuất."""
    ensure_write_connection()
    run.save(update_fields=fields)


# Được gọi bởi: layout_service.PageExtractionSession.start_page_image
def persist_rendered_page(run, page_number, image_path, width, height):
    """Lưu ảnh trang trước khi đọc chữ.

    Persist the rendered page before Surya detects source blocks."""
    ensure_write_connection()
    return LayoutExtractionPage.objects.create(
        run=run, page_number=page_number, image_path=image_path, width=width, height=height
    )


# Được gọi bởi: layout_service.PageExtractionSession._persist_page
@transaction.atomic
def persist_pages(run, result, *, incremental=False, cumulative=True):
    """Lưu các trang và khối chữ vừa đọc vào database."""
    contexts = []
    new_records = []
    total_blocks = 0
    for page_result in result.pages:
        defaults = dict(
            width=page_result.width,
            height=page_result.height,
            image_path=page_result.image_path,
            extracted_text=page_result.text,
        )
        if incremental:
            page, created = LayoutExtractionPage.objects.update_or_create(
            # [TRÍCH XUẤT HỢP ĐỒNG 57] LƯU TRANG (bảng LayoutExtractionPage); đọc lại trang cũ thì xoá khối cũ
                run=run, page_number=page_result.page_number, defaults=defaults
            )
            # Retrying a page replaces its derived blocks instead of appending
            # a second OCR copy. Other pages and historical runs are untouched.
            if not created:
                page.blocks.all().delete()
        else:
            page = LayoutExtractionPage.objects.create(
                run=run, page_number=page_result.page_number, **defaults
            )
        blocks = [
            LayoutExtractionBlock(
                page=page,
                block_order=block.order,
                layout_type=block.layout_type,
                text=block.text,
                bbox=block.bbox,
                structure_metadata=getattr(block, "structure_metadata", {}),
                confidence=Decimal(str(round(max(0.0, min(1.0, block.confidence)), 4))),
            )
            for block in page_result.blocks
        ]
        LayoutExtractionBlock.objects.bulk_create(blocks)
        # [TRÍCH XUẤT HỢP ĐỒNG 58] LƯU CÁC KHỐI (bảng LayoutExtractionBlock), mỗi khối một dòng, mã đoạn là block:<id>
        new_records.extend(
            dict(
                chunk_id=f"block:{block.pk}",
                text=block.text,
                page_number=page.page_number,
                bbox=block.bbox,
                layout_type=block.layout_type,
                image_path=page.image_path,
                structure_metadata=block.structure_metadata,
            )
            for block in blocks
        )
        total_blocks += len(blocks)
        contexts.append(
            ContractContext(
                version=run.version,
                context_type="raw_text",
                source=f"plan-a:page:{page_result.page_number}",
                content=page_result.text,
                relevance_score=Decimal("1.00") if page_result.text else Decimal("0.00"),
            )
        )
    contexts_query = ContractContext.objects.filter(
        version=run.version, context_type="raw_text", source__startswith="plan-a:page:"
    )
    if incremental:
        contexts_query = contexts_query.filter(source__in=[c.source for c in contexts])
    contexts_query.delete()
    ContractContext.objects.bulk_create(contexts)
    # [TRÍCH XUẤT HỢP ĐỒNG 59] lưu chữ cả trang (bảng ContractContext). Xong thì quay lại process_page (layout_service.py)
    if not cumulative:
        return new_records, total_blocks
    records = [
        dict(
            chunk_id=f"block:{block.pk}",
            text=block.text,
            page_number=page.page_number,
            bbox=block.bbox,
            layout_type=block.layout_type,
            image_path=page.image_path,
            structure_metadata=block.structure_metadata,
        )
        for page in run.pages.prefetch_related("blocks").order_by("page_number")
        for block in page.blocks.all()
    ]
    return records, total_blocks


# Được gọi bởi: layout_service.cleanup_old_run_data
def retire_old_page_contexts(run):
    """Xoá văn bản cũ theo trang khi đã có bản trích xuất mới hoàn tất.

    Remove obsolete page contexts only after a newer complete source exists."""
    if (
        run.status != "COMPLETED"
        or LayoutExtractionRun.objects.filter(
            version_id=run.version_id, pk__gt=run.pk, status__in=["RUNNING", "COMPLETED"]
        ).exists()
    ):
        return 0
    sources = [
        f"plan-a:page:{number}" for number in run.pages.values_list("page_number", flat=True)
    ]
    deleted, _ = (
        ContractContext.objects.filter(
            version_id=run.version_id, context_type="raw_text", source__startswith="plan-a:page:"
        )
        .exclude(source__in=sources)
        .delete()
    )
    return deleted


# Được gọi bởi: bulk_service._stop_cancelled
def fail_running_runs(contract_ids, message):
    """Chuyển các lần chạy dở sang FAILED khi job bị dừng.

    A stopped job leaves its runs RUNNING: close them so the page offers to extract again."""
    return LayoutExtractionRun.objects.filter(
        version__contract_id__in=contract_ids, status="RUNNING"
    ).update(status="FAILED", error_message=message)


# Được gọi bởi: apps.AiExtractConfig.ready
def mark_snapshots_dirty(**lookup):
    """Đánh dấu bản chỉ mục tìm kiếm đã cũ, cần làm mới."""
    return RetrievalSnapshot.objects.filter(**lookup).update(dirty=True)


# ========================================================================================
# ĐỌC trang và khối chữ
# ========================================================================================


# Được gọi bởi: layout_service.inspect_page
def page_for(run, page_number):
    """Một trang của lần trích xuất, kèm các khối chữ."""
    return LayoutExtractionPage.objects.prefetch_related("blocks").get(
        run=run, page_number=page_number
    )


# Được gọi bởi: document_graph_service.page_payload, layout_service.inspect_page
def page_blocks(page):
    """Các khối chữ của trang."""
    return list(page.blocks.all())


# Được gọi bởi: layout_service.inspect_page
def page_numbers(run):
    """Danh sách số trang của lần trích xuất."""
    return list(run.pages.order_by("page_number").values_list("page_number", flat=True))


# Được gọi bởi: export_layout_relation_dataset.Command.handle,
#   contract_pipeline_service._leaves_to_index
def pages_with_blocks(run, page_number=None):
    """Duyệt từng trang cùng các khối chữ, theo thứ tự trang.

    [(page, [blocks])] of a run in page order, optionally one page."""
    rows = run.pages
    if page_number is not None:
        rows = rows.filter(page_number=page_number)
    return [
        (page, list(page.blocks.all()))
        for page in rows.prefetch_related("blocks").order_by("page_number")
    ]


# Được gọi bởi: sync_document_graph.Command.handle,
#   contract_pipeline_service.LayoutExtractionService._resume_graph_publication,
#   extraction_service.ClauseExtractService.extract_version
def structure_records(run):
    """Các khối chữ đã lưu, ở dạng đầu vào để dựng cây mục."""
    return [
        dict(
            chunk_id=f"block:{block.pk}",
            text=block.text,
            page_number=page.page_number,
            bbox=block.bbox,
            layout_type=block.layout_type,
            image_path=page.image_path,
            structure_metadata=block.structure_metadata,
        )
        for page in run.pages.prefetch_related("blocks").order_by("page_number")
        for block in page.blocks.all()
    ]


# Được gọi bởi: document_graph_service.graph_payload
def graph_source_blocks(run, block_ids):
    """Lấy các khối chữ gốc để làm nhãn cho node đồ thị.

    Resolve graph labels from original blocks of this extraction only."""
    if not block_ids:
        return {}
    rows = LayoutExtractionBlock.objects.filter(page__run_id=run.pk, pk__in=block_ids).values(
        "id", "block_order", "text", "page__page_number"
    )
    return {str(row["id"]): row for row in rows}
