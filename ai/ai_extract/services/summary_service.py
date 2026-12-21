"""Contract summaries through the standalone ai_summary service.

The source is the contract text stored in the database; when a version has none yet, ai_summary reads the uploaded
PDF/DOCX/TXT itself (with its own OCR for scans), so a summary exists even if the extraction pipeline never runs.
"""

import io
import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from types import SimpleNamespace

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import close_old_connections, connection, transaction
from django.utils import timezone

from ai.ai_extract.repositories import ContractSummaryRepository, extraction_repository
from ai.ai_extract.services.extraction_service import ExtractionError
from shared import ai_provider

logger = logging.getLogger("ai_extract")
EXPIRY_WINDOW_DAYS = 90
QUEUED_LEASE = 3600  # seconds a run may wait for a slot before it is considered lost
AUTO_SLOTS = threading.BoundedSemaphore(int(os.environ.get("AI_SUMMARY_AUTO_PARALLEL", "2")))


# ========================================================================================
# GỌI DỊCH VỤ TÓM TẮT (ai_summary)
# ========================================================================================


# Được gọi bởi: SummaryCancelled, SummarizeService._claim_run, _auto_summary, _worker_run
class SummaryBusy(ExtractionError):
    """Lỗi báo phiên bản này đang được tóm tắt.

    A run for this version is already in progress."""


# Được gọi bởi: SummarizeService.summarize_version
class SummaryCancelled(SummaryBusy):
    """Lỗi báo người dùng đã huỷ khi mô hình đang chạy; kết quả bị bỏ.

    The person cancelled the run while the model was working: its answer is thrown away."""


# Được gọi bởi: call_summary
def _summary_answer(path, payload, files, form):
    """Gọi đúng hàm của ai_summary theo đường dẫn.

    What ai_summary answers for one of its routes, computed in this process (ai.ai_summary is a Django app)."""
    from ai.ai_summary.schemas import CompareRequest, RenderOptions, SummarizeRequest
    from ai.ai_summary.services import insights_service as insights
    from ai.ai_summary.services import llm_service as llm
    from ai.ai_summary.services import reader_service as reader
    from ai.ai_summary.services import summary_service as pipeline

    def read(field):
        name, data = files[field]
        return pipeline.read_document(data, name or "")

    def source(document):
        return {k: v for k, v in document.items() if k != "text"}

    def options():
        chosen = RenderOptions(
            length=form.get("length", "detailed"),
            explain_terms=flag(form.get("explain_terms", False)),
        )
        return chosen.length, chosen.explain_terms

    if path == "/health":
        connected = llm.is_connected()
        return {
            "status": "healthy" if connected else "degraded",
            "llm_url": llm.base_url() or None,
            "model": llm.model_id(),
            "analysis_version": pipeline.analysis_version(),
            "llm_connected": connected,
            "ocr_available": reader.ocr_available(),
        }
    if path == "/api/v1/summarize":
        p = SummarizeRequest(**payload)
        return pipeline.summarize(
            p.text, p.contract_metadata, p.force, p.model, p.length, p.explain_terms
        )
    if path == "/api/v1/compare":
        p = CompareRequest(**payload)
        return pipeline.compare(
            p.old_text, p.new_text, p.force, p.model, p.length, p.explain_terms
        )
    if path == "/api/v1/prepare":
        return pipeline.prepare(SummarizeRequest(**payload).text)
    if path == "/api/v1/read":
        document = read("file")
        return {
            "source": source(document),
            "text": document["text"],
            "prepare": pipeline.prepare(document["text"]),
            "preliminary": insights.preliminary(document["text"]),
            "suggest": insights.suggest(document["text"]),
        }
    if path == "/api/v1/sections":
        return {"sections": pipeline.sections_by_label(read("file")["text"])}
    if path == "/api/v1/summarize-file":
        chosen = options()
        document = read("file")
        metadata = json.loads(form.get("contract_metadata") or "{}")
        result = pipeline.summarize(
            document["text"],
            metadata,
            flag(form.get("force", False)),
            form.get("model") or None,
            *chosen,
        )
        return {**result, "source": source(document)}
    if path == "/api/v1/compare-files":
        chosen = options()
        old, new = read("old_file"), read("new_file")
        result = pipeline.compare(
            old["text"],
            new["text"],
            flag(form.get("force", False)),
            form.get("model") or None,
            *chosen,
        )
        return {**result, "old_source": source(old), "new_source": source(new)}
    raise ValueError(f"Unknown ai_summary route {path}")


# Được gọi bởi: model_info, SummarizeService._run, SummarizeService._preliminary,
#   changes_from_previous, clause_sections, read_suggestions, summary_lab_contract,
#   summary_lab_read, summary_lab_text, summary_lab_file, summary_lab_compare, summary_lab_health
def call_summary(path, payload=None, files=None, form=None):
    """Gọi dịch vụ tóm tắt và đổi lỗi về loại thống nhất.

    Run an ai_summary route (JSON body, or files + form fields) in this process. Same answers and errors as when
    it was a separate HTTP service: a problem with the file or text is a 422 ExtractionError, a model that cannot
    be reached is a RuntimeError."""
    from pydantic import ValidationError
    from ai.ai_summary.services import llm_service as llm
    from ai.ai_summary.services import reader_service as reader

    try:
        data = _summary_answer(path, payload, files, form or {})
    except (
        reader.ReadError,
        ValidationError,
        ValueError,
    ) as error:  # the file or text itself is the problem
        raise ExtractionError(f"ai_summary: {error}", 422) from error
    except llm.LLMError as error:
        raise RuntimeError(f"ai_summary: {error}") from error
    # The same JSON round trip as over HTTP: dates become strings, so the result can be stored as is.
    return json.loads(json.dumps(data, cls=DjangoJSONEncoder, ensure_ascii=False))


