"""Hàng đợi job AI chạy nền: trích xuất, chạy lại đồ thị, phân tích rủi ro, tóm tắt. Mỗi lúc chỉ chạy một job.

Một job có từ 1 đến 200 tài liệu, lưu thành một tệp JSON; tiến trình chạy job ghi tiến độ vào đó, giao diện đọc ra.
File này chỉ xếp hàng và theo dõi; việc trích xuất nằm ở contract_pipeline_service và layout_service.

Các hàm xếp theo thứ tự chạy: tạo job -> lấy job ra -> chạy job. Sau đó là xem job, huỷ job và đọc/ghi tệp job.

Chạy lại (rerun) nhiều văn bản: mỗi văn bản chỉ nối với văn bản đã xong trong job và văn bản ngoài job; văn bản sau
nối ngược lại khi tới lượt, nên mỗi cặp chỉ nối một lần (xem passage_reference_service.link_documents)."""

import json
import logging
import os
import signal
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied

from ai.ai_extract.repositories import layout_repository
from shared.ai_provider import current, using

logger = logging.getLogger(__name__)

MODES = ("rerun", "extract", "risk", "summary")
TERMINAL = {"complete", "partial", "failed"}
SKIPPED = "cancelled"


# ========================================================================================
# BƯỚC 1. TẠO JOB
# ========================================================================================


# Được gọi bởi: administration_service.admin_create_legal,
#   administration_service.admin_update_legal, contract_operations_service._extract_after_upload,
#   legal_mark_service._extract_again
def extract_after_upload(user, contract_id):
    """Tự trích xuất tài liệu vừa tải lên.

    Start extracting a document just uploaded; an account that may not run extraction leaves it for a manager."""
    if not getattr(settings, "AI_EXTRACT_ON_UPLOAD", True):
        return None
    try:
        return start(user, [contract_id], "extract")
        # [TRÍCH XUẤT HỢP ĐỒNG 04] kiểm tra quyền và tạo job
    except (PermissionDenied, ValueError):
        return None


# Được gọi bởi: extract_after_upload, analyze_after_extraction, admin.start_background_job,
#   layout_views.api_start_bulk, analysis_service.analyze_contract
def start(user, contract_ids, mode, options=None):
    """Tạo job mới cho các tài liệu và đưa vào hàng đợi.

    Queue documents for one background job and start it. options: extraction options (force_ocr)."""
    from contract.core.services.access_service import is_manager

    if mode not in MODES:
        raise ValueError("mode must be rerun, extract, risk or summary")
    # Extraction rewrites documents; a risk analysis or a summary only reads one the user may see.
    if mode not in ("risk", "summary") and not is_manager(user):
        raise PermissionDenied("Only a document manager may run bulk extraction")
    if (
        not isinstance(contract_ids, list)
        or not contract_ids
        or len(contract_ids) > 200
        or any(type(i) is not int or i <= 0 for i in contract_ids)
    ):
        raise ValueError("contract_ids must be a list of 1 to 200 positive integers")
    unique_ids = list(dict.fromkeys(contract_ids))
    if mode in ("extract", "rerun") and len(unique_ids) > 1:
        if any(not layout_repository.is_legal_contract(cid) for cid in unique_ids):
            raise ValueError("Trích xuất hàng loạt chỉ áp dụng cho văn bản pháp luật")
    items = []
    for contract_id in unique_ids:
        contract = layout_repository.contract_for(user, contract_id)
        if not contract.latest_version:
            raise ValueError(f"Contract {contract_id} has no version")
        items.append(
            dict(
                contract_id=contract.pk,
                title=contract.title,
                status="waiting",
                run_id=None,
                error=None,
            )
        )
    job = dict(
        id=uuid.uuid4().hex,
        mode=mode,
        user_id=user.pk,
        status="waiting",
        items=items,
        done=0,
        created_at=time.time(),
        error=None,
        pid=None,
        options=dict(options or {}),
        provider=current(),
    )
    write_job(job)
    # [TRÍCH XUẤT HỢP ĐỒNG 05] ghi job ra tệp cho container AI đọc; web dừng ở đây. MỞ TỆP management/commands/ai_jobs.py
    # One job at a time: the GPU runtime serves one document anyway. A new job waits for the one running.
    running = active_job()
    return read_job(job["id"]) if running is None or running["id"] != job["id"] else running


