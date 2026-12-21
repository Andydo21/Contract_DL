"""Page extraction: Surya OCR/layout for PDFs and images, native parsers for Office and text.

document_records() is the entry point. A PDF page or image goes: render -> upright -> read_page (Surya, on the GPU
runtime or in this process) -> page_records (one record per Surya region).
"""

import base64
import functools
import gc
import io
import logging
from pathlib import Path
from threading import Lock
from types import SimpleNamespace
from urllib.parse import unquote, urlparse

import requests
from django.conf import settings
from PIL import Image, ImageOps

from .document_structure_service import normalize_layout, process_hierarchical_chunks
from .inference_runtime_service import PipelineProgress
from .ocr_service import upright
from .office_parser import extract_docx, extract_pptx, extract_spreadsheet
from .surya_inference_service import create_surya_predictor, surya_page

logger = logging.getLogger(__name__)
NGROK_HEADERS = {"ngrok-skip-browser-warning": "true"}
_surya_lock = Lock()

STORED_KEYS = (
    "heading_path",
    "section_level",
    "heading_level",
    "heading_source",
    "section_title",
    "structure_kind",
    "hierarchy_level_status",
    "source_location",
    "location_kind",
    "cell_values",
    "table_headers",
    "table_row",
    "formulas",
    "merged_ranges",
    "linked_caption",
    "visual_status",
    "extractor_version",
    "original_layout_type",
    "text_source",
    "display_only",
    "display_text",
    "layout_source",
    "ocr_cache_hit",
    "page_rotation",
    "table_values",
    "table_rows",
    "table_cells",
    "table_structure_status",
    "table_header_origin",
    "table_id",
    "visual_ocr_status",
    "visual_ocr_error",
    "text_bbox_scope",
    "visual_text_regions",
    "visual_ocr_candidate_failures",
    "visual_ocr_candidate_rejections",
    "visual_ocr_unreadable_lines",
    "surya_region_id",
    "surya_parent_region_id",
    "visual_depth",
    "chunk_policy",
    "ocr_status",
    "ocr_validation",
    "reading_order",
    "reading_order_source",
    "reading_order_scope",
    "reading_order_status",
    "reading_order_unresolved",
    "source_region_order",
    "structure_image_path",
    "caption_text",
    "in_image_text",
    "summary_description",
)


# ========================================================================================
# BƯỚC 1: chọn cách đọc theo loại tệp
# ========================================================================================


# Được gọi bởi: contract_pipeline_service.A3ContractPipeline.extract
def document_records(path, category, doc_id, on_page_image=None, on_page_error=None):
    """Chọn cách đọc theo loại tệp và trả về từng trang.

    Yield (page number, chunked records) of a file; see pdf_pages for the two callbacks."""
    if category in ("pdf", "image"):
        check_surya()
    if category == "pdf":
        for page_number, records in pdf_pages(path, doc_id, on_page_image, on_page_error):
        # [TRÍCH XUẤT HỢP ĐỒNG 18] đổi từng trang PDF thành ảnh rồi đọc
            with PipelineProgress(doc_id).stage("chunking", page=page_number) as details:
                records = process_hierarchical_chunks(records, doc_title=path.name)
                details["blocks"] = len(records)
            yield page_number, records
        return
    if category == "image":
        records = image_records(path, doc_id, on_page_image)
    elif category == "docx":
        records = extract_docx(str(path), image_directory(), doc_id)
    elif category == "xlsx":
        records = extract_spreadsheet(str(path), image_directory(), doc_id)
    elif category == "pptx":
        records = extract_pptx(str(path), image_directory(), doc_id)
    else:
        records = _text_records(path)
    if not records:
        raise ValueError("AI Extract returned no extracted evidence.")
    by_page = {}
    for record in process_hierarchical_chunks(records, doc_title=path.name):
        by_page.setdefault(int(record.get("page_number") or 1), []).append(record)
    yield from sorted(by_page.items())


# Được gọi bởi: document_records
def check_surya():
    """Báo lỗi sớm nếu máy này không nạp được Surya.

    Fail before the first page when this process must run Surya itself and cannot load it."""
    if getattr(settings, "RAG_INFERENCE_URL", ""):
        return
    try:
        local_predictor()
    except Exception as error:
        raise RuntimeError(
            "AI Extract Surya layout model is unavailable; extraction was not completed."
        ) from error


