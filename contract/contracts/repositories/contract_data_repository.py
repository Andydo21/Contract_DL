"""Database operations for contract workflows."""
from contract.contracts.models import AIAnalysis, ContractVersion
from ai.ai_extract.models import ContractSummary

def latest_analyses_by_contract(contracts):
    """contract id -> the newest analysis of its latest version, in two queries for the whole list."""
    latest_version = {}
    for contract_id, version_id in ContractVersion.objects.filter(contract__in=contracts).order_by(
            'contract_id', 'version_number').values_list('contract_id', 'id'):
        latest_version[contract_id] = version_id
    newest = {}
    for analysis in AIAnalysis.objects.filter(version_id__in=latest_version.values()).order_by('created_at', 'pk'):
        newest[analysis.version_id] = analysis
    return {contract_id: newest.get(version_id) for contract_id, version_id in latest_version.items()}


def first_files_for_get_contract_details(version):
    return version.files.first()


def first_ai_analyses_for_get_contract_details(version):
    return version.ai_analyses.order_by('-created_at').first()


def all_ai_extract_clauses_for_get_contract_details(version):
    # Clauses are created in reading order, which the whole-contract review relies on.
    return version.ai_extract_clauses.order_by('id')


def clause_places_for_get_contract_details(version):
    """clause title -> [(source pages, regions)] in reading order (titles may repeat). A region is [page, x0, y0, x1, y1] on
    the page image, in thousandths: one for every extracted block the clause was made from."""
    from django.db.models.fields.json import KeyTransform
    from ai.ai_extract.models import LayoutExtractionBlock
    run_id, stored, graph = version.layout_extraction_runs.filter(status='COMPLETED').annotate(
        stored_clauses=KeyTransform('contract_clauses', 'structure'),
        stored_graph=KeyTransform('knowledge_graph', 'structure')).values_list(
        'pk', 'stored_clauses', 'stored_graph').first() or (None, None, None)
    clauses = (stored or {}).get('clauses', [])
    blocks, block_meta = {}, {}
    if clauses:
        for pk, page, bbox, layout_type, text, sm in LayoutExtractionBlock.objects.filter(
            page__run_id=run_id
        ).values_list('pk', 'page__page_number', 'bbox', 'layout_type', 'text', 'structure_metadata'):
            if len(bbox) != 4:
                continue
            key = f'block:{pk}'
            blocks[key] = [page, *bbox]
            meta = sm or {}
            block_meta[key] = {
                'id': key,
                'page': page,
                'bbox': bbox,
                'layout_type': layout_type or 'text',
                'text_source': meta.get('text_source') or '',
                'text': (text or '')[:400],
                'table_rows': meta.get('table_rows') or [],
                'table_cells': [
                    {
                        'row': c.get('row'),
                        'column': c.get('column'),
                        'header': bool(c.get('header')),
                        'bbox': c.get('bbox'),
                        'text': (c.get('text') or '')[:160],
                    }
                    for c in (meta.get('table_cells') or [])
                    if isinstance(c, dict) and isinstance(c.get('bbox'), list) and len(c['bbox']) == 4
                ],
            }
    links = clause_links(clauses, graph or {})
    places = {}
    for index, clause in enumerate(clauses):
        sources = dict.fromkeys(':'.join(source.split(':')[:2]) for source in clause.get('source_ids', []))
        places.setdefault(clause['title'], []).append((
            clause.get('source_pages', []),
            [blocks[s] for s in sources if s in blocks],
            links[index],
            [block_meta[s] for s in sources if s in block_meta],
            (clause.get('number') or '').strip(),
        ))
    return places


