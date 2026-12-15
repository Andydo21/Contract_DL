"""Prepare pipeline screens and run the authorized A3 extraction workflow."""

import logging
from pathlib import Path
from types import SimpleNamespace
from django.db import transaction
from django.utils import timezone
from .inference_runtime_service import PipelineProgress
from django.conf import settings
from ai.ai_extract.services.contract_pipeline_service import LayoutExtractionService
from ai.ai_extract.repositories import layout_repository
from ai.legal_ai.repositories.contract_repository import contract_version

logger = logging.getLogger(__name__)


def image_url(path):
    return f"/{settings.MEDIA_URL.strip('/')}/{path.lstrip('/')}" if path else ""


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
    from .document_graph_service import page_payload
    from .document_graph_service import graph_payload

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


def start_extraction(user, contract_id, *, force_ocr=False):
    contract = layout_repository.contract_for(user, contract_id, include_layout=False)
    version = contract.latest_version
    if not version:
        raise ValueError("Contract has no version.")
    if type(force_ocr) is not bool:
        raise ValueError("Extraction options must be booleans")
    # Extraction runs as a background job (in the AI service when there is one); progress is read from
    # get_extraction_status as for an upload.
    from .bulk_service import start

    job = start(user, [contract.pk], "extract", dict(force_ocr=force_ocr))
    return dict(
        success=True, queued=True, job_id=job["id"], job_status=job["status"], force_ocr=force_ocr
    )


def delete_contract_indexes(contract):
    """Before a contract is deleted: drop its knowledge graph (Neo4j) and its vectors (Qdrant), so nothing of it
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


def delete_indexes(company_id, contract_id, keys=()):
    """Drop a contract's graph and vectors; the whole-graph check runs only while no extraction holds the GPU slot."""
    from .contract_pipeline_service import PlanACollectionIndexer
    from ai.ai_extract.repositories.document_graph_repository import reset_contract_graph

    with layout_repository.workflow_slot() as idle:
        graph = reset_contract_graph(company_id, contract_id, keys, strict=idle)
        vectors = PlanACollectionIndexer().delete_contract_points(company_id, contract_id)
    return dict(graph=graph, vectors=vectors)


def get_extraction_status(user, contract_id):
    contract = layout_repository.contract_for(user, contract_id, include_layout=False)
    run = layout_repository.latest_run(contract.latest_version, status_only=True)
    if not run:
        queued = _is_contract_queued(contract.pk)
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
    from .inference_runtime_service import read_progress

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
        queued=_is_contract_queued(contract.pk),
        risk=_risk_job(contract.pk) if run.status == "COMPLETED" else None,
    )


def _risk_job(contract_id):
    from . import bulk_service

    return bulk_service.risk_job(contract_id)


def _is_contract_queued(contract_id):
    """Whether a bulk job still waits to extract this contract (it shows as queued before its run exists)."""
    from . import bulk_service

    return bulk_service.waiting_contract(contract_id)


def rebuild_vector_indexes(version_id=None, *, dense_only=False):
    seen = set()
    for run in layout_repository.completed_runs(version_id):
        if run.version_id in seen:
            continue
        seen.add(run.version_id)
        LayoutExtractionService()._index_plan_a_collections(run, dense_only=dense_only)
        yield run


def rebuild_document_graph(run, deferred_contract_ids=()):
    """Enrich a completed source tree without redoing OCR or changing vector IDs. In a bulk rerun,
    deferred_contract_ids are the documents still waiting for their turn (see link_documents)."""
    from copy import deepcopy
    from .document_structure_service import attach_reading_streams
    from .document_graph_service import sync_graph
    from ai.ai_extract.services.inference_runtime_service import PipelineProgress

    if run.status != "COMPLETED" or not run.structure.get("source_fingerprint"):
        raise ValueError("A completed source-grounded extraction is required")
    original = run.structure
    tree = deepcopy(original)
    for key in ("pregraph_analysis", "reading_analysis", "identity_resolution", "structure_review"):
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
    link_related_documents(run, progress, deferred_contract_ids)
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


