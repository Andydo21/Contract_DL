"""Các API /rag/... của máy GPU, viết bằng FastAPI. View chỉ nhận dữ liệu rồi gọi service.

Dữ liệu gửi lên khai báo ở inference_schemas.py; lỗi được đổi thành mã HTTP trong inference_app.py.
Mở http://localhost:8010/docs để xem danh sách API."""

from fastapi import APIRouter

from ai.ai_extract.inference_schemas import (
    ClausesRequest,
    EmbedRequest,
    EntitiesRequest,
    ExtractPageRequest,
    HeadingRolesRequest,
    PageImageRequest,
    PairsRequest,
    ReferencesRequest,
    RerankRequest,
    TableCellsRequest,
    TokenizeRequest,
    UnitsRequest,
)
from ai.ai_extract.services import (
    contract_clause_service,
    document_structure_service,
    gliner_entity_service,
    gliner_identity_classifier,
    inference_service,
    passage_reference_service,
)

router = APIRouter(prefix="/rag")


# ========================================================================================
# KIỂM TRA SỨC KHỎE
# ========================================================================================


@router.get("/health")
def health():
    """Máy GPU còn chạy không và đang giữ mô hình nào."""
    return inference_service.health()


# ========================================================================================
# GLiNER2: thực thể, điều khoản, đề mục, tham chiếu
# ========================================================================================


@router.post("/gliner_entities")
def gliner_entities(data: EntitiesRequest):
    """Tìm tên người, tổ chức, dự án trong văn bản."""
    units = [unit.model_dump(exclude_unset=True) for unit in data.units]
    return inference_service.on_gpu(
    # [TRÍCH XUẤT HỢP ĐỒNG 75] chạy GLiNER2 tìm thực thể (infer_entities). Xong thì quay lại analyze_document (layout_service.py)
        gliner_entity_service.infer_entities, units, contract=data.contract, autocast=True
    )


@router.post("/contract_clauses")
def contract_clauses(data: ClausesRequest):
    """Tìm chỗ bắt đầu của từng điều khoản."""
    return inference_service.on_gpu(contract_clause_service.infer_contract_clauses, data.text, data.units)
    # [TRÍCH XUẤT HỢP ĐỒNG 87] chạy GLiNER2 tìm chỗ bắt đầu từng điều (infer_contract_clauses). Xong thì quay lại prepare_contract_clauses (contract_clause_service.py)


@router.post("/heading_roles")
def heading_roles(data: HeadingRolesRequest):
    """Nhận ra dòng nào là tiêu đề và thuộc cấp nào."""
    return inference_service.on_gpu(document_structure_service.infer_roles, data.units, task=data.task)
    # [TRÍCH XUẤT HỢP ĐỒNG 95] chạy GLiNER2 phân loại dòng (infer_roles). Xong thì quay lại analyze_document (layout_service.py)


@router.post("/passage_mentions")
def passage_mentions(data: UnitsRequest):
    """Tìm các chỗ trong đoạn nhắc tới mục, hình hoặc bảng khác."""
    return inference_service.on_gpu(passage_reference_service.infer_mentions, data.units)


@router.post("/gliner2_passages")
def gliner2_passages(data: PairsRequest):
    """Xem hai đoạn có nói về cùng một việc không."""
    return inference_service.on_gpu(gliner_identity_classifier.infer_passage_links, data.pairs)


@router.post("/gliner2_identity")
def gliner2_identity(data: PairsRequest):
    """Xem hai tên có chỉ cùng một thực thể không."""
    return inference_service.on_gpu(gliner_identity_classifier.infer_pairs, data.pairs)
    # [TRÍCH XUẤT HỢP ĐỒNG 81] chạy GLiNER2 xét hai tên có là một không (infer_pairs). Xong thì quay lại analyze_document (layout_service.py)


@router.post("/gliner2_references")
def gliner2_references(data: ReferencesRequest):
    """Tìm các dẫn chiếu viết bằng lời, không ghi số."""
    return inference_service.on_gpu(
    # [TRÍCH XUẤT HỢP ĐỒNG 100] chạy GLiNER2 tìm cụm tham chiếu (infer_reference_entities). Xong thì quay lại analyze_document (layout_service.py)
        gliner_entity_service.infer_reference_entities, data.blocks, contract=data.contract
    )


# ========================================================================================
# TÌM KIẾM: đếm token, tạo vector, xếp hạng
# ========================================================================================


@router.post("/tokenize")
def tokenize(data: TokenizeRequest):
    """Đếm số token của một yêu cầu gửi Qwen, dùng đúng bộ tách từ của mô hình đó."""
    messages = [message.model_dump(exclude_unset=True) for message in data.messages]
    options = data.chat_template_kwargs
    options = options.model_dump(exclude_unset=True) if options else {}
    return inference_service.count_tokens(data.model, messages, options)


@router.post("/embed")
def embed(data: EmbedRequest):
    """Đổi văn bản thành vector bằng BGE-M3."""
    return inference_service.embed(data.texts, data.purpose)
    # [TRÍCH XUẤT HỢP ĐỒNG 109] máy GPU nhận các đoạn


@router.post("/rerank")
def rerank(data: RerankRequest):
    """Chấm điểm mức liên quan giữa câu hỏi và từng đoạn."""
    return inference_service.rerank(data.pairs or [[data.query, text] for text in data.passages])


# ========================================================================================
# ĐỌC CHỮ TRONG ẢNH
# ========================================================================================


@router.post("/extract_page")
def extract_page(data: ExtractPageRequest):
    """Đọc chữ và bố cục của cả trang."""
    return inference_service.read_page(
    # [TRÍCH XUẤT HỢP ĐỒNG 28] máy GPU nhận ảnh trang
        data.image_base64, data.high_resolution_image_base64, data.text_engine
    )


@router.post("/table_cells")
def table_cells(data: TableCellsRequest):
    """Đọc chữ trong từng ô của bảng."""
    cells = [cell.model_dump(exclude_unset=True) for cell in data.source_cells]
    return inference_service.read_table_cells(data.image_base64, cells, data.vietocr_scale)
    # [TRÍCH XUẤT HỢP ĐỒNG 47] máy GPU nhận ảnh bảng


@router.post("/page_orientation")
def page_orientation(data: PageImageRequest):
    """Xem trang bị xoay bao nhiêu độ."""
    return inference_service.page_orientation(data.image_base64)
    # [TRÍCH XUẤT HỢP ĐỒNG 22] máy GPU nhận ảnh