# ========================================================================================
# BƯỚC 2. LẤY JOB RA: chọn job chờ lâu nhất và mở tiến trình riêng
# ========================================================================================


# Được gọi bởi: ai_jobs.Command.handle
def run_queue(poll_seconds=3, once=False):
    """Vòng lặp lấy job chờ ra chạy, dùng trong container AI.

    The AI service's job loop: start the oldest waiting job whenever none runs (see active_job)."""
    while True:
        active_job()
        # [TRÍCH XUẤT HỢP ĐỒNG 07] chọn job chờ lâu nhất, nếu không có job nào đang chạy
        if once:
            return
        time.sleep(poll_seconds)


# Được gọi bởi: start, run_queue, _close_job, layout_views.api_bulk_status
def active_job():
    """Job đang chạy; không có thì khởi động job chờ lâu nhất.

    The job running now, if any. One whose process died is closed as failed; when none runs, the oldest job waiting
    in the queue is started, by the process that runs jobs (the AI service, when there is one). A job's process is only
    checked on the host that started it: another container cannot see its pid."""
    waiting = None
    for job in jobs():
        if job["status"] in TERMINAL:
            continue
        if job["status"] == "waiting":
            waiting = waiting or job
            continue
        if job.get("host", socket.gethostname()) != socket.gethostname():
            return job
        if _stop_cancelled(job):
            continue
        if job.get("pid") and not alive(job["pid"]):
            job["status"], job["error"] = (
                "failed",
                "The background process stopped before finishing",
            )
            write_job(job)
            continue
        return job
    if waiting is not None and runs_jobs():
        return launch(waiting)
        # [TRÍCH XUẤT HỢP ĐỒNG 08] mở tiến trình riêng để chạy job
    return None


# Được gọi bởi: active_job
def runs_jobs():
    """Tiến trình này có nhiệm vụ chạy job không.

    Whether this process starts jobs: the AI service does when there is one; otherwise the web process itself."""
    from .ai_service_client import delegated

    return not delegated()