# Được gọi bởi: retry_failed_runs
def model_info():
    """Thông tin mô hình tóm tắt, nếu đang hoạt động.

    ai_summary's health answer when its model is reachable, else None."""
    try:
        health = call_summary("/health")
    except RuntimeError:
        return None
    return health if health.get("llm_connected") else None


# ========================================================================================
# CHUẨN BỊ YÊU CẦU: tuỳ chọn, nguồn chữ, quyền và giới hạn
# ========================================================================================


# Được gọi bởi: _summary_answer, render_options, summarize, summary_lab_text, summary_lab_file,
#   summary_lab_compare
def flag(value):
    """Đổi giá trị từ form hoặc JSON thành đúng hoặc sai.

    A boolean from JSON (True) or from a multipart form ('true', 'on'); the string 'false' is False."""
    return (
        value.strip().lower() in ("1", "true", "on", "yes")
        if isinstance(value, str)
        else bool(value)
    )


# Được gọi bởi: form_fields, summarize, summary_lab_text, summary_lab_file, summary_lab_compare,
#   extraction_views.api_summary_export
def render_options(data):
    """Đọc tuỳ chọn hiển thị của bản tóm tắt.

    Length and glossary options accepted by ai_summary; anything else falls back to defaults."""
    length = data.get("length", "detailed")
    return dict(
        length=length if length in ("one_sentence", "short", "detailed") else "detailed",
        explain_terms=flag(data.get("explain_terms", False)),
    )


DEFAULT_OPTIONS = dict(length="detailed", explain_terms=False)


# Được gọi bởi: SummarizeService._run, changes_from_previous, summary_lab_file, summary_lab_compare
def form_fields(options, force=False, metadata=None):
    """Chuẩn bị các trường gửi cho dịch vụ tóm tắt.

    Multipart form values: booleans as 'true'/'false', metadata as JSON."""
    fields = {
        k: str(v).lower() if isinstance(v, bool) else v
        for k, v in (options or render_options({})).items()
    }
    fields["force"] = "true" if force else "false"
    if metadata:
        fields["contract_metadata"] = json.dumps(metadata, ensure_ascii=False)
    return fields


# Được gọi bởi: SummarizeService._source, changes_from_previous, clause_sections,
#   metadata_suggestions, summary_lab_contract, summary_lab_compare
def version_file(version, from_upload=False):
    """Nội dung dùng để tóm tắt: văn bản đã trích, hoặc tệp gốc."""
    source = ContractSummaryRepository.source_file(version, from_upload)
    if not source:
        raise ExtractionError(
            f"Phiên bản v{version.version_number} chưa có text hay file để tóm tắt."
        )
    return source


# Được gọi bởi: SummarizeService._source, changes_from_previous
def check_source_size(source):
    """Từ chối nội dung quá lớn trước khi gọi mô hình.

    The size limits of the direct endpoints, for a stored version: refused (413) before a run or a model call."""
    from ai.ai_summary.services import request_guard

    stored_text = source["origin"] == "database"
    try:
        request_guard.check_size(
            texts=[source["data"].decode("utf-8")] if stored_text else (),
            uploads=()
            if stored_text
            else [SimpleNamespace(name=source["name"], size=len(source["data"]))],
        )
    except request_guard.GuardError as error:
        raise ExtractionError(str(error), error.status) from error


# Được gọi bởi: summarize, changes_from_previous, summary_lab_read, summary_lab_text,
#   summary_lab_file, summary_lab_compare
def guard(user, **limits):
    """Kiểm tra dung lượng, quyền và số lượt gọi.

    request_guard.check, answered as an ExtractionError with its status (413 / 403 / 429)."""
    from ai.ai_summary.services import request_guard

    try:
        request_guard.check(user, **limits)
    except request_guard.GuardError as error:
        raise ExtractionError(str(error), error.status) from error


# Được gọi bởi: summarize, cancel, summary, changes_from_previous, clause_sections,
#   metadata_suggestions, export_docx, summary_lab_contract, summary_lab_compare,
#   bulk_service._run_summary
def select_version(user, contract_id, version_id=None):
    """Lấy hợp đồng và phiên bản mà người dùng được xem."""
    contract = extraction_repository.contract_for(user, contract_id)
    version = extraction_repository.version_for(contract, version_id)
    if version is None:
        raise ExtractionError("Contract has no version yet.")
    return contract, version


# ========================================================================================
# TRẠNG THÁI của một lượt tóm tắt
# ========================================================================================


# Status of the automatic summary started after an upload: running / done / failed (+ error).
# Được gọi bởi: _status_of, SummarizeService._claim_run
def run_lease():
    """Số giây tối đa của một lượt tóm tắt trước khi bị coi là đã mất."""
    return getattr(settings, "AI_SUMMARY_TIMEOUT", 600) + 60


# Được gọi bởi: SummarizeService.summarize_version, schedule_auto_summary, _auto_summary,
#   _worker_run
def set_status(version_id, state, error=""):
    """Lưu trạng thái của lượt tóm tắt."""
    ContractSummaryRepository.set_run_status(version_id, state, error)


# Được gọi bởi: summary
def _run_row(row):
    """Phần trạng thái trong một dòng tóm tắt.

    The run-state part of a ContractSummary, in the shape run_status() returns; None when no run was recorded."""
    if row is None or not row.run_status:
        return None
    return {
        "run_status": row.run_status,
        "run_error": row.run_error,
        "run_status_at": row.run_status_at,
    }


# Được gọi bởi: get_status, summary, summary_overview
def _status_of(row):
    """Trạng thái để hiển thị; chạy quá hạn thì coi là lỗi.

    The stored run state; one left in progress past its lease died with its process and is reported as failed."""
    if not row:
        return None
    state = row["run_status"]
    lease = {"queued": QUEUED_LEASE, "running": run_lease()}.get(state)
    if (
        lease
        and row["run_status_at"]
        and (timezone.now() - row["run_status_at"]).total_seconds() > lease
    ):
        return {
            "state": "failed",
            "error": "Lần tóm tắt trước bị gián đoạn (dịch vụ đã khởi động lại). Hãy bấm thử lại.",
        }
    status = {"state": state, "error": row["run_error"]}
    if state == "running" and row["run_status_at"]:
        # The panel counts on from here, also after a reload or for a run the worker started.
        status["elapsed"] = max(0, int((timezone.now() - row["run_status_at"]).total_seconds()))
    return status