# Được gọi bởi: check_surya, read_page
@functools.lru_cache(maxsize=1)
def local_predictor():
    """Tạo bộ đọc Surya chạy ngay trên máy này."""
    return create_surya_predictor()


# ========================================================================================
# BƯỚC 2: đổi tệp thành ảnh trang (PDF, ảnh) hoặc đọc thẳng (văn bản)
# ========================================================================================


# Được gọi bởi: document_records
def pdf_pages(path, doc_id, on_page_image=None, on_page_error=None):
    """Đọc PDF từng trang từ ảnh, không dùng lớp chữ có sẵn trong PDF.

    Yield (page number, records) per PDF page, read from rendered pixels only, never the PDF text layer.

    on_page_image shows the stored page before OCR. A page whose OCR fails goes to on_page_error and the others
    continue; without on_page_error the failure is raised.
    """
    import fitz  # lazy: heavy PDF rasterizer

    directory = image_directory()
    first_id = 1
    try:
        with fitz.open(path) as document:
            for page_num, pdf_page in enumerate(document, 1):
                # 300 dpi is for text inside figures: enlarging the 150 dpi glyphs would not help.
                # Sideways scans are turned before storing, so image and OCR coordinates agree.
                image, sharp, rotation = upright(_render(pdf_page, 150), _render(pdf_page, 300))
                # [TRÍCH XUẤT HỢP ĐỒNG 19] TẠO ẢNH TRANG: 150 dpi và 300 dpi, quét ngang thì xoay lại (docTR)
                image_path = directory / f"pdf_page_{doc_id}_p{page_num}.png"
                structure_path = directory / f"pdf_page_{doc_id}_p{page_num}_structure.png"
                image.save(image_path, format="PNG")
                # [TRÍCH XUẤT HỢP ĐỒNG 20] lưu ảnh trang vào media/extracted_images
                sharp.save(structure_path, format="PNG")
                if on_page_image:
                    on_page_image(
                        page_num, image_path, image.width, image.height, total_pages=len(document)
                    )
                try:
                    records, page = _read_page_logged(
                    # [TRÍCH XUẤT HỢP ĐỒNG 21] đọc một trang và ghi thời gian
                        image, sharp, page_num, len(document), doc_id, image_path, first_id
                    )
                except Exception as error:
                    if on_page_error is None:
                        raise
                    on_page_error(page_num, error)
                    continue
                first_id += len(records)
                for record in records:
                    record.update(
                        layout_source="surya",
                        ocr_cache_hit=bool(page.get("cache_hit")),
                        page_rotation=rotation,
                        structure_image_path=f"extracted_images/{structure_path.name}",
                    )
                yield page_num, records
    except Exception:
        logger.exception("Surya PDF extraction failed for %s", doc_id)
        raise
    finally:
        gc.collect()


# Được gọi bởi: pdf_pages
def _render(pdf_page, dpi):
    """Chuyển một trang PDF thành ảnh."""
    import fitz  # lazy: heavy PDF rasterizer

    pixels = pdf_page.get_pixmap(dpi=dpi, colorspace=fitz.csRGB, alpha=False)
    return Image.frombytes("RGB", [pixels.width, pixels.height], pixels.samples)


# Được gọi bởi: _save_region_crop, pdf_pages, image_records, document_records
def image_directory():
    """Thư mục lưu ảnh trang."""
    directory = Path(settings.MEDIA_ROOT) / "extracted_images"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


# Được gọi bởi: document_records
def image_records(path, doc_id, on_page_image=None):
    """Đọc một tệp ảnh như một trang.

    Records of an uploaded image, read through the same page path as a PDF page."""
    with Image.open(path) as photo:
        # EXIF carries a phone photo's turn; the model turns sideways scans.
        image, _ = upright(ImageOps.exif_transpose(photo).convert("RGB"))
    image_path = image_directory() / f"img_doc_{doc_id}.png"
    image.save(image_path, format="PNG")
    if on_page_image:
        on_page_image(1, image_path, image.width, image.height, total_pages=1)
    return _read_page_logged(image, None, 1, 1, doc_id, image_path)[0]


