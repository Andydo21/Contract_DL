"""Write GLiNER clauses into the Clause table (summaries live in summary_service)."""

import requests
from contract.contracts.models import ContractVersion
from ai.ai_extract.repositories import clause_extract_data_repository as data_repository
from ai.ai_extract.repositories import layout_repository


class ClauseExtractService:
    """
    Materialize GLiNER clause boundaries into the web's Clause rows.
    Extraction and retrieval share the same source text.
    """

    def extract_version(self, version: ContractVersion, re_extract: bool = False) -> dict:
        """Create clauses from the same source text that retrieval and Neo4j use."""
        # lazy: the pipeline services import each other and tests patch them at their source
        from ai.ai_extract.services.contract_clause_service import prepare_contract_clauses
        from ai.ai_extract.services.contract_pipeline_service import LayoutExtractionService

        if (
            data_repository.exists_ai_extract_clauses_for_extract_version(version)
            and not re_extract
        ):
            return self._saved_result(version)
        run = data_repository.first_layout_extraction_runs_for_extract_version(version)
        if run is None and (not data_repository.exists_contexts_for_extract_version(version)):
            if data_repository.exists_files_for_extract_version(version):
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
                    for c in data_repository.order_by_contexts_for_extract_version(version)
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
        if result["status"] != "complete" and not data_repository.exists_ai_extract_clauses_for_extract_version(version):
            raise ValueError("GLiNER found no contract clauses in this version.")
        return self._saved_result(version)

    def _saved_result(self, version):
        saved = list(data_repository.all_ai_extract_clauses_for_extract_version(version))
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


class ExtractionError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status

