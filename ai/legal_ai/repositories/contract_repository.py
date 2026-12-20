"""Authorized contracts, versions and persisted A3 evidence."""

from django.db.models import Exists, OuterRef, Prefetch, Q, Subquery
from contract.contracts.models import Contract, ContractVersion
from ai.ai_extract.models import LayoutExtractionRun
from django.urls import reverse


# ========================================================================================
# HỢP ĐỒNG và văn bản luật người dùng được xem
# ========================================================================================


# Được gọi bởi: get_visible_contract, latest_visible_versions, get_visible_version,
#   extraction_repository.contract_for, extraction_repository.visible_contract_rows,
#   extraction_repository.visible_contracts_with_versions, layout_repository.contract_for,
#   knowledge_repository.get_visible_search, ledger_api_repository.operations_for,
#   ledger_api_repository.version_for, ledger_api_repository.workspace_version
def visible_contracts(user):
    """Các hợp đồng mà người dùng được xem."""
    if not user.is_authenticated:
        return Contract.objects.none()
    if user.is_superuser:
        return Contract.objects.all()
    if not user.company_id:
        return Contract.objects.none()
    return Contract.objects.filter(company_id=user.company_id)


# Được gọi bởi: contract_search_service.search_contract, search_job_service.enqueue_comparison
def get_visible_contract(user, contract_id):
    """Lấy một hợp đồng nếu người dùng được xem."""
    return visible_contracts(user).get(pk=contract_id)


# Được gọi bởi: latest_visible_versions, provision_references
def legal_contracts(user):
    """Các văn bản pháp luật người dùng được đọc, trừ văn bản đã hết hiệu lực hoặc chưa có hiệu lực.

    Readable legal texts. A document repealed in full is never evidence; one not yet in force counts from its start date."""
    from datetime import date
    from ai.ai_extract.models import LegalDocument

    rows = Contract.objects.filter(
        Q(legal_document__status__in=(*LegalDocument.IN_FORCE, LegalDocument.UPLOADED))
        | Q(
            legal_document__status=LegalDocument.NOT_YET_IN_FORCE,
            legal_document__effective_on__lte=date.today(),
        )
    )
    if user.is_superuser:
        return rows
    readable = Q(legal_document__public=True)
    if user.company_id:
        readable |= Q(company_id=user.company_id)
    return rows.filter(readable)


# Được gọi bởi: knowledge_search_service.search_knowledge
def latest_visible_versions(user, indexed_only=False, *, limit=100, load_sources=True, legal=False):
    """Phiên bản mới nhất của từng tài liệu được xem, kèm tổng số tài liệu."""
    latest = (
        ContractVersion.objects.filter(contract_id=OuterRef("contract_id"))
        .order_by("-version_number", "-pk")
        .values("pk")[:1]
    )
    versions = (
        ContractVersion.objects.filter(
            contract__in=legal_contracts(user) if legal else visible_contracts(user),
            pk=Subquery(latest),
        )
        .select_related("contract")
        .order_by("-created_at", "-pk")
    )
    total = versions.count()
    if indexed_only:
        indexed_runs = LayoutExtractionRun.objects.filter(
            version_id=OuterRef("pk"), status="COMPLETED", dense_index_status="COMPLETED"
        )
        versions = versions.filter(Exists(indexed_runs))
    runs = LayoutExtractionRun.objects.filter(status="COMPLETED")
    if load_sources:
        runs = runs.prefetch_related("pages__blocks")
        versions = versions.prefetch_related("ai_extract_clauses", "contexts")
    else:
        runs = runs.defer("structure", "error_message", "dense_index_error")
    versions = versions.prefetch_related(Prefetch("layout_extraction_runs", queryset=runs))
    return list(versions[:limit] if limit is not None else versions), total


# Được gọi bởi: search_job_service._process_job, search_job_service.available_sources,
#   search_job_service.enqueue_search
def get_visible_version(user, version_id):
    """Lấy một phiên bản nếu người dùng được xem hợp đồng của nó."""
    return ContractVersion.objects.filter(contract__in=visible_contracts(user)).get(pk=version_id)


# Được gọi bởi: layout_service.inspect_page, contract_search_service.search_contract,
#   search_job_service.enqueue_comparison
def contract_version(contract, version_id=None):
    """Lấy phiên bản theo mã, không có mã thì lấy bản mới nhất."""
    return contract.versions.get(pk=version_id) if version_id else contract.latest_version


# ========================================================================================
# ĐOẠN NGUỒN của một phiên bản
# ========================================================================================


# Được gọi bởi: source_records, import_legal_documents.Command.handle,
#   risk_review_service.contract_from_graph, contract_search_service.answer_with_knowledge,
#   contract_search_service.compare_with_law, contract_search_service.search_contract,
#   knowledge_search_service.refresh_snapshot, knowledge_search_service.search_knowledge
def completed_extraction_run(version):
    """Lần trích xuất đã hoàn thành của phiên bản."""
    cached = getattr(version, "_prefetched_objects_cache", {}).get("layout_extraction_runs")
    if cached is not None:
        return next((run for run in cached if run.status == "COMPLETED"), None)
    return version.layout_extraction_runs.filter(status="COMPLETED").first()