def clause_links(clauses, graph):
    """For each clause, the other clauses its text is linked to: a reference ("Điều 8") to the region it names, uncertain
    when it was matched by wording only, and an entity both clauses mention."""
    owner = {}
    for index, clause in enumerate(clauses):
        for source in clause.get('source_ids', []):
            owner.setdefault(source, index)
    links = [{} for _ in clauses]

    def add(index, target, **link):
        if index is not None and target is not None and index != target:
            links[index].setdefault((link['kind'], target, link['quote']), dict(link, target_title=clauses[target]['title']))

    def around(text, name, width=70):
        """The words of text around name, so the reader sees what the other clause says about it."""
        flat = ' '.join(str(text or '').split())
        at = flat.casefold().find(name.casefold())
        if at < 0:
            return name
        start, end = max(0, at - width), min(len(flat), at + len(name) + width)
        return ('…' if start else '') + flat[start:end] + ('…' if end < len(flat) else '')

    for relation in graph.get('source_relations', []):
        if relation.get('kind') == 'references':
            kind = 'reference_uncertain' if relation.get('link_method') == 'described_similarity' else 'reference'
            add(owner.get(relation.get('from_id')), owner.get(relation.get('to_id')), kind=kind,
                quote=relation.get('mention') or relation.get('from_quote', ''),
                target_quote=' '.join(str(relation.get('to_quote', '')).split())[:160])
    mentions = {}
    for entity in graph.get('entities', []):
        index = owner.get(entity.get('source_id'))
        if index is not None and not entity.get('common_name'):
            key = entity.get('refers_to_key') or entity.get('canonical_key') or ' '.join(str(entity.get('name', '')).split()).casefold()
            mentions.setdefault(key, {}).setdefault(index, entity)
    for key, by_clause in mentions.items():
        for index, entity in by_clause.items():
            name = ' '.join(str(entity.get('name', '')).split())
            for target in by_clause:
                other = ' '.join(str(by_clause[target].get('name', '')).split())
                add(index, target, kind='entity', quote=name, role=entity.get('role', ''),
                    target_quote=around(clauses[target].get('content'), other))
    return [list(found.values()) for found in links]


def page_images_of(version):
    """[(page number, width, height, image path)] of the extraction the clause regions were measured on."""
    run = version.layout_extraction_runs.filter(status='COMPLETED').defer('structure').first()
    return list(run.pages.exclude(image_path='').values_list('page_number', 'width', 'height', 'image_path')) if run else []


def order_by_contexts_for_get_contract_details(version):
    return version.contexts.filter(context_type='raw_text').order_by('id')


def first_contract_summary_for_get_contract_details(version):
    return ContractSummary.objects.filter(version=version).exclude(summary='').first()


def create_contract_version_for_create_and_analyze_contract(contract):
    return ContractVersion.objects.create(contract=contract, version_number=1, change_summary='Phiên bản đầu tiên')


def create_contract_version_for_create_new_version(change_summary, contract, next_num):
    return ContractVersion.objects.create(contract=contract, version_number=next_num, change_summary=change_summary)


def save_contract_for_create_new_version(contract):
    return contract.save()


def get_versions_for_analyze_contract(contract, version_id):
    return contract.versions.get(id=version_id)


def delete_ai_analyses_for_analyze_contract(version):
    return version.ai_analyses.all().delete()


def exists_ai_extract_clauses_for_run_ai_analysis_via_api(version):
    return version.ai_extract_clauses.exists()




# ── Batched reads for the contract detail page: a fixed number of queries whatever the clause or version count ──

def version_of(contract, version_id):
    """The contract's version with this id, or None (also for an id that is not a number)."""
    try:
        return contract.versions.filter(pk=int(version_id)).first()
    except (TypeError, ValueError):
        return None


def clauses_with_entities(version):
    # Clauses are created in reading order, which the whole-contract review relies on.
    return version.ai_extract_clauses.order_by('id').prefetch_related('ai_extract_entities')


def reviews_of_version(version):
    from contract.contracts.models import Review
    return Review.objects.filter(analysis__version=version).select_related('user').order_by('analysis_id', 'id')


def findings_of_analysis(analysis):
    return analysis.findings.select_related('clause', 'rule')


def versions_with_latest_analysis(contract):
    """[(version, its newest analysis or None)], newest version first, in two queries."""
    versions = list(contract.versions.order_by('-version_number'))
    newest = {}
    for analysis in AIAnalysis.objects.filter(version__in=versions).order_by('created_at', 'pk'):
        newest[analysis.version_id] = analysis
    return [(version, newest.get(version.pk)) for version in versions]


def next_version_number(contract):
    from django.db.models import Max
    return (contract.versions.aggregate(top=Max('version_number'))['top'] or 0) + 1


def set_file_hash(version, digest):
    ContractVersion.objects.filter(pk=version.pk).update(file_hash=digest)
    version.file_hash = digest


def contract_list_rows(contracts, query=None, status=None):
    """The contract list, only the columns it shows, optionally filtered by a search text and a status.
    Legal texts are not contracts: administrators manage them in the administration page."""
    from django.db.models import Q
    rows = contracts.filter(legal_document__isnull=True).only('id', 'contract_code', 'title', 'contract_type', 'start_date', 'end_date', 'contract_value',
                          'status', 'created_at')
    if query:
        rows = rows.filter(Q(contract_code__icontains=query) | Q(title__icontains=query) | Q(contract_type__icontains=query))
    if status:
        rows = rows.filter(status=status)
    return rows
