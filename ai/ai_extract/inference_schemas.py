"""Dữ liệu gửi lên từng API /rag/... của máy GPU. FastAPI tự kiểm tra theo các lớp này, sai thì trả 422."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_IMAGE_BASE64 = 16_000_000
CellNumber = Annotated[int, Field(strict=True, ge=1, le=2048)]


# ========================================================================================
# GLiNER2
# ========================================================================================


class SourceUnit(BaseModel):
    """Một đoạn văn bản cần đọc; trường khác gửi kèm được giữ nguyên."""

    model_config = ConfigDict(extra="allow")
    id: str
    text: str
    group: str = ""


class EntitiesRequest(BaseModel):
    units: list[SourceUnit] = Field(max_length=64)  # = gliner_entity_service.ENTITY_SOURCE_BATCH_SIZE
    contract: bool = False

    @field_validator("units")
    @classmethod
    def unique_ids(cls, units):
        if len({unit.id for unit in units}) != len(units):
            raise ValueError("Duplicate unit id")
        return units


class PairsRequest(BaseModel):
    pairs: list[dict]


class UnitsRequest(BaseModel):
    units: list[dict]


class ClausesRequest(BaseModel):
    text: str
    units: list | None = None


class HeadingRolesRequest(BaseModel):
    units: list[dict]
    task: Literal["role", "line"] = "role"


class ReferencesRequest(BaseModel):
    blocks: list[dict]
    contract: bool = False


# ========================================================================================
# Đếm token, tạo vector, xếp hạng
# ========================================================================================


class TextPart(BaseModel):
    model_config = ConfigDict(extra="allow")
    type: Literal["text"]


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="allow")
    content: str | list[TextPart]


class ChatTemplateOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enable_thinking: bool = False


class TokenizeRequest(BaseModel):
    model: str
    messages: list[ChatMessage] = Field(min_length=1)
    chat_template_kwargs: ChatTemplateOptions | None = None


class EmbedRequest(BaseModel):
    texts: list[Annotated[str, Field(max_length=20000)]] = Field(min_length=1, max_length=32)
    purpose: Literal["query", "document"] | None = None


class RerankRequest(BaseModel):
    """Gửi sẵn các cặp (pairs), hoặc một câu hỏi (query) với nhiều đoạn (passages)."""

    pairs: list[Annotated[list[str], Field(min_length=2, max_length=2)]] | None = Field(
        None, min_length=1, max_length=120
    )
    query: str = ""
    passages: list[str] = Field([], max_length=30)

    @model_validator(mode="after")
    def has_something_to_rank(self):
        if self.pairs is None and not self.passages:
            raise ValueError("Send pairs, or query with passages")
        return self


# ========================================================================================
# Đọc chữ trong ảnh
# ========================================================================================


class PageImageRequest(BaseModel):
    image_base64: str = Field(min_length=1, max_length=MAX_IMAGE_BASE64)


class ExtractPageRequest(PageImageRequest):
    high_resolution_image_base64: str | None = Field(None, max_length=2 * MAX_IMAGE_BASE64)
    text_engine: str = "surya"


class TableCell(BaseModel):
    """Một ô của bảng; trường khác gửi kèm (như bbox) được giữ nguyên."""

    model_config = ConfigDict(extra="allow")
    text: str = Field("", max_length=32000)
    row: CellNumber = 1
    column: CellNumber = 1
    rowspan: CellNumber = 1
    colspan: CellNumber = 1


class TableCellsRequest(PageImageRequest):
    source_cells: list[TableCell] = Field([], max_length=2048)
    vietocr_scale: float = Field(1.0, strict=True, ge=0.25, le=1)

    @field_validator("source_cells")
    @classmethod
    def total_text(cls, cells):
        if sum(len(cell.text) for cell in cells) > 128000:
            raise ValueError("Too much text in the table")
        return cells