# Được gọi bởi: active_job
def launch(job):
    """Mở một tiến trình riêng để chạy job."""
    job["status"] = "queued"
    write_job(job)
    log = open(job_dir() / f"{job['id']}.log", "ab")
    process = subprocess.Popen(
        [sys.executable, "manage.py", "bulk_documents", "--job", job["id"]],
        # [TRÍCH XUẤT HỢP ĐỒNG 09] lệnh chạy job. MỞ TỆP management/commands/bulk_documents.py
        cwd=str(settings.BASE_DIR),
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    job["pid"], job["host"] = process.pid, socket.gethostname()
    write_job(job)
    return job


# Được gọi bởi: active_job, cancel_job, _stop_cancelled
def alive(pid):
    """Tiến trình này còn chạy không."""
    try:
        os.kill(pid, 0)
    except (OSError, TypeError):
        return False
    return True


# ========================================================================================
# BƯỚC 3. CHẠY JOB: làm lần lượt từng tài liệu
# ========================================================================================


# Được gọi bởi: bulk_documents.Command.handle
def run_job(job_id):
    """Chạy một job với mô hình mà người tạo đã chọn.

    Background side: process each document in order, with the model chosen by whoever started the job."""
    with using(read_job(job_id).get("provider")):
        return _run_job(job_id)
        # [TRÍCH XUẤT HỢP ĐỒNG 11] làm lần lượt từng tài liệu trong job


# Được gọi bởi: run_job
def _run_job(job_id):
    """Xử lý lần lượt từng tài liệu và ghi kết quả.

    Process each document in order and record its outcome."""
    from .inference_runtime_service import PipelineProgress
    from .layout_service import link_other_documents

    job = read_job(job_id)
    job.update(status="running", pid=os.getpid())
    write_job(job)
    contracts = layout_repository.contracts_by_ids(i["contract_id"] for i in job["items"])
    if job["mode"] == "extract" and len(job["items"]) > 1:
        return _run_staged_extract(job_id, job, contracts)
    finished, failed = [], set()
    for index, item in enumerate(job["items"]):
        contract = contracts.get(item["contract_id"])
        if _skip_gone_item(job_id, job, item):
            job["done"] = index + 1
            write_job(job)
            continue
        item.update(status="running", started_at=time.time())
        write_job(job)
        try:
            _run_item(job, item, index, contract, finished)
            # [TRÍCH XUẤT HỢP ĐỒNG 12] chọn việc theo loại job: trích xuất, rủi ro, tóm tắt
        except Exception as error:
            failed.add(item["contract_id"])
            item.update(status="failed", error=f"{type(error).__name__}: {str(error)[:300]}")
        if _clean_deleted(contract):
            failed.discard(item["contract_id"])
            item.update(status=SKIPPED, error="Hợp đồng đã bị xoá trong lúc xử lý")
        item["finished_at"] = time.time()
        job["done"] = index + 1
        write_job(job)
    # A document that deferred its links to one that then failed links to it now, on that document's old tree.
    for run_id, waiting in finished:
        if waiting & failed:
            run = layout_repository.run_with_contract(run_id)
            link_other_documents(run, PipelineProgress(run.pk))
    _close_job(job, failed)
    return job


# Được gọi bởi: _run_job
def _run_item(job, item, index, contract, finished):
    """Làm đúng việc của job cho một tài liệu: trích xuất, chạy lại, rủi ro hoặc tóm tắt.

    Do one document's work for the job's mode; a rerun records its waiting documents in `finished`."""
    if contract is None or contract.latest_version is None:
        raise ValueError("Contract or version no longer exists")
    run = layout_repository.latest_run(contract.latest_version, completed=True)
    if job["mode"] == "risk":
        _run_risk(job, item, contract, run)
    elif job["mode"] == "summary":
        _run_summary(job, contract)
    elif job["mode"] == "rerun" and run is not None:
        finished.append((run.pk, _run_rerun(job, index, contract, run)))
    else:
        run = _run_extract(job, contract)
        # [TRÍCH XUẤT HỢP ĐỒNG 13] trích xuất một tài liệu, xong thì xếp job phân tích rủi ro
    item.update(status="complete", run_id=run.pk if run else None)


# Được gọi bởi: _run_item
def _run_extract(job, contract):
    """Trích xuất một tài liệu, xong thì xếp hàng phân tích rủi ro."""
    from .layout_service import LayoutExtractionService

    run = LayoutExtractionService().extract_version(
    # [TRÍCH XUẤT HỢP ĐỒNG 14] bắt đầu trích xuất, mỗi lúc chỉ cho một lượt
        contract.latest_version, **job.get("options", {})
    )
    if run.status != "COMPLETED":
        raise RuntimeError(run.error_message or f"Extraction ended {run.status}")
    # Queued before this item ends, so the page following it never sees a gap between the two.
    if job["mode"] == "extract":
        analyze_after_extraction(job["user_id"], contract)
    return run


# Được gọi bởi: _run_extract
def analyze_after_extraction(user_id, contract):
    """Trích xuất xong thì tự chạy tiếp tóm tắt và phân tích rủi ro.

    A contract just extracted goes on to its missing summary and its risk analysis, with the model its extraction job was asked with. A law is
    not analysed; a version already analysed is left alone, because a new analysis deletes the old one and its reviews."""
    from .summary_service import resume_after_extraction

    try:
        resume_after_extraction(contract.latest_version)
    except Exception:
        logger.exception("Could not queue the summary of contract %s", contract.pk)
    try:
        if layout_repository.is_legal_contract(
            contract.pk
        ) or layout_repository.has_risk_analysis(contract.latest_version):
            return None
        return start(layout_repository.user_by_id(user_id), [contract.pk], "risk")
    except Exception:  # the extraction succeeded whatever happens here; the page still has its button
        logger.exception("Could not queue the risk analysis of contract %s", contract.pk)
        return None


# Được gọi bởi: _run_item
def _run_rerun(job, index, contract, run):
    """Dựng lại đồ thị và vector của một tài liệu, không đọc lại tệp.

    Rebuild the graph and dense index of an extracted document; returns the documents still waiting in the job."""
    from .layout_service import enrich_entity_graph, rebuild_vector_indexes

    # Documents later in this job that already have a graph link back to this one when they run.
    waiting = {i["contract_id"] for i in job["items"][index + 1 :]} - {contract.pk}
    enrich_entity_graph(layout_repository.run_with_contract(run.pk), deferred_contract_ids=waiting)
    list(rebuild_vector_indexes(contract.latest_version.pk, dense_only=True))
    return waiting


# Được gọi bởi: _run_item
def _run_risk(job, item, contract, run):
    """Chạy phân tích rủi ro cho một hợp đồng trong job."""
    from contract.contracts.services.contract_service import ContractService

    if run is None:
        raise ValueError("Hợp đồng chưa trích xuất xong; chưa thể phân tích rủi ro.")

    def progress(stage, done, total):
        item["progress"] = dict(stage=stage, done=done, total=total)
        write_job(job)

    ContractService().analyze_contract(
        contract.pk, user=layout_repository.user_by_id(job["user_id"]), progress=progress
    )


# Được gọi bởi: _run_item
def _run_summary(job, contract):
    """Chạy tóm tắt cho một hợp đồng trong job."""
    from .summary_service import SummarizeService, select_version

    _, version = select_version(
        layout_repository.user_by_id(job["user_id"]),
        contract.pk,
        job.get("options", {}).get("version_id"),
    )
    SummarizeService().summarize_version(version)


# ========================================================================================
# BƯỚC 3 khi trích xuất nhiều văn bản: cả lô làm xong một bước rồi mới sang bước sau
# ========================================================================================


# Được gọi bởi: _run_job
def _run_staged_extract(job_id, job, contracts):
    """Trích xuất nhiều tài liệu theo từng pha, để mỗi mô hình chỉ nạp một lần.

    Run multi-document extraction stage-by-stage so each GPU model loads once per batch."""
    from .layout_service import LayoutExtractionService, finish_extraction_batch

    service = LayoutExtractionService()
    options = job.get("options", {})
    staged, by_run, failed = [], {}, set()
    done_count = 0
    # Phase 1: OCR all documents while Surya + VietOCR stay loaded on GPU.
    for item in job["items"]:
        contract = contracts.get(item["contract_id"])
        if _skip_gone_item(job_id, job, item):
            done_count += 1
            job["done"] = done_count
            write_job(job)
            continue
        item.update(status="running", started_at=time.time(), progress=dict(stage="ocr"))
        write_job(job)
        try:
            if contract is None or contract.latest_version is None:
                raise ValueError("Contract or version no longer exists")
            run = service.extract_version(contract.latest_version, ocr_only=True, **options)
            if run.status == "COMPLETED":
                item.update(status="complete", run_id=run.pk, finished_at=time.time())
                done_count += 1
            elif run.status == "FAILED":
                raise RuntimeError(run.error_message or "Extraction ended FAILED")
            else:
                item["run_id"] = run.pk
                item["progress"] = dict(stage="ocr_done")
                staged.append(run)
                by_run[run.pk] = (item, contract)
        except Exception as error:
            failed.add(item["contract_id"])
            item.update(
                status="failed",
                error=f"{type(error).__name__}: {str(error)[:300]}",
                finished_at=time.time(),
            )
            done_count += 1
        if _clean_deleted(contract):
            failed.discard(item["contract_id"])
            if item.get("run_id") in by_run:
                staged = [r for r in staged if r.pk != item["run_id"]]
                by_run.pop(item["run_id"], None)
                done_count += 1
            item.update(
                status=SKIPPED, error="Hợp đồng đã bị xoá trong lúc xử lý", finished_at=time.time()
            )
        job["done"] = done_count
        write_job(job)
    # Phases 2–4: GLiNER Relex -> GLiNER2 -> BGE-M3 -> Neo4j across the batch.
    if staged:

        def on_phase(run, phase):
            item, _ = by_run[run.pk]
            item["progress"] = dict(stage=phase)
            write_job(job)

        errors = finish_extraction_batch(staged, on_phase=on_phase)
        for run in staged:
            item, contract = by_run[run.pk]
            if run.pk in errors:
                err = errors[run.pk]
                failed.add(item["contract_id"])
                item.update(status="failed", error=f"{type(err).__name__}: {str(err)[:300]}")
            elif run.status != "COMPLETED":
                failed.add(item["contract_id"])
                item.update(
                    status="failed", error=run.error_message or f"Extraction ended {run.status}"
                )
            else:
                item.update(status="complete", run_id=run.pk)
            if _clean_deleted(contract):
                failed.discard(item["contract_id"])
                item.update(status=SKIPPED, error="Hợp đồng đã bị xoá trong lúc xử lý")
            item["finished_at"] = time.time()
            done_count += 1
            job["done"] = done_count
            write_job(job)
    _close_job(job, failed)
    return job


# ========================================================================================
# DÙNG CHUNG khi chạy job: bỏ qua, dọn dẹp, kết thúc
# ========================================================================================


# Được gọi bởi: _run_staged_extract, _run_job
def _skip_gone_item(job_id, job, item):
    """Bỏ qua tài liệu đã bị huỷ hoặc đã xoá trước khi tới lượt.

    Mark the item skipped when it was cancelled or its contract deleted before its turn; True when it was."""
    if not (
        item["status"] == SKIPPED
        or _cancelled(job_id, item["contract_id"])
        or not layout_repository.contract_exists(item["contract_id"])
    ):
        return False
    item.update(
        status=SKIPPED, error=item.get("error") or "Hợp đồng đã bị xoá", finished_at=time.time()
    )
    return True


# Được gọi bởi: _skip_gone_item
def _cancelled(job_id, contract_id):
    """Tài liệu này vừa bị huỷ khỏi job không.

    Whether the item was dropped since the job read its file (the web process writes the cancellation)."""
    try:
        return any(
            i["contract_id"] == contract_id and i["status"] == SKIPPED
            for i in read_job(job_id)["items"]
        )
    except (ValueError, OSError):
        return False


# Được gọi bởi: _run_staged_extract, _run_job
def _clean_deleted(contract):
    """Dọn đồ thị và vector nếu hợp đồng bị xoá trong lúc đang xử lý.

    A contract deleted while its item ran: whatever the extraction wrote to the graph or vectors goes too."""
    from .layout_service import delete_indexes  # lazy: layout_service imports this module back

    if contract is None or layout_repository.contract_exists(contract.pk):
        return False
    try:
        delete_indexes(contract.company_id, contract.pk)
    except Exception:
        logger.exception("Could not clean the index of deleted contract %s", contract.pk)
    return True


# Được gọi bởi: _run_staged_extract, _run_job
def _close_job(job, failed):
    """Ghi kết quả cuối của job rồi cho job kế tiếp chạy.

    Final status of a job from its failed contracts, then hand the GPU to the next waiting job."""
    processed = [i for i in job["items"] if i["status"] != SKIPPED]
    job["status"] = (
        "failed"
        if processed and len(failed) == len(processed)
        else "partial"
        if failed
        else "complete"
    )
    write_job(job)
    active_job()  # the next job waiting in the queue


# ========================================================================================
# XEM JOB
# ========================================================================================


# Được gọi bởi: layout_views.api_bulk_status
def visible_job(user, job_id):
    """Đọc một job; job của người khác thì coi như không có."""
    job = read_job(job_id)
    if job.get("user_id") != user.pk and not user.is_superuser:
        raise ObjectDoesNotExist("Bulk job not found")
    return job


# Được gọi bởi: layout_views.api_bulk_status
def latest_job(user):
    """Job gần nhất mà người dùng được xem."""
    for path in sorted(job_dir().glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        job = json.loads(path.read_text(encoding="utf-8"))
        if job.get("user_id") == user.pk or user.is_superuser:
            return job
    return None


# Được gọi bởi: layout_service.get_extraction_status, contract_operations_service.delete_contract
def waiting_contract(contract_id):
    """Hợp đồng này còn nằm trong job chưa xong không.

    Whether a job that has not finished still has this contract to process."""
    return any(
        item["contract_id"] == contract_id and item["status"] in {"waiting", "running"}
        for job in jobs()
        if job["status"] not in TERMINAL
        for item in job["items"]
    )


# Được gọi bởi: layout_service.get_extraction_status
def risk_job(contract_id):
    """Job phân tích rủi ro mới nhất của hợp đồng.

    The contract's newest risk analysis job as the contract page follows it, or None."""
    for job in reversed(jobs()):
        item = next((i for i in job["items"] if i["contract_id"] == contract_id), None)
        if job["mode"] != "risk" or item is None:
            continue
        status = item["status"]
        if status in {"waiting", "running"} and job["status"] in TERMINAL:
            status = "failed"  # the job's process stopped
        return dict(
            status=status, progress=item.get("progress"), error=item.get("error") or job.get("error")
        )
    return None


# ========================================================================================
# HUỶ JOB
# ========================================================================================


# Được gọi bởi: layout_views.api_cancel_bulk
def cancel_job(user, job_id):
    """Huỷ một job; chỉ người tạo hoặc quản trị được huỷ.

    Cancel a waiting or running bulk job (owner or superuser). Marks waiting items skipped so no further items start."""
    job = read_job(job_id)
    if job.get("user_id") != user.pk and not user.is_superuser:
        raise PermissionDenied("Bạn không có quyền hủy job này")
    if job["status"] in TERMINAL:
        return job
    for item in job["items"]:
        if item["status"] == "waiting":
            item.update(status=SKIPPED, error="Đã hủy bởi người dùng", finished_at=time.time())
    if (
        job.get("pid")
        and job.get("host", socket.gethostname()) == socket.gethostname()
        and alive(job["pid"])
    ):
        try:
            os.kill(job["pid"], signal.SIGTERM)
        except OSError:
            pass
    job.update(status="failed", error="Đã hủy bởi người dùng")
    write_job(job)
    return job


# Được gọi bởi: layout_views.api_cancel_extraction
def cancel_extraction(user, contract_id):
    """Dừng việc trích xuất của một hợp đồng.

    A manager stops a contract's extraction. Its waiting items are dropped; a job already running it gets a cancel
    file, which the process that started it reads (see active_job): the web cannot reach a pid in another container.
    Returns whether there was anything to cancel."""
    from contract.core.services.access_service import is_manager

    if not is_manager(user):
        raise PermissionDenied("Chỉ quản lí mới hủy được trích xuất")
    layout_repository.contract_for(user, contract_id, include_layout=False)
    found = False
    for job in jobs():
        if job["status"] in TERMINAL or job["mode"] not in ("extract", "rerun"):
            continue
        items = [i for i in job["items"] if i["contract_id"] == contract_id]
        if not any(i["status"] in {"waiting", "running"} for i in items):
            continue
        found = True
        if job["status"] == "waiting" or all(i["status"] == "waiting" for i in items):
            for item in items:
                item.update(status=SKIPPED, error="Đã hủy bởi người dùng", finished_at=time.time())
            if all(i["status"] == SKIPPED for i in job["items"]):
                job.update(status="failed", error="Đã hủy bởi người dùng")
            write_job(job)
        else:
            (job_dir() / f"{job['id']}.cancel").write_text(str(contract_id), encoding="utf-8")
    return found


# Được gọi bởi: active_job
def _stop_cancelled(job):
    """Dừng tiến trình của job đã bị huỷ.

    On the job's own host: stop a job someone cancelled (see cancel_extraction) and mark its unfinished runs failed."""
    marker = job_dir() / f"{job['id']}.cancel"
    if not marker.is_file():
        return False
    if job.get("pid") and alive(job["pid"]):
        try:
            os.killpg(job["pid"], signal.SIGTERM)  # the job runs in its own session: its children go too
        except OSError:
            pass
    unfinished = [i["contract_id"] for i in job["items"] if i["status"] in {"waiting", "running"}]
    for item in job["items"]:
        if item["status"] in {"waiting", "running"}:
            item.update(status=SKIPPED, error="Đã hủy bởi người dùng", finished_at=time.time())
    job.update(status="failed", error="Đã hủy bởi người dùng")
    write_job(job)
    layout_repository.fail_running_runs(unfinished, "Đã hủy bởi người dùng")
    marker.unlink(missing_ok=True)
    return True


# Được gọi bởi: contract_operations_service.purge_contract
def cancel_contract(contract_id):
    """Bỏ hợp đồng sắp xoá ra khỏi các job đang chờ.

    The contract is being deleted: its items still waiting in a job are dropped, so the job goes on with the other
    documents. Returns whether a job is processing it right now (that job cleans up once the item ends)."""
    processing = False
    for job in jobs():
        if job["status"] in TERMINAL:
            continue
        changed = False
        for item in job["items"]:
            if item["contract_id"] != contract_id:
                continue
            if item["status"] == "waiting":
                item.update(status=SKIPPED, error="Hợp đồng đã bị xoá")
                changed = True
            elif item["status"] == "running":
                processing = True
        if changed:
            write_job(job)
    return processing


# ========================================================================================
# TỆP JOB: đọc, ghi, liệt kê
# ========================================================================================


# Được gọi bởi: job_path, jobs, latest_job, launch, cancel_extraction, _stop_cancelled
def job_dir():
    """Thư mục lưu các tệp job."""
    path = Path(settings.MEDIA_ROOT) / "bulk_jobs"
    path.mkdir(parents=True, exist_ok=True)
    return path


# Được gọi bởi: read_job, write_job
def job_path(job_id):
    """Đường dẫn tệp của một job; mã job sai định dạng thì báo lỗi."""
    if (
        not isinstance(job_id, str)
        or len(job_id) != 32
        or any(c not in "0123456789abcdef" for c in job_id)
    ):
        raise ValueError("Invalid bulk job id")
    return job_dir() / f"{job_id}.json"


# Được gọi bởi: visible_job, start, cancel_job, _cancelled, _run_job, run_job
def read_job(job_id):
    """Đọc job từ tệp."""
    path = job_path(job_id)
    if not path.is_file():
        raise ValueError("Bulk job not found")
    return json.loads(path.read_text(encoding="utf-8"))


# Được gọi bởi: launch, active_job, start, cancel_contract, cancel_job, cancel_extraction,
#   _stop_cancelled, _close_job, _run_risk, _run_staged_extract, _run_job
def write_job(job):
    """Ghi job ra tệp tạm rồi thay tệp cũ, để không bao giờ đọc phải tệp dở dang."""
    job["updated_at"] = time.time()
    path = job_path(job["id"])
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)


# Được gọi bởi: active_job, waiting_contract, risk_job, cancel_contract, cancel_extraction
def jobs():
    """Mọi job, cũ nhất trước.

    Every job file, oldest first."""
    rows = [json.loads(path.read_text(encoding="utf-8")) for path in job_dir().glob("*.json")]
    return sorted(rows, key=lambda job: job.get("created_at", 0))
