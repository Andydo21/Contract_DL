"""Bulk work on many documents from the A3 dashboard: rerun the graph of documents already extracted, or extract
documents just uploaded, one after another in a background process.

A rerun goes in order and each document links only to the documents already done in the job and to those outside it;
the later ones link back when their turn comes (see passage_reference_service.link_documents), so every pair of documents
is linked once, on both sides' new trees. One job runs at a time: the GPU runtime serves one document anyway.
The job's state is a JSON file the background process rewrites as it goes; the dashboard polls it."""

import json
import os
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

from django.conf import settings

from shared.ai_provider import current, using

MODES = ("rerun", "extract", "risk", "summary")
TERMINAL = {"complete", "partial", "failed"}
SKIPPED = "cancelled"


def job_dir():
    path = Path(settings.MEDIA_ROOT) / "bulk_jobs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def job_path(job_id):
    if (
        not isinstance(job_id, str)
        or len(job_id) != 32
        or any(c not in "0123456789abcdef" for c in job_id)
    ):
        raise ValueError("Invalid bulk job id")
    return job_dir() / f"{job_id}.json"


def read_job(job_id):
    path = job_path(job_id)
    if not path.is_file():
        raise ValueError("Bulk job not found")
    return json.loads(path.read_text(encoding="utf-8"))


def write_job(job):
    job["updated_at"] = time.time()
    path = job_path(job["id"])
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)


def alive(pid):
    try:
        os.kill(pid, 0)
    except (OSError, TypeError):
        return False
    return True


def jobs():
    """Every job file, oldest first."""
    rows = [json.loads(path.read_text(encoding="utf-8")) for path in job_dir().glob("*.json")]
    return sorted(rows, key=lambda job: job.get("created_at", 0))


def runs_jobs():
    """Whether this process starts jobs: the AI service does when there is one; otherwise the web process itself."""
    from .ai_service_client import delegated

    return not delegated()


def active_job():
    """The job running now, if any. One whose process died is closed as failed; when none runs, the oldest job waiting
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
    return None


def waiting_contract(contract_id):
    """Whether a job that has not finished still has this contract to process."""
    return any(
        item["contract_id"] == contract_id and item["status"] in {"waiting", "running"}
        for job in jobs()
        if job["status"] not in TERMINAL
        for item in job["items"]
    )


def risk_job(contract_id):
    """The contract's newest risk analysis job as the contract page follows it, or None."""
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


def cancel_contract(contract_id):
    """The contract is being deleted: its items still waiting in a job are dropped, so the job goes on with the other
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


def cancel_job(user, job_id):
    """Cancel a waiting or running bulk job (owner or superuser). Marks waiting items skipped so no further items start."""
    import signal
    from django.core.exceptions import PermissionDenied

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


def cancel_extraction(user, contract_id):
    """A manager stops a contract's extraction. Its waiting items are dropped; a job already running it gets a cancel
    file, which the process that started it reads (see active_job): the web cannot reach a pid in another container.
    Returns whether there was anything to cancel."""
    from django.core.exceptions import PermissionDenied
    from contract.core.services.access_service import is_manager
    from ai.ai_extract.repositories import layout_repository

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


def _stop_cancelled(job):
    """On the job's own host: stop a job someone cancelled (see cancel_extraction) and mark its unfinished runs failed."""
    import signal
    from ai.ai_extract.repositories import layout_repository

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


def _cancelled(job_id, contract_id):
    """Whether the item was dropped since the job read its file (the web process writes the cancellation)."""
    try:
        return any(
            i["contract_id"] == contract_id and i["status"] == SKIPPED
            for i in read_job(job_id)["items"]
        )
    except (ValueError, OSError):
        return False


def _clean_deleted(contract):
    """A contract deleted while its item ran: whatever the extraction wrote to the graph or vectors goes too."""
    from ai.ai_extract.repositories import layout_repository

    if contract is None or layout_repository.contract_exists(contract.pk):
        return False
    from .layout_service import delete_indexes

    try:
        delete_indexes(contract.company_id, contract.pk)
    except Exception:
        import logging

        logging.getLogger(__name__).exception(
            "Could not clean the index of deleted contract %s", contract.pk
        )
    return True


