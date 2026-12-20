import hashlib
import urllib.parse
from datetime import timedelta
from pathlib import Path
from cryptography.exceptions import InvalidTag
from django.conf import settings
from django.db.models import Max
from django.db.models.functions import MD5
from django.utils import timezone
from contract.contracts.models import ContractContext, ContractFile, ContractVersion
from ai.ai_extract.models import ContractSummary, LayoutExtractionRun


# Được gọi bởi: ContractSummaryRepository.set_fallback, ContractSummaryRepository.set_provider,
#   ContractSummaryRepository.text_fingerprints, ContractSummaryRepository.file_fingerprints,
#   ContractSummaryRepository.cached_text_fingerprints,
#   ContractSummaryRepository.versions_needing_summary,
#   ContractSummaryRepository.extraction_unfinished, ContractSummaryRepository.source_file,
#   summary_service.SummarizeService._claim_run, summary_service.SummarizeService._live,
#   summary_service.SummarizeService._out_of_date, summary_service.SummarizeService._save,
#   summary_service.SummarizeService._source, summary_service.SummarizeService.summarize_version,
#   summary_service._auto_summary, summary_service._cancelled, summary_service._source_fingerprint,
#   summary_service._worker_run, summary_service.cancel, summary_service.changes_from_previous,
#   summary_service.export_docx, summary_service.get_status,
#   summary_service.resume_after_extraction, summary_service.retry_failed_runs,
#   summary_service.schedule_auto_summary, summary_service.set_status, summary_service.summary,
#   summary_service.summary_lab_contract, summary_service.summary_overview,
#   summary_service.version_file
class ContractSummaryRepository:
    """Đọc và ghi bản tóm tắt hợp đồng trong database."""

    # Được gọi bởi: summary_service.SummarizeService.summarize_version, summary_service.export_docx,
    #   summary_service.summary_lab_contract
    @staticmethod
    def get_by_version(version: ContractVersion) -> ContractSummary:
        """Bản tóm tắt đã có nội dung của một phiên bản."""
        return ContractSummary.objects.filter(version=version).exclude(summary="").first()

    # Được gọi bởi: summary_service._cancelled, summary_service.resume_after_extraction,
    #   summary_service.summary
    @staticmethod
    def summary_row(version_id):
        """Dòng tóm tắt của phiên bản, kể cả khi chưa có nội dung.

        The version's ContractSummary row whether or not it holds a summary yet (it also carries the run state and
        the fallback values), or None."""
        return ContractSummary.objects.filter(version_id=version_id).first()

    # Được gọi bởi: summary_service.changes_from_previous
    @staticmethod
    def previous_version(version: ContractVersion):
        """Phiên bản liền trước của hợp đồng."""
        return (
            version.contract.versions.filter(version_number__lt=version.version_number)
            .order_by("-version_number")
            .first()
        )

    # Được gọi bởi: summary_service.SummarizeService.summarize_version
    @staticmethod
    def set_fallback(version_id, preliminary, provider="qwen"):
        """Lưu bản tóm tắt sơ bộ để hiện tạm khi mô hình lỗi.

        Regex values to show until the model is back; marks the run for retry_summaries. A Gemini run has already
        tried every key, and repeating it would use up their quota: the user retries it."""
        ContractSummary.objects.get_or_create(version_id=version_id)
        # Merged: when a re-run fails, the details of the summary still on screen must survive.
        result = ContractSummaryRepository.stored_result(version_id)
        ContractSummary.objects.filter(version_id=version_id).update(
            result={
                **result,
                "preliminary": preliminary,
                "retry": provider == "qwen",
                "provider": provider,
            }
        )

    # Được gọi bởi: summary_service.schedule_auto_summary
    @staticmethod
    def set_provider(version_id, provider):
        """Ghi lại mô hình được chọn cho lượt tóm tắt chạy sau.

        The model chosen for a run that starts later, in another process."""
        ContractSummary.objects.get_or_create(version_id=version_id)
        result = ContractSummaryRepository.stored_result(version_id)
        ContractSummary.objects.filter(version_id=version_id).update(
            result={**result, "provider": provider}
        )

    # Được gọi bởi: ContractSummaryRepository.set_fallback, ContractSummaryRepository.set_provider,
    #   summary_service._auto_summary, summary_service._worker_run
    @staticmethod
    def stored_result(version_id):
        """Kết quả phân tích đã lưu của một phiên bản; chưa có thì trả dict rỗng."""
        row = ContractSummary.objects.filter(version_id=version_id).values("result").first()
        return row["result"] if row else {}

    # Được gọi bởi: summary_service.retry_failed_runs
    @staticmethod
    def retryable_version_ids(lost_before, provider=None):
        """Các phiên bản cần chạy lại tóm tắt: đang chờ, bị lỗi hoặc chết giữa chừng.

        Runs that are queued (an upload asked for a summary), failed because the model was down, or died with
        their process; with provider, only those asked of it."""
        waiting = ContractSummary.objects.filter(run_status="failed", result__retry=True)
        queued = ContractSummary.objects.filter(run_status="queued")
        lost = ContractSummary.objects.filter(run_status="running", run_status_at__lt=lost_before)
        rows = waiting | queued | lost
        if provider:
            rows = rows.filter(result__provider=provider)
        # A deleted contract is not summarized again.
        return list(
            rows.filter(version__contract__deleted_at__isnull=True)
            .values_list("version_id", flat=True)
        )

    # Được gọi bởi: ContractSummaryRepository.text_fingerprints
    @staticmethod
    def _text_rows():
        """Các dòng văn bản gốc kèm mã băm, để biết nội dung có đổi không."""
        # The database hashes each row, so checking every version does not transfer the contract text.
        return (
            ContractContext.objects.filter(context_type="raw_text", content__regex=r"\S")
            .annotate(digest=MD5("content"))
            .order_by("version_id", "id")
        )

    # Được gọi bởi: ContractSummaryRepository.cached_text_fingerprints,
    #   ContractSummaryRepository.versions_needing_summary, ContractSummaryRepository.source_file,
    #   summary_service.SummarizeService._out_of_date, summary_service.SummarizeService._source,
    #   summary_service._source_fingerprint, summary_service.summary
    @staticmethod
    def text_fingerprints(version_ids=None) -> dict:
        """Mã băm văn bản của từng phiên bản.

        version id -> fingerprint of its text in the database; a version without text is absent."""
        rows = ContractSummaryRepository._text_rows()
        if version_ids is not None:
            rows = rows.filter(version_id__in=version_ids)
        digests = {}
        for version_id, digest in rows.values_list("version_id", "digest"):
            digests.setdefault(version_id, []).append(digest)
        return {
            version_id: hashlib.sha256("|".join(parts).encode()).hexdigest()
            for version_id, parts in digests.items()
        }

    EXTRACTED_SOURCE = "plan-a:page:"  # raw_text rows written by extraction (layout_repository)

    # Được gọi bởi: ContractSummaryRepository.versions_needing_summary,
    #   ContractSummaryRepository.extraction_unfinished,
    #   summary_service.SummarizeService._out_of_date, summary_service.SummarizeService._source,
    #   summary_service._source_fingerprint, summary_service.summary,
    #   summary_service.summary_overview
    @staticmethod
    def file_fingerprints(version_ids) -> dict:
        """Mã băm tệp gốc, cho phiên bản chỉ có tệp tải lên.

        version id -> fingerprint of its latest file, while that file is all there is to the version: any text in
        the database was extracted from it. A version with other text, or without a file, is absent."""
        other_text = (
            ContractContext.objects.filter(version_id__in=version_ids, context_type="raw_text")
            .exclude(source__startswith=ContractSummaryRepository.EXTRACTED_SOURCE)
            .values("version_id")
        )
        rows = ContractFile.objects.filter(version_id__in=version_ids).exclude(
            version_id__in=other_text
        )
        return {
            row["version_id"]: f"file:{row['latest']}"
            for row in rows.order_by().values("version_id").annotate(latest=Max("id"))
        }

    # Được gọi bởi: ContractSummaryRepository.versions_needing_summary,
    #   summary_service.SummarizeService._out_of_date, summary_service.summary,
    #   summary_service.summary_overview
    @staticmethod
    def is_stale(stored, text_fingerprint, file_fingerprint) -> bool:
        """Bản tóm tắt có còn khớp với nội dung hiện tại không.

        Whether a summary made from `stored` no longer matches its version. Extraction saves a file's text some time
        after the upload; a summary made from that same file is not out of date because of it."""
        if file_fingerprint and stored == file_fingerprint:
            return False
        if text_fingerprint:
            return stored != text_fingerprint
        return bool(file_fingerprint and stored.startswith("file:"))

    FINGERPRINT_CACHE_SECONDS = 300

    # Được gọi bởi: summary_service.summary_overview
    @staticmethod
    def cached_text_fingerprints(version_ids) -> dict:
        """Mã băm văn bản có lưu đệm, để trang danh sách tải nhanh.

        text_fingerprints for the contract list, which polls: hashing every page of every contract on each poll is
        the expensive part. The cache key carries the count and highest id of the text rows, so a page added, replaced
        (extraction deletes and re-creates rows) or removed is seen at once; an edit in place shows within the TTL."""
        from django.core.cache import cache
        from django.db.models import Count, Max

        ids = sorted(set(version_ids))
        if not ids:
            return {}
        stamp = ContractContext.objects.filter(
            version_id__in=ids, context_type="raw_text"
        ).aggregate(top=Max("id"), n=Count("id"))
        key = (
            "summary-fingerprints:"
            + hashlib.sha256(f"{ids}|{stamp['top']}|{stamp['n']}".encode()).hexdigest()
        )
        found = cache.get(key)
        if found is None:
            found = ContractSummaryRepository.text_fingerprints(ids)
            cache.set(key, found, ContractSummaryRepository.FINGERPRINT_CACHE_SECONDS)
        return found

    # Được gọi bởi: summary_service.retry_failed_runs
    @staticmethod
    def versions_needing_summary(analysis_version="") -> dict:
        """Các phiên bản chưa có tóm tắt hoặc tóm tắt đã cũ.

        version id -> fingerprint, for text with no summary or a summary out of date with it."""
        live = ContractVersion.objects.filter(contract__deleted_at__isnull=True).values(
            "pk"
        )  # not deleted contracts
        fingerprints = ContractSummaryRepository.text_fingerprints(live)
        rows = {
            row["version_id"]: row
            for row in ContractSummary.objects.filter(version_id__in=fingerprints).values(
                "version_id",
                "summary",
                "run_status",
                "source_fingerprint",
                "analysis_version",
                "attempted_fingerprint",
                "result__provider",
            )
        }
        files = ContractSummaryRepository.file_fingerprints(list(fingerprints))
        needed = {}
        for version_id, fingerprint in fingerprints.items():
            row = rows.get(version_id)
            if row is None:
                needed[version_id] = fingerprint
                continue
            if row["run_status"] in ("queued", "running"):
                continue
            # A run refused for this same text (say, an unreadable source) would only be refused again.
            # A run refused for this same text, or one the person cancelled, waits until the text changes.
            if row["run_status"] in ("failed", "cancelled") and row["attempted_fingerprint"] in ("", fingerprint):
                continue
            # A summary the user had Gemini write is not outdated by the Qwen model it is compared with here.
            model_changed = bool(
                row["result__provider"] != "gemini"
                and row["analysis_version"]
                and analysis_version
                and row["analysis_version"] != analysis_version
            )
            # The same rule as the page, so the worker never redoes a summary shown as current.
            if (
                not row["summary"]
                or model_changed
                or ContractSummaryRepository.is_stale(
                    row["source_fingerprint"], fingerprint, files.get(version_id)
                )
            ):
                needed[version_id] = fingerprint
        return needed

    # Được gọi bởi: summary_service.SummarizeService._source
    @staticmethod
    def record_attempt(version_id, fingerprint):
        """Ghi nhận nội dung đã bị từ chối, để worker không thử lại mãi.

        A source refused before its run started: the worker leaves it alone until it changes."""
        ContractSummary.objects.get_or_create(version_id=version_id)
        ContractSummary.objects.filter(version_id=version_id).update(
            attempted_fingerprint=fingerprint
        )

    # Được gọi bởi: summary_service.summary_overview
    @staticmethod
    def latest_versions(contracts) -> dict:
        """Mã phiên bản mới nhất của từng hợp đồng.

        contract id -> id of its highest version."""
        latest = {}
        for contract_id, version_id in (
            ContractVersion.objects.filter(contract__in=contracts)
            .order_by("contract_id", "version_number")
            .values_list("contract_id", "id")
        ):
            latest[contract_id] = version_id
        return latest

    # Được gọi bởi: summary_service.summary_overview
    @staticmethod
    def summary_rows(version_ids) -> dict:
        """Dữ liệu tóm tắt của nhiều phiên bản, tra theo mã phiên bản."""
        return {
            row["version_id"]: row
            for row in ContractSummary.objects.filter(version_id__in=version_ids).values(
                "version_id",
                "summary",
                "result",
                "run_status",
                "run_error",
                "run_status_at",
                "source_fingerprint",
            )
        }

    # Được gọi bởi: summary_service.set_status
    @staticmethod
    def set_run_status(version_id, state, error=""):
        """Đổi trạng thái lượt tóm tắt mà không đổi thời điểm cập nhật nội dung.

        Uses update() so a state change does not move updated_at, the time the summary text was generated."""
        if not ContractVersion.objects.filter(pk=version_id).exists():
            return
        ContractSummary.objects.get_or_create(version_id=version_id)
        rows = ContractSummary.objects.filter(version_id=version_id)
        if state == "failed":  # a run the person cancelled stays cancelled when its call fails afterwards
            rows = rows.exclude(run_status="cancelled")
        rows.update(run_status=state, run_error=error, run_status_at=timezone.now())

    # Được gọi bởi: summary_service.SummarizeService._claim_run, summary_service.get_status
    @staticmethod
    def run_status(version_id):
        """Trạng thái, lỗi và thời điểm của lượt tóm tắt gần nhất."""
        return (
            ContractSummary.objects.filter(version_id=version_id)
            .exclude(run_status="")
            .values("run_status", "run_error", "run_status_at")
            .first()
        )

    # Được gọi bởi: summary_service.cancel
    @staticmethod
    def cancel_run(version_id, error="", fingerprint="") -> bool:
        """Đánh dấu huỷ lượt tóm tắt đang chờ hoặc đang chạy.

        Mark a queued or running run as cancelled; False when nothing was in progress. The run's own process
        notices it before saving (still_running) and throws its answer away. fingerprint: the source a queued run
        would have read, so the worker leaves it alone until that changes (a running run recorded it already)."""
        rows = ContractSummary.objects.filter(version_id=version_id)
        now = timezone.now()
        queued = rows.filter(run_status="queued").update(
            run_status="cancelled", run_error=error, run_status_at=now, attempted_fingerprint=fingerprint
        )
        running = rows.filter(run_status="running").update(
            run_status="cancelled", run_error=error, run_status_at=now
        )
        return bool(queued or running)

    # Được gọi bởi: summary_service.SummarizeService._live
    @staticmethod
    def still_running(version_id, started_at) -> bool:
        """Lượt tóm tắt này còn hiệu lực không.

        The run claimed at started_at is still the live one: not cancelled, not taken over by a later run."""
        return ContractSummary.objects.filter(
            version_id=version_id, run_status="running", run_status_at=started_at
        ).exists()

    # Được gọi bởi: summary_service.SummarizeService._claim_run
    @staticmethod
    def try_start_run(version_id, lease_seconds, fingerprint="") -> bool:
        """Giành quyền chạy, để không có hai lượt tóm tắt cùng lúc.

        Atomically claim the run; a 'running' state older than the lease belongs to a dead process."""
        ContractSummary.objects.get_or_create(version_id=version_id)
        now = timezone.now()
        return (
            ContractSummary.objects.filter(version_id=version_id)
            .exclude(
                run_status="running",
                run_status_at__gte=now - timedelta(seconds=lease_seconds),
            )
            .update(
                run_status="running",
                run_error="",
                run_status_at=now,
                attempted_fingerprint=fingerprint,
            )
            == 1
        )

    # Được gọi bởi: summary_service.SummarizeService._save
    @staticmethod
    def create_or_update(
        version: ContractVersion,
        summary: str,
        model_id: str = "",
        result=None,
        fingerprint="",
        analysis_version="",
    ) -> ContractSummary:
        """Lưu bản tóm tắt mới; bản cũ được giữ lại một bước để xem lại."""
        # The text a new run replaces stays readable from the panel (one step back, not a full history).
        old = ContractSummary.objects.filter(version=version).exclude(summary="").first()
        if result is not None and old is not None:
            replaced = old.summary != summary
            previous = (
                dict(
                    summary=old.summary,
                    model_id=old.model_id,
                    updated_at=old.updated_at.isoformat(),
                )
                if replaced
                else (old.result or {}).get("previous")
            )
            result = {**result, **({"previous": previous} if previous else {})}
        obj, _ = ContractSummary.objects.update_or_create(
            version=version,
            defaults={
                "summary": summary,
                **({"model_id": model_id} if model_id else {}),
                **({"result": result} if result is not None else {}),
                "source_fingerprint": fingerprint,
                "analysis_version": analysis_version,
            },
        )
        return obj

    # Được gọi bởi: summary_service._auto_summary, summary_service._worker_run
    @staticmethod
    def version_by_id(version_id) -> ContractVersion:
        """Lấy phiên bản hợp đồng theo mã."""
        return ContractVersion.objects.select_related("contract").get(pk=version_id)

    # Được gọi bởi: summary_service.summary, summary_service.summary_lab_contract
    @staticmethod
    def versions_of(contract):
        """Mọi phiên bản của hợp đồng, theo số phiên bản tăng dần."""
        return contract.versions.order_by("version_number")

    # Được gọi bởi: ContractSummaryRepository.source_file, summary_service.summary,
    #   summary_service.summary_lab_contract
    @staticmethod
    def latest_file(version: ContractVersion):
        """Tệp mới nhất của phiên bản."""
        return version.files.order_by("-id").first()

    # Được gọi bởi: ContractSummaryRepository.source_file, summary_service.summary,
    #   summary_service.summary_lab_contract
    @staticmethod
    def display_name(record):
        """Tên tệp đọc được, đã giải mã tiếng Việt.

        File names are stored from the media URL, so Vietnamese names arrive percent-encoded."""
        return urllib.parse.unquote(record.file_name) if record and record.file_name else None

    # Được gọi bởi: ContractSummaryRepository.source_file, summary_service.summary_lab_contract
    @staticmethod
    def stored_text(version: ContractVersion) -> str:
        """Toàn bộ văn bản của hợp đồng trong database.

        The contract text kept in the database (one raw_text row per page or per manual entry)."""
        rows = (
            version.contexts.filter(context_type="raw_text")
            .order_by("id")
            .values_list("content", flat=True)
        )
        return "\n\n".join(row.strip() for row in rows if row and row.strip())

    # Được gọi bởi: ContractSummaryRepository.source_file, summary_service.summary
    @staticmethod
    def extraction_unfinished(version_id) -> bool:
        """Trích xuất chưa xong, tức là văn bản mới có một phần.

        Extraction saves its text page by page: until one run completes, that text is only part of the file."""
        states = set(
            LayoutExtractionRun.objects.filter(version_id=version_id)
            .order_by()
            .values_list("status", flat=True)
        )
        return (
            bool(states)
            and "COMPLETED" not in states
            and version_id in ContractSummaryRepository.file_fingerprints([version_id])
        )

    # Được gọi bởi: summary_service.version_file
    @staticmethod
    def source_file(version: ContractVersion, from_upload=False):
        """Nội dung để tóm tắt: ưu tiên văn bản đã trích, không có thì dùng tệp gốc.

        What to summarize: {'name', 'data', 'origin'}. The text in the database comes first and goes to
        ai_summary as a plain text file; the decrypted upload is the fallback. None when there is neither.
        from_upload: read the upload even when there is text; always so while extraction has saved only some pages.
        """
        from_upload = from_upload or ContractSummaryRepository.extraction_unfinished(version.id)
        # Taken before the text: if the text changes in between, the summary correctly shows as out of date.
        fingerprint = ContractSummaryRepository.text_fingerprints([version.id]).get(version.id)
        text = "" if from_upload else ContractSummaryRepository.stored_text(version)
        if text:
            return {
                "name": "contract_text.txt",
                "data": text.encode("utf-8"),
                "origin": "database",
                "fingerprint": fingerprint,
            }
        record = ContractSummaryRepository.latest_file(version)
        if not record or not record.file_path:
            return None
        from contract.core.services.document_encryption_service import decrypt_pdf

        root = Path(settings.MEDIA_ROOT).resolve()
        relative = urllib.parse.unquote(record.file_path).lstrip("/\\")
        prefix = settings.MEDIA_URL.strip("/\\")
        if prefix and relative.startswith(f"{prefix}/"):
            relative = relative[len(prefix) + 1 :]
        path = (root / relative).resolve()
        if not path.is_relative_to(root):
            raise ValueError("Đường dẫn file nằm ngoài kho hợp đồng.")
        try:
            data = decrypt_pdf(path.read_bytes())
        except (OSError, InvalidTag, ValueError) as error:
            raise ValueError(
                f"Không đọc/giải mã được file {ContractSummaryRepository.display_name(record) or path.name}."
            ) from error
        return {
            "name": ContractSummaryRepository.display_name(record) or path.name,
            "data": data,
            "origin": "file",
            "fingerprint": f"file:{record.id}",
        }