# Được gọi bởi: cancel, summary_lab_contract
def get_status(version_id):
    """Trạng thái tóm tắt của một phiên bản."""
    return _status_of(ContractSummaryRepository.run_status(version_id))


# ========================================================================================
# CẢ LUỒNG: tóm tắt một phiên bản và lưu kết quả
# ========================================================================================


# Được gọi bởi: _auto_summary, _worker_run, summarize, export_docx, bulk_service._run_summary
class SummarizeService:
    """Gửi tệp gốc của phiên bản sang ai_summary rồi lưu bản tóm tắt.

    Send a version's original file to ai_summary and persist the result."""

    # Được gọi bởi: _auto_summary, _worker_run, summarize, export_docx, bulk_service._run_summary
    def summarize_version(
        self, version, force=False, options=None, refresh=False, cached_only=False
    ) -> dict:
        """Tóm tắt một phiên bản: chọn nguồn, giành lượt chạy, gọi mô hình, lưu kết quả.

        refresh: the stored summary is known to be out of date, so this counts as a run even without force.
        cached_only: only re-render the current analysis; refuse (409) instead of starting a new run."""
        current = ContractSummaryRepository.get_by_version(version)
        rerun = force or refresh
        source, unreadable_file = self._source(version, current, rerun)
        # Another view of a summary that is still current only re-renders the cached analysis: no run to track or
        # lock. A missing or out-of-date summary needs a new analysis, which is a run whatever view asked for it.
        tracked = rerun or unreadable_file or self._out_of_date(version, current)
        if tracked and cached_only:
            raise ExtractionError(
                "Bản tóm tắt đã cũ so với văn bản hiện tại. Hãy tóm tắt lại trước khi xuất chế độ xem này.",
                409,
            )
        started_at = self._claim_run(version.id, source) if tracked else None
        # Another view of the stored summary comes from the analysis of the model that wrote it.
        if tracked:
            provider = ai_provider.current()
        else:
            provider = "gemini" if "gemini" in (current.model_id or "") else "qwen"
        with ai_provider.using(provider):
            try:
                data, stored = self._run(version, source, force, options, tracked)
            except Exception as error:
                if tracked and self._live(version.id, started_at):
                    # RuntimeError: the model or the service is down, not a problem with this file.
                    if isinstance(error, RuntimeError):
                        ContractSummaryRepository.set_fallback(
                            version.id, self._preliminary(source), ai_provider.current()
                        )
                    set_status(version.id, "failed", str(error))
                raise
        if tracked and not self._live(version.id, started_at):
            logger.info("[summarize] run for version %s was cancelled; its result is discarded", version.id)
            raise SummaryCancelled("Đã hủy tóm tắt.", 409)
        if stored is not None:
            self._save(version, source, provider, stored)
        if tracked:
            set_status(version.id, "done")
        return {
            "version_id": version.id,
            "contract_id": version.contract.id,
            "saved": stored is not None,
            "origin": source["origin"],
            **data,
        }

    # Được gọi bởi: SummarizeService.summarize_version
    @staticmethod
    def _source(version, current, rerun):
        """Chọn nội dung đem tóm tắt: tệp gốc hay chữ đã trích xuất; trả về (nguồn, tệp gốc có bị hỏng không).

        A current summary made from the file keeps being rendered from it, even when extraction has saved its text
        since: the text would be a new analysis. A new run prefers the text."""
        file_fingerprint = ContractSummaryRepository.file_fingerprints([version.id]).get(version.id)
        from_upload = bool(
            current
            and file_fingerprint
            and current.source_fingerprint == file_fingerprint
            and not rerun
        )
        unreadable_file = False
        try:
            source = version_file(version, from_upload)
        except ValueError:
            has_text = ContractSummaryRepository.text_fingerprints([version.id]).get(version.id)
            if not (from_upload and has_text):
                raise
            # The file can no longer be read but its text can: a new analysis, so a run like any other.
            logger.warning(
                "[summarize] file of version %s is unreadable; using its extracted text", version.id
            )
            source, unreadable_file = version_file(version), True
        try:
            check_source_size(source)
        except ExtractionError:
            ContractSummaryRepository.record_attempt(version.id, source["fingerprint"])
            raise
        return source, unreadable_file

    # Được gọi bởi: SummarizeService.summarize_version
    @staticmethod
    def _out_of_date(version, current):
        """Chưa có bản tóm tắt, hoặc tệp hay chữ của phiên bản đã đổi từ lúc tóm tắt."""
        if current is None:
            return True
        return bool(current.source_fingerprint) and ContractSummaryRepository.is_stale(
            current.source_fingerprint,
            ContractSummaryRepository.text_fingerprints([version.id]).get(version.id),
            ContractSummaryRepository.file_fingerprints([version.id]).get(version.id),
        )

    # Được gọi bởi: SummarizeService.summarize_version
    @staticmethod
    def _claim_run(version_id, source):
        """Giành lượt chạy để không tóm tắt trùng; trả về giờ bắt đầu.

        The claim's time identifies this run: a cancel, or a later run, changes it."""
        if not ContractSummaryRepository.try_start_run(version_id, run_lease(), source["fingerprint"]):
            raise SummaryBusy("Phiên bản này đang được tóm tắt, vui lòng đợi kết quả.", 409)
        return (ContractSummaryRepository.run_status(version_id) or {}).get("run_status_at")

    # Được gọi bởi: SummarizeService.summarize_version
    @staticmethod
    def _save(version, source, provider, stored):
        """Lưu bản tóm tắt vào cơ sở dữ liệu."""
        result = {
            k: v for k, v in stored.items() if k not in ("summary", "facts", "cached", "elapsed_ms")
        }
        obj = ContractSummaryRepository.create_or_update(
            version=version,
            summary=stored["summary"],
            model_id=stored.get("model_id", ""),
            result={**result, "origin": source["origin"], "provider": provider},
            fingerprint=source["fingerprint"],
            analysis_version=stored.get("analysis_version", ""),
        )
        logger.info(
            "[summarize] Saved ContractSummary id=%s cached=%s %sms",
            obj.id,
            stored.get("cached"),
            stored.get("elapsed_ms"),
        )

    # Được gọi bởi: SummarizeService.summarize_version
    def _run(self, version, source, force, options, tracked):
        """Gọi mô hình và trả về bản để hiển thị cùng bản để lưu.

        The result for this view, and the default view to store (None when nothing needs storing)."""
        logger.info(
            "[summarize] ai_summary request – version_id=%s file=%s (%d bytes)",
            version.id,
            source["name"],
            len(source["data"]),
        )
        metadata = {
            "contract_code": version.contract.contract_code,
            "title": version.contract.title,
            "version": version.version_number,
        }
        files = {"file": (source["name"], source["data"])}
        data = call_summary(
            "/api/v1/summarize-file", files=files, form=form_fields(options, force, metadata)
        )
        if (options or DEFAULT_OPTIONS) == DEFAULT_OPTIONS:
            return data, data
        if tracked:  # the analysis is new: refresh the stored default view too (from ai_summary's cache)
            return data, call_summary(
                "/api/v1/summarize-file",
                files=files,
                form=form_fields(DEFAULT_OPTIONS, False, metadata),
            )
        return data, None

    # Được gọi bởi: SummarizeService.summarize_version
    @staticmethod
    def _live(version_id, started_at):
        """Lượt tóm tắt này còn hiệu lực không (chưa bị huỷ hay thay bằng lượt khác)."""
        return started_at is None or ContractSummaryRepository.still_running(version_id, started_at)

    # Được gọi bởi: SummarizeService.summarize_version
    @staticmethod
    def _preliminary(source):
        """Bản tóm tắt sơ bộ không cần LLM, dùng khi mô hình lỗi."""
        files = {"file": (source["name"], source["data"])}
        try:
            return call_summary("/api/v1/read", files=files).get("preliminary", "")
        except (ExtractionError, RuntimeError):
            return ""