# Được gọi bởi: document_records
def _text_records(path):
    """Đọc tệp chữ thuần.

    Text files have source lines, without fabricated page coordinates."""
    lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    return [
        dict(
            chunk_id=index,
            text=line.strip(),
            bbox=[],
            location_kind="line",
            source_location=f"Dòng {index}",
            page_number=1,
            layout_type="log_entry" if "ERROR" in line or "WARN" in line else "paragraph",
            has_image=False,
            image_url=None,
            vector_dim=None,
            vector_sample=[],
        )
        for index, line in enumerate(lines, 1)
        if line.strip()
    ]


# ========================================================================================
# BƯỚC 3: đọc một trang bằng Surya (gửi máy GPU, hoặc chạy tại chỗ)
# ========================================================================================


# Được gọi bởi: pdf_pages, image_records
def _read_page_logged(image, sharp, page_num, total_pages, doc_id, image_path, first_id=1):
    """Đọc một trang và ghi thời gian.

    (records, page) of one stored page image, timed as the "surya" stage."""
    image_url = f"{settings.MEDIA_URL}extracted_images/{image_path.name}"
    with PipelineProgress(doc_id).stage("surya", page=page_num, total_pages=total_pages) as details:
        page = read_page(image, sharp)
        # [TRÍCH XUẤT HỢP ĐỒNG 22] đọc chữ và bố cục của một trang
        records = page_records(page, image, page_num, doc_id, image_path, image_url, first_id)
        # [TRÍCH XUẤT HỢP ĐỒNG 34] đổi kết quả máy GPU trả về thành các khối của trang
        details.update(blocks=len(records), cache_hit=bool(page.get("cache_hit")))
        metrics = page.get("metrics", {})
        if metrics:
            calls = metrics.get("generation_calls", [])
            details.update(
                ocr_mode=metrics.get("ocr_mode"),
                failed_regions=metrics.get("failed_regions", 0),
                model_elapsed_s=metrics.get("elapsed_s"),
                generation_calls=len(calls),
                crop_retries=sum(call.get("retries", 0) for call in calls),
            )
            if metrics.get("visual_ocr"):
                details["visual_ocr"] = {
                    k: v for k, v in metrics["visual_ocr"].items() if k != "generation_calls"
                }
            details["body_cache_hit"] = bool(page.get("body_cache_hit"))
            if metrics.get("reading_order"):
                details["reading_order"] = metrics["reading_order"]
        return records, page


# Được gọi bởi: _read_page_logged
def read_page(image, sharp=None):
    """Đọc một trang (chữ và bố cục): gửi sang máy GPU, hoặc chạy Surya tại chỗ nếu không cấu hình máy GPU.

    {ocr_lines, layout, metrics, ...} of one page; sharp is the same page at 300 dpi, for text inside figures."""
    if not getattr(settings, "RAG_INFERENCE_URL", ""):
        try:
            with _surya_lock:
                return surya_page(image, local_predictor(), high_resolution_image=sharp)
        except Exception as error:
            raise RuntimeError(
                "AI Extract Surya OCR failed; no extracted text can be confirmed."
            ) from error
    request_data = dict(image_base64=_png_base64(image))
    if sharp is not None:
        request_data["high_resolution_image_base64"] = _png_base64(sharp)
    text_engine = getattr(settings, "OCR_TEXT_ENGINE", "surya")
    if text_engine != "surya":
        request_data["text_engine"] = text_engine
    read_timeout = getattr(settings, "SURYA_PAGE_READ_TIMEOUT", 0) or None
    try:
        response = requests.post(
        # [TRÍCH XUẤT HỢP ĐỒNG 23] gửi ảnh trang sang máy GPU để đọc. MỞ TỆP views/inference_views.py, hàm extract_page
            settings.RAG_INFERENCE_URL.rstrip("/") + "/rag/extract_page",
            json=request_data,
            headers=NGROK_HEADERS,
            timeout=(5, read_timeout),
        )
    except requests.ReadTimeout as error:
        raise RuntimeError(
            f"Surya OCR chưa trả kết quả sau {read_timeout} giây cho một trang. Runtime có thể đang bận hoặc trang quá phức tạp; kiểm tra log OCR trước khi chạy lại."
        ) from error
    response.raise_for_status()
    data = response.json()
    if (
        data.get("model") != "surya-ocr-v2"
        or not isinstance(data.get("ocr_lines"), list)
        or not isinstance(data.get("layout"), list)
    ):
        raise ValueError("Invalid AI Extract page extraction response")
    return data