def link_related_documents(run, progress, deferred_contract_ids=()):
    """Citation edges to and from the other documents; a failure leaves this document's own graph intact.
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


def extract_page_tables(page, progress):
    """Reconstruct PDF tables before source persistence, NER and indexing."""
    import base64
    import hashlib
    import io
    import math
    import requests
    from PIL import Image
    from .table_lines_service import TABLE_CELL_POLICY
    from .document_structure_service import normalize_layout

    counts = dict(completed=0, unresolved=0)
    root = Path(settings.MEDIA_ROOT).resolve()
    endpoint = getattr(settings, "RAG_INFERENCE_URL", "").rstrip("/")
    for block in getattr(page, "blocks", []):
        metadata = getattr(block, "structure_metadata", {}) or {}
        # Native Office tables already supply their physical cell structure.
        if metadata.get("text_source") != "surya_ocr":
            continue
        if normalize_layout(getattr(block, "layout_type", "")) != "table":
            # OCR may use HTML tables to arrange navigation, lists or page
            # furniture. Layout supplies the region type; markup cannot
            # promote these regions into document tables.
            if any(
                key in metadata for key in ("table_rows", "table_cells", "table_structure_status")
            ):
                metadata = dict(metadata)
                for key in (
                    "table_rows",
                    "table_cells",
                    "table_values",
                    "table_headers",
                    "table_structure_status",
                    "table_header_origin",
                    "table_structure_review",
                    "table_structure_policy",
                    "table_cell_bbox_scope",
                ):
                    metadata.pop(key, None)
                metadata["table_markup_status"] = "ignored_non_table_layout"
                block.structure_metadata = metadata
            continue
        with progress.stage("table_cells", page=page.page_number) as details:
            try:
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
                    buffer = io.BytesIO()
                    crop.save(buffer, format="PNG")
                blob = buffer.getvalue()
                digest = hashlib.sha256(blob).hexdigest()
                source_cells = metadata.get("table_cells", [])
                if not endpoint:
                    raise ValueError("Surya table endpoint unavailable")
                # The 300 dpi structure image is halved for VietOCR, which reads 150 dpi best.
                response = requests.post(
                    endpoint + "/rag/table_cells",
                    json=dict(
                        image_base64=base64.b64encode(blob).decode(),
                        source_cells=source_cells,
                        vietocr_scale=0.5 if metadata.get("structure_image_path") else 1.0,
                    ),
                    timeout=(5, 1800),
                )
                if response.status_code == 422:
                    raise ValueError(
                        str(response.json().get("detail", "Physical table unresolved"))[:300]
                    )
                response.raise_for_status()
                result = response.json()
                validate_table_cells(result, crop.size)
                proof = result.get("table_structure_review", {})
                if result.get("table_structure_policy") != TABLE_CELL_POLICY or proof.get(
                    "image_size"
                ) != list(crop.size):
                    raise ValueError("Table inference policy or image size mismatch")
                review = dict(
                    result["table_structure_review"],
                    source_image_sha256=digest,
                    page_image_path=path.relative_to(root).as_posix(),
                    crop_bbox_pixels=list(box),
                    page_image_size=[width, height],
                )
                metadata = dict(metadata, table_original_text=block.text, **result)
                metadata["table_structure_review"] = review
                block.text = "\n".join("\t".join(row) for row in result["table_rows"])
                metadata["text_source"] = "surya_table_cell_ocr"
                # Cell boxes exported to the graph use the same normalized
                # page coordinates as the original layout blocks.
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
                counts["completed"] += 1
                details.update(status="cell_aware", rows=review["rows"], columns=review["columns"])
            except (OSError, ValueError, KeyError, TypeError, requests.RequestException) as error:
                # Keep page OCR for diagnostics, but do not substitute it for
                # the requested table-specific cell reading.
                metadata = dict(
                    metadata,
                    table_original_text=block.text,
                    table_structure_status="unresolved",
                    table_structure_policy=TABLE_CELL_POLICY,
                    table_structure_review=dict(
                        status="unresolved",
                        error_type=type(error).__name__,
                        reason=str(error)[:300],
                    ),
                )
                metadata.pop("table_rows", None)
                metadata.pop("table_cells", None)
                metadata.pop("table_values", None)
                block.text = ""
                counts["unresolved"] += 1
                details.update(status="unresolved", error_type=type(error).__name__)
            block.structure_metadata = metadata
    if any(counts.values()):
        page.text = "\n\n".join(block.text for block in page.blocks)
    return counts


def validate_table_cells(result, image_size):
    """Reject holes, duplicate anchors, overlap and coordinates outside the crop."""
    import math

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


class PageExtractionSession:
    def __init__(self, run, *, force_ocr=False):
        self.run = run
        self.force_ocr = force_ocr
        self.page_states = []
        self.progress = PipelineProgress(run.pk)
        self.expected_pages = None
        self.records = []
        self.failed_pages = []
        self.completed_pages = set()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def start_page_image(self, page_number, image_path, width, height, *, total_pages=None):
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

    def fail_page(self, page_number, error):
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

    def process_page(self, page):
        from ai.ai_extract.services.document_structure_service import analyze_document_structure

        if page.page_number in self.completed_pages:
            raise ValueError("Duplicate extraction page")
        run = self.run
        table_counts = extract_page_tables(page, self.progress)
        layout_repository.ensure_write_connection()
        with transaction.atomic():
            records, _ = layout_repository.persist_pages(
                run, SimpleNamespace(pages=[page]), incremental=True, cumulative=False
            )
        self.records.extend(records)
        state = next((s for s in self.page_states if s["page_number"] == page.page_number), None)
        if state is None:
            state = dict(page_number=page.page_number, dense="DEFERRED")
            self.page_states.append(state)
        with self.progress.stage(
            "structure", page=page.page_number, total_pages=self.expected_pages
        ) as details:
            run.structure = analyze_document_structure(self.records, run.version.contract.title)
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
        visual_states = [
            (record.get("structure_metadata") or {}).get("visual_ocr_status")
            for record in records
            if (record.get("structure_metadata") or {}).get("visual_ocr_status")
        ]
        state["visual_ocr"] = dict(
            regions=len(visual_states),
            failed=visual_states.count("failed"),
            unreadable=sum(v in {"unreadable", "partial", "unresolved"} for v in visual_states),
        )
        state["body_ocr_failed_regions"] = sum(
            not (record.get("structure_metadata") or {}).get("visual_depth")
            and (record.get("structure_metadata") or {}).get("ocr_status")
            in {"failed", "rejected", "unresolved"}
            for record in records
        )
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

    def _save_progress(self, phase):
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

    def finish(self):
        from .contract_pipeline_service import PlanACollectionIndexer, IndexResult
        from .document_graph_service import sync_graph

        run = self.run
        if not self.records and self.failed_pages:
            run.status = "FAILED"
            run.error_message = "OCR failed on every page; rendered pages retained."
            run.completed_at = timezone.now()
            self._save_progress("finished")
            layout_repository.save_run(run, ["status", "error_message", "completed_at"])
            self.progress.emit("pipeline", "partial", failed_pages=self.failed_pages, pages=0)
            return
        if self.failed_pages:
            run.structure["graph_index"] = dict(status="incomplete_ocr")
            run.status = "FAILED"
            run.error_message = (
                "OCR incomplete; final graph was not published. Failed pages: "
                + ",".join(str(p["page_number"]) for p in self.failed_pages)
            )
            run.completed_at = timezone.now()
            self._save_progress("incomplete_ocr_no_graph")
            layout_repository.save_run(run, ["status", "error_message", "completed_at"])
            self.progress.emit(
                "pipeline", "partial", failed_pages=self.failed_pages, graph="not_published"
            )
            return
        self._save_progress("finalizing")
        # Only the whole-document pass extracts entities and relations.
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
        if getattr(settings, "A3_KNOWLEDGE_ENABLED", False):
            if getattr(settings, "A3_ENTITY_PROVIDER", "disabled") != "gliner":
                raise RuntimeError(
                    "The current whole-document pipeline requires the configured GLiNER provider"
                )
            analyze_document(run, self.progress, defer_related_passages=True)
            for state in self.page_states:
                state["entities"] = run.structure["knowledge_graph"]["status"]
            self._save_progress("analysis_complete_before_graph")
        # Dense text uses the completed source hierarchy.
        run.dense_index_status = "RUNNING"
        self._save_progress("indexing_dense")
        with self.progress.stage(
            "dense_index", pages=run.total_pages, chunks=len(run.structure.get("leaves", []))
        ) as details:
            dense = IndexResult.capture(
                lambda: PlanACollectionIndexer().index_dense(run, replace_existing=False)
            )
            dense.apply_to(run, "dense")
            details.update(status=dense.status, points=dense.indexed_count)
        if (
            getattr(settings, "A3_RELATED_PASSAGES_ENABLED", True)
            and "related_passages" not in run.structure
        ):
            build_related_passages(run, self.progress)
        with self.progress.stage(
            "neo4j_final", pages=run.total_pages, chunks=len(run.structure.get("leaves", []))
        ) as details:
            run.structure["graph_index"] = sync_graph(run)
            details["structure_review"] = run.structure.get("structure_review", {}).get(
                "counts", {}
            )
            details.update(status=run.structure["graph_index"]["status"])
        self.finalize_graph()

    def finalize_graph(self, *, link_cross_documents=True):
        """Finish a prepared run, including one resumed after graph publication failure."""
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
        visual_missing = [
            s["page_number"]
            for s in self.page_states
            if s.get("visual_ocr", {}).get("failed") or s.get("visual_ocr", {}).get("unreadable")
        ]
        run.structure["processing"]["visual_ocr_incomplete_pages"] = visual_missing
        body_missing = [
            s["page_number"] for s in self.page_states if s.get("body_ocr_failed_regions")
        ]
        run.structure["processing"]["body_ocr_incomplete_pages"] = body_missing
        entity_missing = [
            s["page_number"]
            for s in self.page_states
            if s.get("entities") in {"partial", "unavailable"}
        ]
        run.structure["processing"]["entity_incomplete_pages"] = entity_missing
        run.structure["processing"]["global_relations"] = dict(
            graph=run.structure.get("graph_index", {}).get("status"),
            knowledge=run.structure.get("knowledge_graph", {}).get("status"),
            visual=run.structure.get("visual_graph", {}).get("status"),
        )
        run.structure["processing"]["global_relations"]["document_relations"] = run.structure.get(
            "knowledge_graph", {}
        ).get("document_relations", {})
        related = run.structure.get("related_passages", {})
        run.structure["processing"]["global_relations"]["related_passages"] = {
            k: v for k, v in related.items() if k != "links"
        }
        related_missing = related.get("status") in {"unavailable", "partial"}
        review = run.structure.get("structure_review", {})
        run.structure["processing"]["global_relations"]["structure_review"] = {
            k: review[k] for k in ("status", "counts", "relations_total", "errors") if k in review
        }
        run.status = "FAILED" if self.failed_pages else "COMPLETED"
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
        if body_missing:
            run.error_message = (
                getattr(run, "error_message", "")
                + "\nBody OCR incomplete on pages: "
                + ", ".join(map(str, body_missing))
                + ". Failed source regions are excluded from retrieval and entities."
            ).strip()
        if entity_missing:
            run.error_message = (
                getattr(run, "error_message", "")
                + "\nEntity extraction incomplete on pages: "
                + ", ".join(map(str, entity_missing))
                + ". Source text, structure and dense index retained."
            ).strip()
        if related_missing:
            run.error_message = (
                getattr(run, "error_message", "")
                + "\nRelated-passage retrieval unavailable; no similarity links were invented."
            ).strip()
        document_missing = run.structure.get("knowledge_graph", {}).get(
            "document_relations", {}
        ).get("status") in {"partial", "unavailable"}
        if document_missing:
            run.error_message = (
                getattr(run, "error_message", "")
                + "\nDocument relation analysis incomplete; source structure and local relation proposals retained."
            ).strip()
        review_missing = review.get("status") == "partial"
        if review_missing:
            run.error_message = (
                getattr(run, "error_message", "")
                + "\nStructure review incomplete; source proposals and pending review status retained."
            ).strip()
        table_missing = run.structure["processing"].get("table_structure_incomplete_pages", [])
        if table_missing:
            run.error_message = (
                getattr(run, "error_message", "")
                + "\nPhysical table structure unresolved on pages: "
                + ", ".join(map(str, table_missing))
                + ". Source text retained; candidate rows/cells were not published."
            ).strip()
        graph_ready = run.structure["graph_index"]["status"] == "ready"
        if not graph_ready:
            run.error_message = (
                getattr(run, "error_message", "")
                + "\nNeo4j index unavailable; extracted sources and vector indexes retained."
            ).strip()
        run.completed_at = timezone.now()
        layout_repository.save_run(run, ["structure", "status", "error_message", "completed_at"])
        from .document_graph_service import cleanup_old_run_graphs

        with self.progress.stage("neo4j_cleanup") as details:
            details.update(cleanup_old_run_graphs(run))
        if link_cross_documents and graph_ready and run.status == "COMPLETED":
            link_related_documents(run, self.progress)
        with self.progress.stage("artifact_cleanup") as details:
            details.update(cleanup_old_run_data(run))
        if run.status == "COMPLETED":
            with self.progress.stage("retrieval_index"):
                from ai.legal_ai.services.knowledge_search_service import refresh_snapshot

                refresh_snapshot(run.version)
        indexes_ready = graph_ready and run.dense_index_status == "COMPLETED"
        self.progress.emit(
            "pipeline",
            "partial"
            if self.failed_pages
            else "completed_with_source_warnings"
            if visual_missing
            or body_missing
            or entity_missing
            or document_missing
            or review_missing
            or related_missing
            or table_missing
            else "completed"
            if indexes_ready
            else "completed_with_index_errors",
            pages=run.total_pages,
            blocks=run.total_blocks,
            indexes_ready=indexes_ready,
            dense=run.dense_index_status,
            graph=run.structure["graph_index"]["status"],
        )


def cleanup_old_run_data(run):
    """Retire derived indexes through the pipeline, preserving original run history."""
    from .contract_pipeline_service import PlanACollectionIndexer

    if getattr(run, "status", None) != "COMPLETED":
        return dict(status="skipped")
    result = {}
    try:
        result["page_contexts_deleted"] = layout_repository.retire_old_page_contexts(run)
        result["vectors"] = PlanACollectionIndexer().prune_old_run_points(run)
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


def build_related_passages(run, progress, previous=None):
    from .document_graph_service import infer_related_passages

    with progress.stage("related_passages", pages=run.total_pages, provider="bge") as details:
        try:
            run.structure["related_passages"] = infer_related_passages(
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


def get_reusable_stages(previous, tree):
    """A rerun keeps a stage's stored output while the source text, the stage's schema and every earlier stage are
    unchanged: rerunning after one stage changed redid the whole graph (about 40 minutes for 9 laws). Only a tree
    whose earlier pipeline finished counts; the first stage that runs again makes every later one run too."""
    from copy import deepcopy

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


def extract_clauses_stage(run, progress, previous=None):
    """Run GLiNER2 clause extraction and the LLM entity review for one run (usable standalone in batch Phase 2)."""
    tree = run.structure
    previous, reuse = get_reusable_stages(previous, tree)
    with progress.stage("contract_clauses", pages=run.total_pages, provider="gliner") as details:
        from .contract_clause_service import prepare_contract_clauses, SCHEMA as CLAUSE_SCHEMA

        try:
            clauses = reuse(previous.get("contract_clauses"), CLAUSE_SCHEMA)
            details.update(reused=clauses is not None)
            if clauses is None:
                clauses = prepare_contract_clauses(tree, run.version)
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
        from .contract_clause_service import mark_common_names
        from .entity_review_service import review_entities

        if settings.A3_ENTITY_REVIEW_ENABLED:
            review_entities(tree)
        mark_common_names(tree)
        layout_repository.save_run(run, ["structure"])
    return clauses


def finish_extraction_batch(runs, *, on_phase=None):
    """Finish OCR-completed runs stage-by-stage so each GPU model loads once per batch."""
    from .contract_pipeline_service import PlanACollectionIndexer, IndexResult
    from .document_graph_service import sync_graph

    active = []
    errors = {}
    for run in runs:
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

    for phase, fn in (
        (
            "clauses",
            lambda r, s: (
                extract_clauses_stage(r, s.progress)
                if getattr(settings, "A3_KNOWLEDGE_ENABLED", False)
                else None
            ),
        ),
        (
            "analysis",
            lambda r, s: (
                analyze_document(r, s.progress, defer_related_passages=True, skip_clauses=True)
                if getattr(settings, "A3_KNOWLEDGE_ENABLED", False)
                else None
            ),
        ),
        ("dense", lambda r, s: _index_dense_stage(r, s, PlanACollectionIndexer, IndexResult)),
        ("graph", lambda r, s: _finalize_graph_stage(r, s, sync_graph)),
        (
            "cross_links",
            lambda r, s: (
                link_related_documents(r, s.progress, deferred_contract_ids=later_in_batch(r))
                if linkable(r)
                else None
            ),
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


def _index_dense_stage(run, session, indexer_cls, result_cls):
    run.dense_index_status = "RUNNING"
    session._save_progress("indexing_dense")
    with session.progress.stage(
        "dense_index", pages=run.total_pages, chunks=len(run.structure.get("leaves", []))
    ) as details:
        dense = result_cls.capture(lambda: indexer_cls().index_dense(run, replace_existing=False))
        dense.apply_to(run, "dense")
        details.update(status=dense.status, points=dense.indexed_count)
    if (
        getattr(settings, "A3_RELATED_PASSAGES_ENABLED", True)
        and "related_passages" not in run.structure
    ):
        build_related_passages(run, session.progress)


def _finalize_graph_stage(run, session, sync_graph):
    session.page_states = (run.structure.get("processing") or {}).get("pages", [])
    session.expected_pages = (run.structure.get("processing") or {}).get("pages_total")
    session._save_progress("publishing_graph")
    with session.progress.stage(
        "neo4j_final",
        pages=run.total_pages,
        chunks=len(run.structure.get("leaves", [])),
        structure_review=run.structure.get("structure_review", {}).get("counts", {}),
    ) as details:
        run.structure["graph_index"] = sync_graph(run)
        details.update(status=run.structure["graph_index"]["status"])
    session.finalize_graph(link_cross_documents=False)


def analyze_document(
    run, progress, *, defer_related_passages=False, previous=None, skip_clauses=False
):
    from copy import deepcopy
    from .document_structure_service import prepare_reading
    from .document_graph_service import PREGRAPH_PIPELINE_SCHEMA

    tree = run.structure
    if not tree.get("source_fingerprint"):
        raise ValueError("Original whole-document source fingerprint is required")
    previous, reuse = get_reusable_stages(previous, tree)
    stored_graph = previous.get("knowledge_graph") or {}
    tree["graph_index"] = dict(status="analysis_pending")
    tree["entity_index"] = dict(status="DISABLED", points=0, reason="entity_embeddings_removed")
    tree.pop("pregraph_analysis", None)
    tree.pop("identity_resolution", None)
    tree.pop("knowledge_graph", None)
    tree.pop("structure_review", None)
    tree.pop("related_passages", None)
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
    # Every document gets its entities, stored per clause (replace_clause_entities). Laws link to one another through
    # the state bodies and legal terms they share; a contract links to no other document (passage_reference_service).
    from .gliner_entity_service import extract_graph_entities, ENTITY_SCHEMA, CONTRACT_ENTITY_SCHEMA
    from ai.ai_extract.repositories.extraction_repository import is_legal_document
    from .gliner_identity_classifier import (
        resolve_identities,
        MODEL_ID as IDENTITY_MODEL,
        PREGRAPH_IDENTITY_SCHEMA,
        CONTRACT_IDENTITY_SCHEMA,
        SCHEMA as CLASSIFIER_SCHEMA,
    )

    with progress.stage(
        "whole_document_entities", pages=run.total_pages, provider="gliner"
    ) as details:
        contract = not is_legal_document(run.version)
        knowledge = reuse(stored_graph, CONTRACT_ENTITY_SCHEMA if contract else ENTITY_SCHEMA)
        details.update(reused=knowledge is not None)
        knowledge = knowledge or extract_graph_entities(tree, contract=contract)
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
    if not skip_clauses:
        extract_clauses_stage(run, progress, previous=previous)
    elif contract:
        from .contract_clause_service import mark_common_names
        from .entity_review_service import review_entities

        if settings.A3_ENTITY_REVIEW_ENABLED:
            review_entities(tree)
        mark_common_names(tree)
        layout_repository.save_run(run, ["structure"])
    with progress.stage("heading_hierarchy", pages=run.total_pages, provider="gliner2") as details:
        # Parts, chapters and sections from multilingual GLiNER2, articles from the clause split; a failure
        # keeps the tree as the layout built it.
        from collections import Counter
        from .document_structure_service import RANK, find_headings, SCHEMA as HEADING_SCHEMA
        from .document_structure_service import apply_heading_hierarchy

        stored = reuse(previous.get("heading_hierarchy"), HEADING_SCHEMA)
        details.update(reused=stored is not None)
        tree.pop("heading_hierarchy", None)
        if stored is not None:
            # The copied tree already holds these headings; refresh clause entities when entities changed.
            tree["heading_hierarchy"] = stored
            clauses = tree.get("contract_clauses") or {}
            if clauses.get("status") == "complete":
                from ai.ai_extract.repositories.extraction_repository import replace_clause_entities

                details.update(
                    clause_entities=replace_clause_entities(
                        run.version,
                        clauses["clauses"],
                        (tree.get("knowledge_graph") or {}).get("entities", []),
                    )
                )
            details.update(status="complete")
        else:
            try:
                headings = find_headings(tree)
                apply_heading_hierarchy(tree, headings, RANK)
                details.update(
                    status="complete", headings=dict(Counter(h[0] for h in headings.values()))
                )
                clauses = tree.get("contract_clauses") or {}
                if clauses.get("status") == "complete":
                    # The stored clauses were written before the heading lines left the articles' ends.
                    from ai.ai_extract.repositories.extraction_repository import (
                        update_clause_contents,
                    )

                    details.update(
                        clause_rows_updated=update_clause_contents(run.version, clauses["clauses"])
                    )
                    from ai.ai_extract.repositories.extraction_repository import (
                        replace_clause_entities,
                    )

                    details.update(
                        clause_entities=replace_clause_entities(
                            run.version,
                            clauses["clauses"],
                            (tree.get("knowledge_graph") or {}).get("entities", []),
                        )
                    )
                tree["heading_hierarchy"] = dict(schema=HEADING_SCHEMA, status="complete")
            except Exception as error:
                logger.exception("Heading hierarchy failed for run %s", run.id)
                details.update(status="unavailable", error_type=type(error).__name__)
        layout_repository.save_run(run, ["structure"])
    with progress.stage("layout_references", pages=run.total_pages, provider="gliner2") as details:
        # Table, figure, footnote and numberless references via GLiNER2 label-matching v7; clause numbers are
        # linked in the next stage. A failure keeps the document.
        from .gliner_entity_service import (
            enrich_layout_references,
            CONTRACT_LAYOUT_REFERENCE_SCHEMA,
            LAYOUT_REFERENCE_SCHEMA,
        )

        from ai.ai_extract.repositories.extraction_repository import is_legal_document

        legal = is_legal_document(run.version)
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
    with progress.stage(
        "document_references", pages=run.total_pages, provider="gliner2"
    ) as details:
        from .passage_reference_service import (
            attach_document_references,
            SCHEMA as REFERENCE_SCHEMA,
        )

        references = reuse(stored_graph.get("document_relations"), REFERENCE_SCHEMA) if legal else None
        details.update(reused=references is not None)
        if references is None:
            references = attach_document_references(tree, legal=legal)
        else:
            tree["knowledge_graph"]["document_relations"] = references
        details.update(
            status=references["status"], references=references["accepted_reference_relations"]
        )
        layout_repository.save_run(run, ["structure"])
    if getattr(settings, "A3_RELATED_PASSAGES_ENABLED", True) and not defer_related_passages:
        build_related_passages(run, progress, previous.get("related_passages"))
    elif not getattr(settings, "A3_RELATED_PASSAGES_ENABLED", True):
        tree["related_passages"] = dict(status="disabled", links=[])
    tree["pregraph_analysis"] = dict(
        schema=PREGRAPH_PIPELINE_SCHEMA,
        status="complete",
        source_fingerprint=tree["source_fingerprint"],
        stages=["surya_source_reading"]
        + ["whole_document_entities", "same_name_context_identity"]
        + ["contract_clauses", "layout_references", "document_references"]
        + (
            ["related_passages"]
            if getattr(settings, "A3_RELATED_PASSAGES_ENABLED", True) and not defer_related_passages
            else []
        ),
        disabled_stages=[],
        graph_used_as_analysis_input=False,
    )
    return tree