# ========================================================================================
# TỰ ĐỘNG: tóm tắt sau khi tải lên, và worker chạy lại lượt lỗi
# ========================================================================================


# Được gọi bởi: resume_after_extraction, contract_service._attach_document
def schedule_auto_summary(version, requested=None):
    """Đặt lịch tự tóm tắt sau khi tải lên.

    After an upload commits, summarize the new version in the background; upload never waits or fails on it.

    requested is the uploader's choice; None falls back to AI_SUMMARY_AUTO.
    """
    if not (getattr(settings, "AI_SUMMARY_AUTO", False) if requested is None else requested):
        return
    version_id = version.id
    ContractSummaryRepository.set_provider(version_id, ai_provider.current())
    set_status(version_id, "queued")
    if getattr(settings, "AI_SUMMARY_WORKER", False):
        # The summary worker (retry_summaries --watch) picks up queued runs: it survives web restarts, and its
        # --parallel limit holds for the whole deployment instead of once per web process.
        return
    # robust: the upload is already committed, so a failure to start the summary must not turn it into an error.
    transaction.on_commit(
        lambda: threading.Thread(
            target=_auto_summary, args=(version_id,), daemon=True, name=f"auto-summary-{version_id}"
        ).start(),
        robust=True,
    )


# Được gọi bởi: bulk_service.analyze_after_extraction
def resume_after_extraction(version):
    """Trích xuất xong thì xếp hàng lại bản tóm tắt còn thiếu.

    A summary asked for at upload that is still missing goes back in the queue once the text is complete: a scan has
    nothing to read before that."""
    row = ContractSummaryRepository.summary_row(version.id)
    if row and not row.summary and row.run_status in ("queued", "failed"):
        with ai_provider.using((row.result or {}).get("provider")):
            schedule_auto_summary(version, True)


# Được gọi bởi: _auto_summary, _worker_run
def _recycle_connection():
    """Đóng kết nối database đã cũ trước và sau việc chạy nền.

    Drop a stale connection before/after a background run, but never inside a transaction: Django would close
    the caller's connection outright (autocommit is off there) and every later query would fail."""
    if not connection.in_atomic_block:
        close_old_connections()


# Được gọi bởi: _cancelled, cancel
def _source_fingerprint(version_id):
    """Mã băm của nội dung sẽ được tóm tắt.

    What a new run of the version would read: its text, or the file when there is no text yet."""
    return (
        ContractSummaryRepository.text_fingerprints([version_id]).get(version_id)
        or ContractSummaryRepository.file_fingerprints([version_id]).get(version_id)
        or ""
    )


# Được gọi bởi: _auto_summary, _worker_run
def _cancelled(version_id):
    """Người dùng đã huỷ tóm tắt cho đúng nội dung này chưa.

    Cancelled for the source it would read now: a background run that listed it before the cancel leaves it be.
    Once the text changes, the worker summarizes it again."""
    row = ContractSummaryRepository.summary_row(version_id)
    return bool(
        row
        and row.run_status == "cancelled"
        and row.attempted_fingerprint in ("", _source_fingerprint(version_id))
    )


# Được gọi bởi: schedule_auto_summary
def _auto_summary(version_id):
    """Tự tóm tắt ở nền, giới hạn số lượt chạy cùng lúc, và ghi lỗi nếu có."""
    with AUTO_SLOTS:  # a bulk upload waits as 'queued' instead of flooding the single model
        _recycle_connection()
        try:
            if _cancelled(version_id):
                return
            version = ContractSummaryRepository.version_by_id(version_id)
            with ai_provider.using(ContractSummaryRepository.stored_result(version_id).get("provider")):
                SummarizeService().summarize_version(version)
        except SummaryBusy:
            logger.info("[summarize] version %s already being summarized", version_id)
        except Exception as error:
            logger.warning("[summarize] automatic summary of version %s failed: %s", version_id, error)
            set_status(version_id, "failed", str(error))
        finally:
            _recycle_connection()