# Được gọi bởi: read_page
def _png_base64(image):
    """Đổi ảnh thành chuỗi PNG để gửi qua mạng."""
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


# ========================================================================================
# BƯỚC 4: đổi kết quả Surya thành các bản ghi khối chữ
# ========================================================================================


# Được gọi bởi: _read_page_logged
def page_records(page, image, page_num, doc_id, image_path, image_url, first_id=1):
    """Đổi kết quả Surya của một trang thành các bản ghi.

    One record per Surya region, in Surya's order; text is never regrouped by proximity."""
    regions = [SimpleNamespace(**region) for region in page["layout"]]
    if any(not getattr(region, "region_id", None) for region in regions):
        raise ValueError("Surya regions require source IDs; refresh the legacy OCR cache.")
    by_region, unbound = _group_lines_by_region(regions, page["ocr_lines"])
    # [TRÍCH XUẤT HỢP ĐỒNG 35] gom các dòng chữ vào đúng khối chứa nó
    caption_regions = [
        r
        for r in regions
        if normalize_layout(getattr(r, "label", ""))
        in {"figure_caption", "caption", "table_caption"}
    ]
    found = []  # (layout type, text, bbox, confidence, metadata)
    for region in regions:
        kind = normalize_layout(region.label)
        metadata = _region_metadata(region, len(found))
        # [TRÍCH XUẤT HỢP ĐỒNG 36] lấy thông tin của khối: loại, thứ tự đọc, khối cha
        if kind == "figure":
            text = _figure_text(region, by_region, caption_regions, page_num, metadata)
            # [TRÍCH XUẤT HỢP ĐỒNG 37] khối hình: ghép chú thích và chữ trong hình
        else:
            text = "\n".join(by_region.get(region.region_id, []))
        found.append((kind, text, region.bbox, getattr(region, "confidence", 0), metadata))
    # A line bound to no region stays a record of its own, marked unresolved, rather than joining another paragraph.
    for line in unbound:
        metadata = dict(ocr_status="completed", reading_order_unresolved=True)
        found.append(("paragraph", line["text"], line["bbox"], line.get("score", 0), metadata))

    records = []
    for number, (kind, text, bbox, confidence, metadata) in enumerate(found, first_id):
        metadata.setdefault("text_source", "surya_ocr")
        normalized = [
            round(v / (image.width if i % 2 == 0 else image.height) * 1000, 4)
            for i, v in enumerate(bbox)
        ]
        crop_url = (
            _save_region_crop(image_path, normalized, f"crop_doc{doc_id}_p{page_num}_b{number}.png")
            # [TRÍCH XUẤT HỢP ĐỒNG 38] khối bảng, hình: cắt ảnh riêng và lưu lại. Xong thì quay lại _extract_version (contract_pipeline_service.py)
            if kind in {"figure", "table"}
            else ""
        )
        records.append(
            dict(
                chunk_id=number,
                layout_type=kind,
                text=text,
                bbox=normalized,
                page_number=page_num,
                has_image=bool(crop_url),
                image_url=crop_url or image_url,
                confidence=confidence,
                fallback_triggered=False,
                fallback_model=None,
                vector_dim=None,
                vector_sample=[],
                layout_source="surya_layout",
                chunk_policy="surya_layout_region",
                **metadata,
            )
        )
    return records


# Được gọi bởi: page_records
def _group_lines_by_region(regions, lines):
    """Gom các dòng chữ theo vùng chứa chúng.

    OCR text per Surya region id; lines bound to no region are returned apart."""
    by_region = {}
    unbound = []
    region_ids = {region.region_id for region in regions}
    for line in lines:
        region_id = line.get("region_id")
        if not region_id:
            matches = [r for r in regions if list(r.bbox) == list(line["bbox"])]
            if len(matches) == 1:
                region_id = matches[0].region_id
        if region_id in region_ids:
            by_region.setdefault(region_id, []).append(line["text"])
        else:
            unbound.append(line)
    return by_region, unbound