def launch(job):
    job["status"] = "queued"
    write_job(job)
    log = open(job_dir() / f"{job['id']}.log", "ab")
    process = subprocess.Popen(
        [sys.executable, "manage.py", "bulk_documents", "--job", job["id"]],
        cwd=str(settings.BASE_DIR),
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    job["pid"], job["host"] = process.pid, socket.gethostname()
    write_job(job)
    return job


def latest_job(user):
    for path in sorted(job_dir().glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        job = json.loads(path.read_text(encoding="utf-8"))
        if job.get("user_id") == user.pk or user.is_superuser:
            return job
    return None


def start(user, contract_ids, mode, options=None):
    """Queue documents for one background job and start it. options: extraction options (force_ocr)."""
    from django.core.exceptions import PermissionDenied
    from contract.core.services.access_service import is_manager
    from ai.ai_extract.repositories import layout_repository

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
    # One job at a time: the GPU runtime serves one document anyway. A new job waits for the one running.
    running = active_job()
    return read_job(job["id"]) if running is None or running["id"] != job["id"] else running


def run_queue(poll_seconds=3, once=False):
    """The AI service's job loop: start the oldest waiting job whenever none runs (see active_job)."""
    while True:
        active_job()
        if once:
            return
        time.sleep(poll_seconds)


def extract_after_upload(user, contract_id):
    """Start extracting a document just uploaded; an account that may not run extraction leaves it for a manager."""
    from django.core.exceptions import PermissionDenied

    if not getattr(settings, "AI_EXTRACT_ON_UPLOAD", True):
        return None
    try:
        return start(user, [contract_id], "extract")
    except (PermissionDenied, ValueError):
        return None


def analyze_after_extraction(user_id, contract):
    """A contract just extracted goes on to its missing summary and its risk analysis, with the model its extraction job was asked with. A law is
    not analysed; a version already analysed is left alone, because a new analysis deletes the old one and its reviews."""
    from ai.ai_extract.repositories import layout_repository
    from .summary_service import resume_after_extraction

    try:
        resume_after_extraction(contract.latest_version)
    except Exception:
        import logging

        logging.getLogger(__name__).exception(
            "Could not queue the summary of contract %s", contract.pk
        )
    try:
        if layout_repository.is_legal_contract(
            contract.pk
        ) or layout_repository.has_risk_analysis(contract.latest_version):
            return None
        return start(layout_repository.user_by_id(user_id), [contract.pk], "risk")
    except Exception:  # the extraction succeeded whatever happens here; the page still has its button
        import logging

        logging.getLogger(__name__).exception(
            "Could not queue the risk analysis of contract %s", contract.pk
        )
        return None


def _run_staged_extract(job_id, job, contracts):
    """Run multi-document extraction stage-by-stage so each GPU model loads once per batch."""
    from ai.ai_extract.repositories import layout_repository
    from .layout_service import LayoutExtractionService, finish_extraction_batch

    service = LayoutExtractionService()
    options = job.get("options", {})
    staged, by_run, failed = [], {}, set()
    done_count = 0
    # Phase 1: OCR all documents while Surya + VietOCR stay loaded on GPU.
    for item in job["items"]:
        contract = contracts.get(item["contract_id"])
        if (
            item["status"] == SKIPPED
            or _cancelled(job_id, item["contract_id"])
            or not layout_repository.contract_exists(item["contract_id"])
        ):
            item.update(
                status=SKIPPED,
                error=item.get("error") or "Hợp đồng đã bị xoá",
                finished_at=time.time(),
            )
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
    processed = [i for i in job["items"] if i["status"] != SKIPPED]
    job["status"] = (
        "failed"
        if processed and len(failed) == len(processed)
        else "partial"
        if failed
        else "complete"
    )
    write_job(job)
    active_job()
    return job


def run_job(job_id):
    """Background side: process each document in order, with the model chosen by whoever started the job."""
    with using(read_job(job_id).get("provider")):
        return _run_job(job_id)


def _run_job(job_id):
    """Process each document in order and record its outcome."""
    from ai.ai_extract.repositories import layout_repository
    from .inference_runtime_service import PipelineProgress
    from .layout_service import (
        LayoutExtractionService,
        rebuild_document_graph,
        link_related_documents,
        rebuild_vector_indexes,
    )

    job = read_job(job_id)
    job.update(status="running", pid=os.getpid())
    write_job(job)
    contracts = layout_repository.contracts_by_ids(i["contract_id"] for i in job["items"])
    if job["mode"] == "extract" and len(job["items"]) > 1:
        return _run_staged_extract(job_id, job, contracts)
    finished, failed = [], set()
    for index, item in enumerate(job["items"]):
        contract = contracts.get(item["contract_id"])
        if (
            item["status"] == SKIPPED
            or _cancelled(job_id, item["contract_id"])
            or not layout_repository.contract_exists(item["contract_id"])
        ):
            item.update(
                status=SKIPPED,
                error=item.get("error") or "Hợp đồng đã bị xoá",
                finished_at=time.time(),
            )
            job["done"] = index + 1
            write_job(job)
            continue
        item.update(status="running", started_at=time.time())
        write_job(job)
        try:
            if contract is None or contract.latest_version is None:
                raise ValueError("Contract or version no longer exists")
            run = layout_repository.latest_run(contract.latest_version, completed=True)
            if job["mode"] == "risk":
                if run is None:
                    raise ValueError("Hợp đồng chưa trích xuất xong; chưa thể phân tích rủi ro.")
                from contract.contracts.services.contract_service import ContractService

                def progress(stage, done, total, item=item):
                    item["progress"] = dict(stage=stage, done=done, total=total)
                    write_job(job)

                ContractService().analyze_contract(
                    contract.pk,
                    user=layout_repository.user_by_id(job["user_id"]),
                    progress=progress,
                )
            elif job["mode"] == "summary":
                from .summary_service import SummarizeService, select_version

                _, version = select_version(
                    layout_repository.user_by_id(job["user_id"]),
                    contract.pk,
                    job.get("options", {}).get("version_id"),
                )
                SummarizeService().summarize_version(version)
            elif job["mode"] == "rerun" and run is not None:
                # Documents later in this job that already have a graph link back to this one when they run.
                waiting = {i["contract_id"] for i in job["items"][index + 1 :]} - {contract.pk}
                rebuild_document_graph(
                    layout_repository.run_with_contract(run.pk), deferred_contract_ids=waiting
                )
                list(rebuild_vector_indexes(contract.latest_version.pk, dense_only=True))
                finished.append((run.pk, waiting))
            else:
                run = LayoutExtractionService().extract_version(
                    contract.latest_version, **job.get("options", {})
                )
                if run.status != "COMPLETED":
                    raise RuntimeError(run.error_message or f"Extraction ended {run.status}")
                # Queued before this item ends, so the page following it never sees a gap between the two.
                if job["mode"] == "extract":
                    analyze_after_extraction(job["user_id"], contract)
            item.update(status="complete", run_id=run.pk if run else None)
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
            link_related_documents(run, PipelineProgress(run.pk))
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
    return job