# Được gọi bởi: retry_summaries.Command.handle
class SettleTracker:
    """Theo dõi khi nào chữ của một phiên bản không còn thay đổi nữa để bắt đầu tóm tắt.

    Text arrives page by page, so a version is ready only once its text stayed the same for a while."""

    def __init__(self, seconds, clock=time.monotonic):
        """Theo dõi văn bản đã ngừng thay đổi bao lâu."""
        self.seconds, self.clock, self.seen = seconds, clock, {}

    # Được gọi bởi: retry_failed_runs
    def ready(self, fingerprints):
        """Các phiên bản có chữ đã ổn định đủ lâu để tóm tắt."""
        now = self.clock()
        self.seen = {
            version_id: (
                fingerprint,
                self.seen[version_id][1]
                if self.seen.get(version_id, (None,))[0] == fingerprint
                else now,
            )
            for version_id, fingerprint in fingerprints.items()
        }
        return [
            version_id
            for version_id, (_, since) in self.seen.items()
            if now - since >= self.seconds
        ]


# Được gọi bởi: retry_failed_runs
def _worker_run(version_id):
    """Một lượt tóm tắt do worker chạy; trả True nếu thành công."""
    _recycle_connection()
    try:
        if _cancelled(version_id):
            return False
        with ai_provider.using(ContractSummaryRepository.stored_result(version_id).get("provider")):
            SummarizeService().summarize_version(
                ContractSummaryRepository.version_by_id(version_id), refresh=True
            )
        return True
    except SummaryBusy:
        return False
    except Exception as error:
        logger.warning("[summarize] run for version %s failed: %s", version_id, error)
        # Recorded even when the source could not be read at all, or a lost run would be picked up again forever.
        set_status(version_id, "failed", str(error))
        return False
    finally:
        _recycle_connection()


# Được gọi bởi: retry_summaries.Command.handle
def retry_failed_runs(settle=None, parallel=1):
    """Tóm tắt các phiên bản còn chờ, bị lỗi hoặc đã cũ.

    Summarize what is waiting, newest first: text with no summary or an out-of-date one, and runs that failed
    while the model was down. Returns the number completed; while the model is down only the runs asked of Gemini go
    ahead."""
    info = model_info()
    lost_before = timezone.now() - timedelta(seconds=QUEUED_LEASE)
    version_ids = set(
        ContractSummaryRepository.retryable_version_ids(lost_before, None if info else "gemini")
    )
    if info and getattr(settings, "AI_SUMMARY_AUTO", False):
        needed = ContractSummaryRepository.versions_needing_summary(
            info.get("analysis_version", "")
        )
        version_ids.update(settle.ready(needed) if settle else needed)
    ordered = sorted(version_ids, reverse=True)
    if parallel <= 1:
        return sum(_worker_run(version_id) for version_id in ordered)
    with ThreadPoolExecutor(max_workers=parallel) as pool:
        return sum(pool.map(_worker_run, ordered))


# ========================================================================================
# MÀN HÌNH HỢP ĐỒNG: tóm tắt, huỷ, xem, so với phiên bản trước
# ========================================================================================


# Được gọi bởi: extraction_views.api_summarize_contract
def summarize(user, contract_id, data):
    """Xử lý yêu cầu tóm tắt của người dùng: kiểm tra quyền rồi chạy."""
    _, version = select_version(user, contract_id, data.get("version_id"))
    guard(user, force=flag(data.get("force", False)))
    return SummarizeService().summarize_version(
        version, force=flag(data.get("force", False)), options=render_options(data)
    )


CANCELLED_MESSAGE = "Đã hủy tóm tắt theo yêu cầu."


# Được gọi bởi: extraction_views.api_cancel_summary
def cancel(user, contract_id, data):
    """Huỷ lượt tóm tắt của một phiên bản.

    Stop waiting for a queued or running summary of a version. The model call itself cannot be interrupted: it
    finishes in the background and its answer is thrown away (summarize_version checks before saving)."""
    _, version = select_version(user, contract_id, data.get("version_id"))
    cancelled = ContractSummaryRepository.cancel_run(version.id, CANCELLED_MESSAGE, _source_fingerprint(version.id))
    logger.info("[summarize] cancel of version %s by user %s: %s", version.id, user.pk, cancelled)
    return {"version_id": version.id, "cancelled": cancelled, "status": get_status(version.id)}


# Được gọi bởi: stored_vs_document, export_docx
def _display_date(value):
    """Đổi ngày sang dạng ngày/tháng/năm."""
    try:
        return date.fromisoformat(value).strftime("%d/%m/%Y")
    except (TypeError, ValueError):
        return str(value)


# Được gọi bởi: summary
def stored_vs_document(contract, version, result, versions):
    """So giá trị, ngày đã nhập với những gì đọc được trong tài liệu.

    Value and dates saved on the contract that differ from what the summary read in the document.

    Only for the latest version: the contract's fields describe that one. Neither side is wrong by itself (a
    manager may know the price changed), so this is shown, never corrected. A side that is empty is not a
    difference: the document may not state it, or nobody typed it.
    """
    from ai.ai_summary.services.text_service import amount_in

    if versions and version.version_number != max(v["number"] for v in versions):
        return []
    out = []
    stored_value = contract.contract_value
    read_value = amount_in((result.get("structured") or {}).get("value") or "")
    if stored_value is not None and read_value and int(stored_value) != int(read_value):
        out.append(dict(field="contract_value", label="Giá trị (đ)",
                        stored=f"{int(stored_value):,}".replace(",", "."), document=f"{int(read_value):,}".replace(",", ".")))
    dates = {d.get("kind"): d for d in result.get("key_dates") or [] if d.get("date")}
    for field, kind, label in (("start_date", "start", "Ngày bắt đầu"), ("end_date", "end", "Ngày kết thúc")):
        saved, read = getattr(contract, field), dates.get(kind)
        if saved and read and saved.isoformat() != read["date"]:
            out.append(dict(field=field, label=label, stored=saved.strftime("%d/%m/%Y"),
                            document=_display_date(read["date"]) + (" (tính từ thời hạn)" if read.get("computed") else "")))
    return out


