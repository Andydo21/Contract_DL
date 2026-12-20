"""Contract-version selection and clause access for extraction workflows."""

import collections
from contract.contracts.models import ContractVersion
from ai.ai_extract.models import Clause
from ai.legal_ai.repositories.contract_repository import visible_contracts


# ========================================================================================
# CHỌN hợp đồng và phiên bản
# ========================================================================================


# Được gọi bởi: summary_service.select_version
def contract_for(user, contract_id):
    """Lấy hợp đồng mà người dùng được xem, kèm các điều khoản."""
    return (
        visible_contracts(user).prefetch_related("versions__ai_extract_clauses").get(pk=contract_id)
    )


# Được gọi bởi: summary_service.summary_lab_page
def visible_contracts_with_versions(user):
    """Các hợp đồng người dùng được xem, kèm phiên bản, mới nhất trước."""
    return list(visible_contracts(user).prefetch_related("versions").order_by("-created_at", "-pk"))


# Được gọi bởi: summary_service.summary_overview
def visible_contract_rows(user):
    """Danh sách hợp đồng người dùng được xem, không gồm văn bản luật.

    The rows of the contract list, which shows no legal texts."""
    rows = visible_contracts(user).filter(legal_document__isnull=True)
    return list(rows.values("id", "contract_code", "title", "end_date"))


# Được gọi bởi: summary_service.select_version
def version_for(contract, version_id=None):
    """Phiên bản được chọn, hoặc phiên bản mới nhất nếu không chỉ định."""
    return contract.versions.get(pk=version_id) if version_id else contract.latest_version


# Được gọi bởi: layout_service._stage_entities
def is_legal_document(version):
    """Tài liệu này có phải văn bản pháp luật trong kho không."""
    from ai.ai_extract.models import LegalDocument

    return LegalDocument.objects.filter(contract_id=version.contract_id).exists()


# ========================================================================================
# LƯU điều khoản và thực thể
# ========================================================================================


# Được gọi bởi: contract_clause_service.prepare_contract_clauses
def replace_contract_clauses(version, clauses):
    """Xoá các điều khoản cũ và lưu điều khoản mới của phiên bản.

    Replace one version's clauses.
    The clauses' GLiNER entities follow once the headings are settled (replace_clause_entities)."""
    from django.db import transaction

    with transaction.atomic():
        # Lock the version so two runs cannot write its clauses at once.
        ContractVersion.objects.select_for_update().get(pk=version.pk)
        version.ai_extract_clauses.all().delete()
        saved = [
            Clause.objects.create(
                version=version,
                clause_type=item["clause_type"],
                clause_title=item["title"],
                clause_content=item["content"],
            )
            for item in clauses
        ]
    return saved


