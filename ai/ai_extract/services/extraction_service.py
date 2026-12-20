"""Write GLiNER clauses into the Clause table (summaries live in summary_service)."""

import requests
from contract.contracts.models import ContractVersion
from ai.ai_extract.repositories import extraction_repository, layout_repository


# Được gọi bởi: contract_service.ContractService.extract_clauses_from_a3
class ClauseExtractService:
    """Tách điều khoản của một phiên bản hợp đồng và lưu thành các dòng Clause.

    Materialize GLiNER clause boundaries into the web's Clause rows.
    Extraction and retrieval share the same source text.
    """

    # Được gọi bởi: contract_service.ContractService.extract_clauses_from_a3
    def extract_version(self, version: ContractVersion, re_extract: bool = False) -> dict:
        """Tách điều khoản cho một phiên bản; đã có thì trả kết quả đã lưu.

        Create clauses from the same source text that retrieval and Neo4j use."""
        # lazy: the pipeline services import each other and tests patch them at their source
        from ai.ai_extract.services.contract_clause_service import prepare_contract_clauses
        from ai.ai_extract.services.contract_pipeline_service import LayoutExtractionService

        if (
            extraction_repository.exists_ai_extract_clauses_for_extract_version(version)
            and not re_extract
        ):
            return self._saved_result(version)
        run = extraction_repository.first_layout_extraction_runs_for_extract_version(version)
        if run is None and (not extraction_repository.exists_contexts_for_extract_version(version)):
            if extraction_repository.exists_files_for_extract_version(version):
                run = LayoutExtractionService().extract_version(version)
            else:
                raise ValueError("No extracted source or file for this version.")
        published = bool(run and run.structure and run.structure.get("leaves"))
        if published:
            tree = run.structure
        elif run:
            from ai.ai_extract.services.document_structure_service import structure_for_version

            tree = structure_for_version(
                version, layout_repository.structure_records(run), version.contract.title
            )
        else:
            tree = dict(
                leaves=[
                    dict(chunk_id=f"context:{c.pk}", text=c.content)
                    for c in extraction_repository.order_by_contexts_for_extract_version(version)
                ]
            )
        try:
            result = prepare_contract_clauses(tree, version)
        except requests.RequestException as error:
            raise ValueError(
                "AI Extract runtime is not reachable; start it before extracting clauses."
            ) from error
        if published:
            from ai.ai_extract.services.passage_reference_service import attach_document_references

            attach_document_references(tree)
            layout_repository.save_run(run, ["structure"])
            if result["status"] == "complete":
                from ai.ai_extract.services.document_graph_service import sync_graph

                run.structure["graph_index"] = sync_graph(run)
                layout_repository.save_run(run, ["structure"])
        if result["status"] != "complete" and not extraction_repository.exists_ai_extract_clauses_for_extract_version(version):
            raise ValueError("GLiNER found no contract clauses in this version.")
        return self._saved_result(version)

    # Được gọi bởi: ClauseExtractService.extract_version
    def _saved_result(self, version):
        """Trả về các điều khoản đã lưu của phiên bản."""
        saved = list(extraction_repository.all_ai_extract_clauses_for_extract_version(version))
        return dict(
            version_id=version.pk,
            contract_id=version.contract_id,
            total_clauses=len(saved),
            clauses=[
                dict(
                    clause_id=c.pk,
                    clause_title=c.clause_title,
                    clause_type=c.clause_type,
                    content_length=len(c.clause_content),
                )
                for c in saved
            ],
        )


# Được gọi bởi: summary_service.SummarizeService._preliminary,
#   summary_service.SummarizeService._source, summary_service.SummarizeService.summarize_version,
#   summary_service.SummaryBusy, summary_service.call_summary, summary_service.check_source_size,
#   summary_service.export_docx, summary_service.guard, summary_service.select_version,
#   summary_service.summary_lab_compare, summary_service.summary_lab_contract,
#   summary_service.summary_lab_file, summary_service.summary_lab_read,
#   summary_service.summary_lab_text, summary_service.version_file,
#   extraction_views.api_summary_export, extraction_views.extraction_api
class ExtractionError(ValueError):
    """Lỗi trích xuất hoặc tóm tắt có thể báo thẳng cho người dùng."""

    def __init__(self, message, status=400):
        """Lỗi báo cho người dùng, kèm mã trạng thái HTTP."""
        super().__init__(message)
        self.status = status