# Được gọi bởi: extraction_views.api_get_summary
def summary(user, contract_id, version_id=None):
    """Bản tóm tắt đã lưu và trạng thái của nó.

    The stored summary of a version (None when there is none yet) and the state of its automatic run."""
    contract, version = select_version(user, contract_id, version_id)
    row = ContractSummaryRepository.summary_row(version.id)
    obj = row if row and row.summary else None
    record = ContractSummaryRepository.latest_file(version)
    stored = (row.result or {}) if row else {}
    fingerprint = ContractSummaryRepository.text_fingerprints([version.id]).get(version.id)
    file_fingerprint = ContractSummaryRepository.file_fingerprints([version.id]).get(version.id)
    versions = [
        dict(id=v.id, number=v.version_number)
        for v in ContractSummaryRepository.versions_of(contract)
    ]
    stale = bool(
        obj and ContractSummaryRepository.is_stale(obj.source_fingerprint, fingerprint, file_fingerprint)
    )
    return dict(
        id=obj.id if obj else None,
        contract_id=contract.id,
        version_id=version.id,
        version_number=version.version_number,
        summary=obj.summary if obj else None,
        result=stored if obj else None,
        preliminary=stored.get("preliminary", "") if not obj else "",
        has_previous=any(v["number"] < version.version_number for v in versions),
        versions=versions,
        stale=stale,
        # Whether the worker finishes a failed run by itself (a Gemini one waits for the person).
        auto_retry=stored.get("retry", True),
        # Whether the worker brings a stale summary up to date by itself, or the person has to re-run it.
        auto_refresh=bool(getattr(settings, "AI_SUMMARY_AUTO", False)),
        model_id=obj.model_id if obj else "",
        created_at=obj.created_at.isoformat() if obj else None,
        updated_at=obj.updated_at.isoformat() if obj else None,
        status=_status_of(_run_row(row)),
        file_name=ContractSummaryRepository.display_name(record),
        has_text=bool(fingerprint)
        and not ContractSummaryRepository.extraction_unfinished(version.id),
        # What the contract stores and what its document says, side by side when they differ.
        mismatches=stored_vs_document(contract, version, stored, versions) if obj and not stale else [],
    )


# Được gọi bởi: extraction_views.api_summary_changes
def changes_from_previous(user, contract_id, version_id=None, against_id=None):
    """Những thay đổi so với phiên bản trước.

    What changed since the previous version, or since against_id; analyses come from ai_summary's cache when they can."""
    _, version = select_version(user, contract_id, version_id)
    previous = (
        select_version(user, contract_id, against_id)[1]
        if against_id
        else ContractSummaryRepository.previous_version(version)
    )
    if previous is None or previous.id == version.id:
        return dict(previous_number=None, changes=[], summary="")
    guard(user)
    first, second = sorted(
        (previous, version), key=lambda v: v.version_number
    )  # always described oldest to newest
    old, new = version_file(first), version_file(second)
    check_source_size(old)
    check_source_size(new)
    data = call_summary(
        "/api/v1/compare-files",
        files={"old_file": (old["name"], old["data"]), "new_file": (new["name"], new["data"])},
        form=form_fields(None),
    )
    return dict(
        previous_number=previous.version_number, changes=data["changes"], summary=data["summary"]
    )


# Được gọi bởi: extraction_views.api_summary_sections
def clause_sections(user, contract_id, version_id=None):
    """Các mục của hợp đồng để hiện bên cạnh bản tóm tắt."""
    _, version = select_version(user, contract_id, version_id)
    source = version_file(version)
    return call_summary("/api/v1/sections", files={"file": (source["name"], source["data"])})


# ========================================================================================
# MÀN HÌNH TỔNG QUAN: tình trạng tóm tắt và hợp đồng sắp hết hạn
# ========================================================================================


# Được gọi bởi: summary_overview
def _days_until(value, today):
    """Số ngày từ hôm nay tới một ngày.

    Days from today to an ISO date; None when the stored value is not a valid date."""
    try:
        return (date.fromisoformat(value) - today).days if value else None
    except (TypeError, ValueError):
        return None