# Được gọi bởi: layout_service._refresh_clause_entities
def replace_clause_entities(version, clauses, entities):
    """Lưu thực thể vào đúng điều khoản chứa nó.

    Store each GLiNER entity under the clause whose passages it was read from: one row per name per clause,
    next to the parties' rows.
    Clauses are matched to the stored rows as in update_clause_contents. Returns rows written, or None when the
    stored clauses no longer match the tree."""
    from django.db import transaction
    from ai.ai_extract.models import ExtractedEntity

    rows = list(Clause.objects.filter(version=version).order_by("pk"))
    if len(rows) != len(clauses) or any(
        row.clause_title != item["title"] for row, item in zip(rows, clauses)
    ):
        return None
    owner = {}
    for row, item in zip(rows, clauses):
        for source in item.get("source_ids", []):
            owner.setdefault(source, []).append(
                (row, " ".join(str(item.get("content") or "").split()))
            )
    found, spellings, roles = {}, {}, {}
    for entity in entities:
        # A name that does not link is still listed when the model review kept it (a date, an account number);
        # without that review only amounts and periods are.
        listed = entity.get("reviewed") or entity.get("label") in {"số tiền", "thời hạn"}
        if entity.get("common_name") and not listed:
            continue
        name = " ".join(str(entity.get("name") or "").split())
        if not name or (entity.get("common_name") and not entity.get("reviewed") and not any(c.isalpha() for c in name)):
            continue
        key = entity.get("identity_name_key") or name.casefold()
        spellings.setdefault(key, collections.Counter())[name] += 1
        if entity.get("role"):
            roles.setdefault(key, {})[str(entity["role"])] = None
        for source in entity.get("source_ids") or [entity.get("source_id")]:
            # A block split between clauses belongs to the one whose words hold the name.
            candidates = owner.get(source, [])
            for row in [row for row, words in candidates if len(candidates) == 1 or name in words]:
                current = found.get((row.pk, key))
                if current is None or entity.get("confidence", 0) > current.confidence_score:
                    found[(row.pk, key)] = ExtractedEntity(
                        clause=row,
                        entity_type=entity.get("entity_type") or "ENTITY",
                        entity_value=name[:2000],
                        role=str(entity.get("role") or "")[:500],
                        normalized_value=key,
                        confidence_score=round(float(entity.get("confidence") or 0), 2),
                    )
    # "PHAN VĂN Y" and "Phan Văn Y" are one name: one spelling (the most frequent) and all its roles on every row.
    for row in found.values():
        row.entity_value = spellings[row.normalized_value].most_common(1)[0][0][:2000]
        row.role = " / ".join(roles.get(row.normalized_value, {}))[:500]
    with transaction.atomic():
        # The parties' rows came with the clauses and stay.
        ExtractedEntity.objects.filter(clause__version=version).exclude(
            entity_type__startswith="PARTY"
        ).delete()
        ExtractedEntity.objects.bulk_create(found.values())
    return len(found)


# Được gọi bởi: layout_service._stage_headings
def update_clause_contents(version, clauses):
    """Cập nhật nội dung điều khoản mà giữ nguyên mã, để kết quả rủi ro không mất liên kết.

    Bring the stored clauses' text up to the extraction tree in place (the heading step trims the heading lines of
    the next group from an article's end); rows keep their ids, so risk findings stay linked. Clauses are matched in
    order and by title; a list that no longer matches is left for the next clause split. Returns rows updated."""
    rows = list(Clause.objects.filter(version=version).order_by("pk"))
    if len(rows) != len(clauses) or any(
        row.clause_title != item["title"] for row, item in zip(rows, clauses)
    ):
        return 0
    changed = []
    for row, item in zip(rows, clauses):
        if row.clause_content != item["content"]:
            row.clause_content = item["content"]
            changed.append(row)
    Clause.objects.bulk_update(changed, ["clause_content"])
    return len(changed)


# ========================================================================================
# ĐỌC dữ liệu đã có của một phiên bản
# ========================================================================================


# Được gọi bởi: extraction_service.ClauseExtractService.extract_version
def first_layout_extraction_runs_for_extract_version(version):
    """Lần trích xuất hoàn tất gần nhất của phiên bản."""
    return version.layout_extraction_runs.filter(status="COMPLETED").first()


# Được gọi bởi: extraction_service.ClauseExtractService.extract_version
def exists_contexts_for_extract_version(version):
    """Phiên bản đã có văn bản gốc chưa."""
    return version.contexts.filter(context_type="raw_text").exists()


# Được gọi bởi: extraction_service.ClauseExtractService.extract_version
def exists_files_for_extract_version(version):
    """Phiên bản có tệp đính kèm không."""
    return version.files.exclude(file_path="").exists()


# Được gọi bởi: extraction_service.ClauseExtractService.extract_version
def exists_ai_extract_clauses_for_extract_version(version):
    """Phiên bản đã có điều khoản chưa."""
    return version.ai_extract_clauses.exists()


# Được gọi bởi: extraction_service.ClauseExtractService.extract_version
def order_by_contexts_for_extract_version(version):
    """Các đoạn văn bản gốc của phiên bản, theo thứ tự lưu."""
    return version.contexts.filter(context_type="raw_text").order_by("id")


# Được gọi bởi: extraction_service.ClauseExtractService._saved_result
def all_ai_extract_clauses_for_extract_version(version):
    """Mọi điều khoản đã trích của phiên bản."""
    return version.ai_extract_clauses.all()