# Được gọi bởi: page_records
def _region_metadata(region, region_order):
    """Thông tin kèm theo của một vùng.

    Source-region ids, reading order and the optional per-region fields Surya attached."""
    metadata = dict(
        surya_region_id=region.region_id,
        surya_parent_region_id=getattr(region, "parent_region_id", None),
        visual_depth=getattr(region, "visual_depth", 0),
        ocr_status=getattr(region, "ocr_status", "completed"),
        reading_order=getattr(region, "reading_order", None),
        reading_order_source=getattr(
            region, "reading_order_source", "surya_legacy_order_unknown"
        ),
        reading_order_scope=getattr(
            region,
            "reading_order_scope",
            getattr(region, "parent_region_id", None) or "page",
        ),
        reading_order_status=getattr(region, "reading_order_status", "unresolved"),
        reading_order_unresolved=getattr(region, "reading_order_unresolved", True),
        source_region_order=getattr(region, "source_region_order", region_order),
    )
    for key in (
        "visual_ocr_status",
        "visual_ocr_error",
        "visual_ocr_candidate_failures",
        "visual_ocr_candidate_rejections",
        "heading_level",
        "heading_source",
        "hierarchy_level_status",
        "table_rows",
        "table_cells",
        "table_header_origin",
        "table_structure_status",
        "ocr_validation",
    ):
        if hasattr(region, key):
            metadata[key] = getattr(region, key)
    return metadata


# Được gọi bởi: page_records
def _figure_text(region, by_region, caption_regions, page_num, metadata):
    """Chữ đại diện cho hình: chú thích và chữ trong hình.

    Display label for a figure from its caption and in-image text; fills the caption metadata."""
    in_image_lines = by_region.get(region.region_id, [])
    metadata["in_image_text"] = in_image_lines
    caption_text = ""
    linked = [
        cap
        for cap in caption_regions
        if getattr(cap, "parent_region_id", None) == region.region_id
    ]
    if len(linked) == 1:
        caption_text = " ".join(by_region.get(linked[0].region_id, [])).strip()
        if caption_text:
            metadata["caption_text"] = caption_text
            metadata["linked_caption"] = caption_text
    parts = []
    if caption_text:
        parts.append(f"[{caption_text}]")
    else:
        parts.append(f"[Hình ảnh kỹ thuật trang {page_num}]")
    if in_image_lines:
        parts.append("Nhãn trong ảnh: " + ", ".join(in_image_lines))
    text = "\n".join(parts)
    # An app-built UI label, not an OCR quotation; child regions stay separate.
    metadata.update(
        text_source="visual_display_label", display_only=True, display_text=text
    )
    return text


# Được gọi bởi: page_records
def _save_region_crop(page_image_path, bbox_norm, crop_filename):
    """Cắt và lưu ảnh của một vùng.

    Save the region with a 15 px margin; returns its URL, or "" when it cannot be cropped."""
    try:
        with Image.open(page_image_path) as img:
            img = img.convert("RGB")
            w, h = img.size
            x0 = max(0, int((bbox_norm[0] / 1000.0) * w) - 15)
            y0 = max(0, int((bbox_norm[1] / 1000.0) * h) - 15)
            x1 = min(w, int((bbox_norm[2] / 1000.0) * w) + 15)
            y1 = min(h, int((bbox_norm[3] / 1000.0) * h) + 15)
            if x1 <= x0 or y1 <= y0:
                return ""
            img.crop((x0, y0, x1, y1)).save(image_directory() / crop_filename, "PNG")
            return f"{settings.MEDIA_URL}extracted_images/{crop_filename}"
    except Exception as error:
        print("[Draw BBox Error]", str(error))
        return ""


# ========================================================================================
# KHI LƯU: chọn thông tin của khối để ghi vào database
# ========================================================================================


# Được gọi bởi: contract_pipeline_service.A3ContractPipeline._page
def extraction_metadata(record, media_root):
    """Chọn các thông tin của khối cần lưu, kèm đường dẫn ảnh an toàn."""
    metadata = {key: record[key] for key in STORED_KEYS if key in record}
    root = Path(media_root).resolve()
    relative = record.get("image_path")
    if not relative:
        url = urlparse(record.get("image_url") or "")
        if not url.scheme and url.path.startswith(settings.MEDIA_URL):
            relative = unquote(url.path[len(settings.MEDIA_URL) :])
    if relative:
        path = (root / relative).resolve()
        if path.is_relative_to(root) and path.is_file():
            metadata["image_path"] = path.relative_to(root).as_posix()
    return metadata