# Được gọi bởi: extraction_views.api_summary_overview
def summary_overview(user):
    """Tình trạng tóm tắt của các hợp đồng và hợp đồng sắp hết hạn.

    For the contract list: each visible contract's summary state and missing clauses, and what expires soon."""
    contracts = extraction_repository.visible_contract_rows(user)
    latest = ContractSummaryRepository.latest_versions([c["id"] for c in contracts])
    rows = ContractSummaryRepository.summary_rows(latest.values())
    fingerprints = ContractSummaryRepository.cached_text_fingerprints(latest.values())
    files = ContractSummaryRepository.file_fingerprints(list(latest.values()))
    today = timezone.localdate()
    auto = getattr(settings, "AI_SUMMARY_AUTO", False)
    items, expiring = {}, []
    for contract in contracts:
        version_id = latest.get(contract["id"])
        row = rows.get(version_id, {})
        result = row.get("result") or {}
        fingerprint = fingerprints.get(version_id)
        state = (_status_of(row) or {}).get("state") if row.get("run_status") else None
        if state == "cancelled" and row.get("summary"):
            state = "done"  # a cancelled re-run leaves the earlier summary in place
        if (
            state in (None, "done")
            and row.get("summary")
            and ContractSummaryRepository.is_stale(
                row["source_fingerprint"], fingerprint, files.get(version_id)
            )
        ):
            state = "stale"
        elif state is None and fingerprint and auto and not row.get("summary"):
            state = "queued"  # the worker picks up text without a summary only while automatic summaries are on
        elif state == "done" and not row.get("summary"):
            state = None
        gaps = sum(
            item.get("status") != "found"
            for item in (result.get("checklist") or {}).get("items", [])
        )
        # The end date a person typed in wins; without one, the date the summary read from the document.
        end = (
            contract["end_date"].isoformat()
            if contract.get("end_date")
            else next(
                (
                    d["date"]
                    for d in result.get("key_dates", [])
                    if d.get("kind") == "end" and d.get("date")
                ),
                None,
            )
        )
        days_left = _days_until(end, today)
        end = end if days_left is not None else None
        items[contract["id"]] = dict(
            state=state,
            has_summary=bool(row.get("summary")),
            gaps=gaps,
            end_date=end,
            days_left=days_left,
        )
        # Recently ended contracts stay listed for one window; ones that ended long ago are no longer news.
        if days_left is not None and -EXPIRY_WINDOW_DAYS <= days_left <= EXPIRY_WINDOW_DAYS:
            expiring.append(
                dict(
                    contract_id=contract["id"],
                    code=contract["contract_code"],
                    title=contract["title"],
                    end_date=end,
                    days_left=days_left,
                )
            )
    return dict(contracts=items, expiring=sorted(expiring, key=lambda e: e["days_left"]))


# ========================================================================================
# GỢI Ý thông tin hợp đồng đọc từ tài liệu
# ========================================================================================


# Được gọi bởi: metadata_suggestions, contract_operations_service.fields_from_document
def read_suggestions(name, data):
    """Đọc thông tin hợp đồng từ tệp bằng quy tắc, không gọi mô hình.

    The metadata a document states about itself, read by rules from its bytes (no model call)."""
    return call_summary("/api/v1/read", files={"file": (name, data)}).get("suggest") or {}


# Được gọi bởi: extraction_views.api_summary_suggest
def metadata_suggestions(user, contract_id, version_id=None):
    """Gợi ý thông tin hợp đồng đọc từ tài liệu, để người dùng duyệt.

    Values the document states about itself (code, title, type, dates, value), for a person to review before they
    are saved on the contract. Read by rules, never by the model."""
    _, version = select_version(user, contract_id, version_id)
    source = version_file(version)
    return dict(suggest=read_suggestions(source["name"], source["data"]))


# ========================================================================================
# XUẤT WORD
# ========================================================================================


LENGTHS = dict(detailed="", short="bản ngắn", one_sentence="bản một câu")
CHECKLIST_STATUS = dict(partial="thiếu một phần", missing="không thấy")


# Được gọi bởi: extraction_views.api_summary_export
def export_docx(user, contract_id, version_id=None, options=None):
    """Xuất bản tóm tắt ra Word.

    (file name, bytes) of a summary as a Word document: the stored one, or the view the person is looking at
    (options), rendered again from the analysis ai_summary already has."""
    import docx

    contract, version = select_version(user, contract_id, version_id)
    obj = ContractSummaryRepository.get_by_version(version)
    if not obj:
        raise ExtractionError("Phiên bản này chưa có bản tóm tắt để xuất.", 404)
    options = options or DEFAULT_OPTIONS
    if options == DEFAULT_OPTIONS:
        text, details = obj.summary, obj.result or {}
    else:
        # Only another rendering of the current analysis: exporting never starts a new run on the model.
        details = SummarizeService().summarize_version(version, options=options, cached_only=True)
        text = details["summary"]
    view = ", ".join(
        filter(
            None,
            (
                LENGTHS[options["length"]],
                "có giải thích thuật ngữ" if options["explain_terms"] else "",
            ),
        )
    )
    document = docx.Document()
    document.add_heading(f"Tóm tắt hợp đồng {contract.contract_code}", level=1)
    document.add_paragraph(
        f"{contract.title} · phiên bản {version.version_number}" + (f" · {view}" if view else "")
    )
    for line in text.splitlines():
        if line.lstrip().startswith("•"):
            document.add_paragraph(line.lstrip(" •"), style="List Bullet")
        elif line.strip():
            document.add_paragraph(line)
    dates = [d for d in details.get("key_dates") or [] if d.get("label") and d.get("date")]
    if dates:
        document.add_heading("Ngày quan trọng", level=2)
        for item in dates:
            document.add_paragraph(
                f"{item['label']}: {_display_date(item['date'])}", style="List Bullet"
            )
    gaps = [
        i
        for i in (details.get("checklist") or {}).get("items", [])
        if i.get("status") in CHECKLIST_STATUS
    ]
    if gaps:
        document.add_heading("Nội dung bắt buộc còn thiếu", level=2)
        for item in gaps:
            document.add_paragraph(
                f"{item.get('label', '')}: {CHECKLIST_STATUS[item['status']]}", style="List Bullet"
            )
    omitted = details.get("omitted") or []
    if omitted:
        names = ", ".join(
            item["label"] + (" (một phần)" if item.get("partial") else "") for item in omitted
        )
        document.add_paragraph(f"Văn bản quá dài nên AI chưa đọc hết, hãy xem trực tiếp: {names}.")
    by = f" bởi {obj.model_id}" if obj.model_id else ""
    document.add_paragraph(f"Tạo tự động{by}, cần đối chiếu với hợp đồng gốc trước khi sử dụng.")
    buffer = io.BytesIO()
    document.save(buffer)
    return f"tom-tat-{contract.contract_code}-v{version.version_number}.docx", buffer.getvalue()


# ========================================================================================
# PHÒNG THỬ TÓM TẮT (quản trị): chạy thử, không lưu
# ========================================================================================