# Được gọi bởi: version_sources
def source_records(version):
    """Lấy các đoạn nguồn của một phiên bản, ưu tiên khối đọc từ trang, không có thì dùng điều khoản.

    Prefer verified page blocks; preserve clause/context provenance as fallback."""
    records = []
    contract = version.contract
    common = dict(
        document_id=f"contract-version-{version.pk}",
        contract_id=contract.pk,
        version_id=version.pk,
        version_number=version.version_number,
        original_name=f"{contract.contract_code} — {contract.title}",
    )
    run = completed_extraction_run(version)
    if run:
        pages = (
            run.pages.all()
            if "pages" in getattr(run, "_prefetched_objects_cache", {})
            else run.pages.prefetch_related("blocks")
        )
        for page in pages:
            for block in page.blocks.all():
                if (
                    block.text.strip()
                    or (block.structure_metadata or {}).get("image_path")
                    or block.layout_type == "figure"
                ):
                    records.append(
                        dict(
                            common,
                            chunk_id=f"block:{block.pk}",
                            text=block.text,
                            page_number=page.page_number,
                            bbox=block.bbox,
                            layout_type=block.layout_type,
                            structure_metadata=block.structure_metadata,
                            image_path=page.image_path,
                            source_location=(block.structure_metadata or {}).get("source_location")
                            or f"Phiên bản {version.version_number}, trang {page.page_number}",
                            source_url=reverse(
                                "ai_extract_page", args=[contract.pk, page.page_number]
                            )
                            + f"?version_id={version.pk}",
                        )
                    )
    for clause in version.ai_extract_clauses.all() if not records else []:
        records.append(
            dict(
                common,
                chunk_id=f"clause:{clause.pk}",
                text=f"{clause.clause_title}\n{clause.clause_content}",
                layout_type="clause",
                bbox=[],
                source_location=f"Phiên bản {version.version_number}, điều khoản {clause.clause_title}",
                source_url=reverse("contract_detail", args=[contract.pk])
                + f"?version_id={version.pk}",
            )
        )
    if not records:
        cached = getattr(version, "_prefetched_objects_cache", {}).get("contexts")
        contexts = (
            (context for context in cached if context.context_type == "raw_text")
            if cached is not None
            else version.contexts.filter(context_type="raw_text")
        )
        for context in contexts:
            records.append(
                dict(
                    common,
                    chunk_id=f"context:{context.pk}",
                    text=context.content,
                    layout_type="context",
                    bbox=[],
                    source_location=f"Phiên bản {version.version_number}, {context.source}",
                    source_url=reverse("contract_detail", args=[contract.pk])
                    + f"?version_id={version.pk}",
                )
            )
    return records


# Được gọi bởi: contract_search_service.answer_with_knowledge,
#   contract_search_service.compare_with_law, contract_search_service.search_contract,
#   knowledge_search_service.refresh_snapshot, search_job_service.available_sources
def version_sources(version):
    """Lấy các đoạn nguồn của một phiên bản."""
    return source_records(version)


# Được gọi bởi: clause_risk_service.reference_reader
def provision_references(user, version_ids=(), run_ids=()):
    """Đọc các dẫn chiếu giữa điều luật trong những văn bản luật được chọn.

    {run id: dict(version, relations, clauses, links)} for the latest completed extraction of each legal version named
    and for the runs named (targets of cross-document citations), limited to legal texts the user may read. Only the
    reference parts of the stored tree are read: a code's tree runs to tens of megabytes."""
    from django.db.models import Max

    readable = ContractVersion.objects.filter(contract__in=legal_contracts(user)).select_related(
        "contract"
    )
    completed = LayoutExtractionRun.objects.filter(status="COMPLETED", version__in=readable)
    latest = (
        completed.filter(version_id__in=list(version_ids))
        .values("version_id")
        .annotate(last=Max("pk"))
        .values_list("last", flat=True)
    )
    rows = completed.filter(pk__in=[*latest, *run_ids]).values(
        "pk",
        "version_id",
        "structure__knowledge_graph__source_relations",
        "structure__contract_clauses__clauses",
        "structure__cross_document_links__links",
    )
    versions = {v.pk: v for v in readable.filter(pk__in={row["version_id"] for row in rows})}
    found = {}
    for row in rows:
        found[row["pk"]] = dict(
            version=versions[row["version_id"]],
            relations=row["structure__knowledge_graph__source_relations"] or [],
            clauses=row["structure__contract_clauses__clauses"] or [],
            links=row["structure__cross_document_links__links"] or [],
        )
    return found


# ========================================================================================
# CHỈ MỤC tìm kiếm đã lưu
# ========================================================================================


# Derived retrieval data stays in the repository; source facts remain in A3.
# Được gọi bởi: replace_snapshot, knowledge_search_service.indexed_corpus
def metadata_key(version):
    """Chuỗi gồm mã, tên và phiên bản hợp đồng; chuỗi đổi thì chỉ mục phải dựng lại."""
    return repr(
        (
            version.contract_id,
            version.contract.company_id,
            version.contract.contract_code,
            version.contract.title,
            version.version_number,
        )
    )


