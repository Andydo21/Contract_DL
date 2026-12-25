from contract.contracts.repositories import document_download_data_repository as data_repository
from django.core.exceptions import ObjectDoesNotExist
from contract.contracts.services.contract_service import ContractService
from contract.core.services.results import ServiceResult
from contract.core.services.access_service import check_contract_permission as _check_contract_permission
contract_service = ContractService()


def _attachment(data, content_type, filename):
    from django.utils.http import content_disposition_header
    response = ServiceResult(data, content_type=content_type)
    # filename*=UTF-8''… keeps a Vietnamese file name intact in the browser.
    response['Content-Disposition'] = content_disposition_header(True, filename)
    return response


def _rendered_pdf(contract, version, text, filename):
    """A PDF typeset from the contract's text, for a file that is not a PDF or cannot be read."""
    from contract.contracts.services.pdf_rendering_service import generate_pdf_from_text
    if not text:
        details = contract_service.get_contract_details(contract.id, version_id=version.id) or {}
        text = details.get('raw_content') or contract.title or ''
    pdf = generate_pdf_from_text(title=contract.title or filename, contract_code=contract.contract_code, text_content=text)
    return _attachment(pdf, 'application/pdf', filename)


def download_file(file_id, user, content_type):
    """The stored file as uploaded (decrypted); a file that cannot be read is replaced by a PDF of the contract text."""
    import mimetypes
    import os
    from contract.contracts.models import ContractFile
    from contract.core.services.stored_file_service import read_decrypted
    try:
        cf = data_repository.get_contract_file_for_download_file(file_id)
        if not _check_contract_permission(user, cf.version.contract):
            return ServiceResult('Permission Denied: You do not have access to this file.', status=403, content_type='text/html')
    except ContractFile.DoesNotExist:
        raise ObjectDoesNotExist('File not found')
    data = read_decrypted(cf.file_path)
    if data is not None:
        if cf.file_name.lower().endswith('.pdf') and data.startswith(b'%PDF'):
            return _attachment(data, 'application/pdf', cf.file_name)
        return _attachment(data, mimetypes.guess_type(cf.file_name)[0] or 'application/octet-stream', cf.file_name)
    return _rendered_pdf(cf.version.contract, cf.version, '', os.path.splitext(cf.file_name)[0] + '.pdf')


def _page_source(contract_id, user, query, page_number=None):
    """(pages of the extraction, or only the page asked for; PDF bytes or None) of the version asked for. The extraction's own page images come first:
    the clause regions are measured on them, and a page scanned sideways was turned upright there."""
    from django.core.exceptions import PermissionDenied
    from contract.contracts.repositories.contract_data_repository import page_images_of, version_of
    from contract.core.services.stored_file_service import physical_path, read_decrypted
    contract = data_repository.get_contract_for_download_contract_pdf(contract_id)
    if not _check_contract_permission(user, contract):
        raise PermissionDenied('Bạn không có quyền xem hợp đồng này.')
    version = version_of(contract, query['version_id']) if query.get('version_id') else contract.latest_version
    if version is None:
        raise ObjectDoesNotExist('Version not found')
    pages = [(number, width, height, physical_path(path)) for number, width, height, path in page_images_of(version)
             if page_number in (None, number)]
    if pages and pages[0][3] and pages[0][3].is_file():
        return pages, None
    stored = data_repository.first_files_for_download_contract_pdf(version)
    data = read_decrypted(stored.file_path) if stored else None
    return [], data if data and data.startswith(b'%PDF') else None


def contract_pages(contract_id, user, query):
    """The size of every page, for the reader on the contract page; none for a document without pages (pasted text, Word)."""
    import fitz
    pages, data = _page_source(contract_id, user, query)
    if data:
        with fitz.open(stream=data, filetype='pdf') as pdf:
            pages = [(number, page.rect.width, page.rect.height, None) for number, page in enumerate(pdf, 1)]
    return ServiceResult({'pages': [{'number': number, 'width': width, 'height': height} for number, width, height, _ in pages]})


def contract_page_image(contract_id, page_number, user, query):
    import fitz
    pages, data = _page_source(contract_id, user, query, page_number)
    image = None
    if data:
        with fitz.open(stream=data, filetype='pdf') as pdf:
            if 1 <= page_number <= len(pdf):
                image = pdf[page_number - 1].get_pixmap(dpi=150).tobytes('png')
    elif pages:
        image = pages[0][3].read_bytes()
    if image is None:
        raise ObjectDoesNotExist('Page not found')
    response = ServiceResult(image, content_type='image/png')
    response['Cache-Control'] = 'private, no-store'  # a re-extracted page must show at once, not the browser's old copy
    return response


def download_contract_pdf(contract_id, user, query):
    """The version's document as a PDF: the uploaded PDF itself, or one typeset from its text."""
    from contract.contracts.models import Contract, ContractVersion
    from contract.core.services.stored_file_service import read_decrypted
    try:
        c = data_repository.get_contract_for_download_contract_pdf(contract_id)
        if not _check_contract_permission(user, c):
            return ServiceResult('Permission Denied: You do not have access to this contract.', status=403, content_type='text/html')
    except Contract.DoesNotExist:
        raise ObjectDoesNotExist('Contract not found')
    version_id = query.get('version_id')
    version = c.latest_version
    if version_id:
        try:
            version = data_repository.get_versions_for_download_contract_pdf(c, version_id)
        except ContractVersion.DoesNotExist:
            pass
    if not version:
        raise ObjectDoesNotExist('Version not found')
    filename = f"{c.contract_code or 'contract'}_v{version.version_number}.pdf"
    latest_file = data_repository.first_files_for_download_contract_pdf(version)
    data = read_decrypted(latest_file.file_path) if latest_file else None
    if data is None:
        return _rendered_pdf(c, version, '', filename)
    if latest_file.file_name.lower().endswith('.pdf') and data.startswith(b'%PDF'):
        return _attachment(data, 'application/pdf', latest_file.file_name)
    return _rendered_pdf(c, version, data.decode('utf-8', errors='ignore'), filename)