# Được gọi bởi: layout_views.summary_lab
def summary_lab_page(user):
    """Dữ liệu cho trang phòng thử tóm tắt.

    The Summary Lab page: the contracts the user may open, each with its latest version."""
    from django.core.exceptions import PermissionDenied
    from contract.core.services.access_service import is_admin

    if not is_admin(user):
        raise PermissionDenied("Summary Lab chỉ dành cho quản trị viên.")
    return dict(
        cards=[
            dict(contract=c, version=c.latest_version)
            for c in extraction_repository.visible_contracts_with_versions(user)
        ]
    )


# Được gọi bởi: extraction_views.api_summary_lab_contract
def summary_lab_contract(user, contract_id):
    """Phòng thử: nội dung và cách chia phần của một hợp đồng.

    What the Summary Lab shows for the latest version: the file ai_summary reads, its text and chunk plan."""
    contract, version = select_version(user, contract_id)
    record = ContractSummaryRepository.latest_file(version)
    read, read_error = None, ""
    try:
        source = version_file(version)
        read = call_summary("/api/v1/read", files={"file": (source["name"], source["data"])})
    except (ExtractionError, ValueError, RuntimeError) as error:
        read_error = str(error)
    saved = ContractSummaryRepository.get_by_version(version)
    return dict(
        contract=dict(id=contract.id, code=contract.contract_code, title=contract.title),
        version=dict(id=version.id, number=version.version_number),
        versions=[
            dict(id=v.id, number=v.version_number)
            for v in ContractSummaryRepository.versions_of(contract)
        ],
        file=dict(
            name=ContractSummaryRepository.display_name(record),
            uploaded_at=record.uploaded_at.isoformat(),
        )
        if record
        else None,
        has_text=bool(ContractSummaryRepository.stored_text(version)),
        source=dict(read["source"], preview=read["text"][:4000]) if read else None,
        prepare=read["prepare"] if read else None,
        read_error=read_error,
        auto=get_status(version.id),
        saved_summary=dict(
            summary=saved.summary, model_id=saved.model_id, updated_at=saved.updated_at.isoformat()
        )
        if saved
        else None,
    )


# Được gọi bởi: extraction_views.api_summary_lab_read
def summary_lab_read(user, upload, text=None):
    """Đọc thử thông tin từ tệp để điền sẵn form tải lên.

    What the document (a file, or pasted text) says about itself, to prefill the upload form; nothing is saved
    and the model is not called."""
    if upload is None and not (text or "").strip():
        raise ExtractionError("Field 'file' is required.")
    if upload is None:
        guard(user, texts=[text], model_call=False)
        data = call_summary("/api/v1/read", files={"file": ("contract.txt", text.encode("utf-8"))})
        return dict(suggest=data["suggest"], source=data["source"])
    guard(user, uploads=[upload], model_call=False)
    data = call_summary("/api/v1/read", files={"file": (upload.name, upload.read())})
    return dict(suggest=data["suggest"], source=data["source"])


# Được gọi bởi: extraction_views.api_summary_lab_text
def summary_lab_text(user, data):
    """Phòng thử: tóm tắt đoạn chữ dán vào, không lưu.

    Summarize pasted text without persisting anything."""
    text = data.get("text", "")
    if not isinstance(text, str) or not text.strip():
        raise ExtractionError("Field 'text' is required.")
    guard(
        user,
        texts=[text],
        force=flag(data.get("force", False)),
        model_call=not data.get("prepare_only"),
    )
    if data.get("prepare_only"):
        return call_summary("/api/v1/prepare", {"text": text})
    return call_summary(
        "/api/v1/summarize",
        {"text": text, "force": flag(data.get("force", False)), **render_options(data)},
    )


# Được gọi bởi: extraction_views.api_summary_lab_file
def summary_lab_file(user, upload, data):
    """Phòng thử: tóm tắt tệp tải lên, không lưu.

    Summarize an uploaded PDF/DOCX/TXT without saving it anywhere."""
    if upload is None:
        raise ExtractionError("Field 'file' is required.")
    guard(user, uploads=[upload], force=flag(data.get("force", False)))
    return call_summary(
        "/api/v1/summarize-file",
        files={"file": (upload.name, upload.read())},
        form=form_fields(render_options(data), flag(data.get("force", False))),
    )


# Được gọi bởi: extraction_views.api_summary_lab_compare
def summary_lab_compare(user, data):
    """Phòng thử: so hai phiên bản hoặc hai đoạn chữ.

    Changes between two versions' files, or between two pasted texts."""
    guard(
        user,
        texts=[data.get("old_text"), data.get("new_text")],
        force=flag(data.get("force", False)),
    )
    if data.get("contract_id"):
        old, new = (
            select_version(user, data["contract_id"], data.get(key))[1]
            for key in ("old_version_id", "new_version_id")
        )
        if (
            old.id == new.id
        ):  # checked after the lookup, so another company's contract is still a 404
            raise ExtractionError("Hãy chọn hai phiên bản khác nhau để so sánh.")
        files = {}
        for field, version in (("old_file", old), ("new_file", new)):
            source = version_file(version)
            files[field] = (source["name"], source["data"])
        return call_summary(
            "/api/v1/compare-files",
            files=files,
            form=form_fields(render_options(data), flag(data.get("force", False))),
        )
    texts = [data.get("old_text", ""), data.get("new_text", "")]
    if not all(isinstance(t, str) and t.strip() for t in texts):
        raise ExtractionError("Fields 'old_text' and 'new_text' are required.")
    return call_summary(
        "/api/v1/compare",
        {
            "old_text": texts[0],
            "new_text": texts[1],
            "force": flag(data.get("force", False)),
            **render_options(data),
        },
    )


# Được gọi bởi: extraction_views.api_summary_lab_health
def summary_lab_health(user):
    """Tình trạng dịch vụ tóm tắt; ẩn địa chỉ nội bộ với người không phải quản trị."""
    from contract.core.services.access_service import is_admin

    try:
        health = call_summary("/health")
    except RuntimeError as error:
        return dict(status="unreachable", llm_connected=False, error=str(error))
    if not is_admin(user):  # the model server's internal address is for administrators
        health.pop("llm_url", None)
    return health