# Được gọi bởi: knowledge_search_service.refresh_snapshot
def lock_snapshot(version):
    """Khoá bản chỉ mục của phiên bản để chỉ một lượt được ghi."""
    from ai.ai_extract.models import RetrievalSnapshot

    snapshot, _ = RetrievalSnapshot.objects.get_or_create(version=version)
    snapshot = RetrievalSnapshot.objects.select_for_update().get(pk=snapshot.pk)
    version = ContractVersion.objects.select_related("contract").get(pk=version.pk)
    return snapshot, version


# Được gọi bởi: knowledge_search_service.refresh_snapshot
def replace_snapshot(snapshot, version, run, records, tree, scope):
    """Ghi lại toàn bộ bản chỉ mục tìm kiếm của một phiên bản."""
    from collections import Counter
    from ai.ai_extract.models import RetrievalPassage
    from ai.retrieval.retrieval import tokens

    rows = []
    for record in tree["leaves"]:
        if record.get("retrieval_excluded"):
            continue
        counts = dict(
            Counter(tokens(record.get("text", "") + " " + record.get("original_name", "")))
        )
        rows.append(
            RetrievalPassage(
                snapshot=snapshot, record=record, token_counts=counts, length=sum(counts.values())
            )
        )
    snapshot.passages.all().delete()
    RetrievalPassage.objects.bulk_create(rows, batch_size=500)
    snapshot.run = run
    snapshot.records, snapshot.tree = records, tree
    snapshot.graph_scope = scope
    snapshot.passage_count, snapshot.token_count = len(rows), sum(r.length for r in rows)
    snapshot.metadata_key, snapshot.schema, snapshot.dirty = metadata_key(version), 1, False
    snapshot.save()
    return snapshot


# Được gọi bởi: knowledge_search_service.indexed_corpus
def retrieval_snapshots(versions):
    """Lấy bản chỉ mục của nhiều phiên bản, chưa tải phần dữ liệu nặng."""
    from ai.ai_extract.models import RetrievalSnapshot

    return {
        s.version_id: s
        for s in RetrievalSnapshot.objects.filter(version_id__in=[v.pk for v in versions]).defer(
            "records", "tree"
        )
    }


# Được gọi bởi: knowledge_search_service.indexed_corpus
class IndexedCorpus:
    """Kho đoạn văn đã lập chỉ mục để tìm theo từ khoá; chỉ tải cả tài liệu khi cần.

    Search authorized postings; hydrate full trees only for admitted documents."""

    def __init__(self, snapshots, knowledge, rebuilt=0):
        """Gom các bản chỉ mục và tính số đoạn, độ dài trung bình để chấm điểm."""
        from collections import Counter
        from ai.retrieval.retrieval import tokens
        from threading import Lock

        self.load_lock = Lock()
        self.loaded, self.rebuilt = {}, rebuilt
        self.snapshots = snapshots
        self.knowledge = []
        for record in knowledge:
            if not record.get("retrieval_excluded"):
                counts = dict(
                    Counter(tokens(record.get("text", "") + " " + record.get("original_name", "")))
                )
                self.knowledge.append((record, counts, sum(counts.values())))
        self.count = sum(s.passage_count for s in self.snapshots.values()) + len(self.knowledge)
        self.average = (
            sum(s.token_count for s in self.snapshots.values()) + sum(r[2] for r in self.knowledge)
        ) / max(1, self.count) or 1

    def __getitem__(self, version_id):
        """Lấy cây cấu trúc của một tài liệu, lần đầu mới tải."""
        with self.load_lock:
            if version_id not in self.loaded:
                self.loaded[version_id] = self.snapshots[version_id].tree
            return self.loaded[version_id]

    # Được gọi bởi: IndexedCorpus.keyword_search, IndexedCorpus.identifier_documents
    def _matching(self, terms):
        """Các đoạn có chứa ít nhất một từ cần tìm."""
        from ai.ai_extract.models import RetrievalPassage

        if not terms:
            return []
        return list(
            RetrievalPassage.objects.filter(
                snapshot_id__in=[s.pk for s in self.snapshots.values()],
                token_counts__has_any_keys=list(terms),
            )
            .order_by("pk")
            .values_list("record", "token_counts", "length")
        ) + [r for r in self.knowledge if terms.intersection(r[1])]

    # Được gọi bởi: knowledge_search_service.search_knowledge
    def keyword_search(self, query, limit=60):
        """Tìm các đoạn khớp từ khoá nhất với câu hỏi."""
        from ai.retrieval.retrieval import tokens, rank_indexed_records

        terms = set(tokens(query))
        return rank_indexed_records(terms, self._matching(terms), self.count, self.average, limit)

    # Được gọi bởi: knowledge_search_service.search_knowledge
    def identifier_documents(self, requested):
        """Các tài liệu có đoạn chứa đủ mọi mã số được hỏi."""
        return {
            r["document_id"]
            for r, counts, _ in self._matching(set(requested))
            if set(requested).issubset(counts)
        }
