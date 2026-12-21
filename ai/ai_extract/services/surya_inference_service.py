"""Surya OCR inference and source block normalization without web ORM imports."""

import base64
import io
import json
import math
import os
import time
import subprocess
import atexit
from pathlib import Path
from threading import RLock
from urllib.request import urlopen
from urllib.parse import urlparse
from copy import copy, deepcopy
from concurrent.futures import ThreadPoolExecutor
from html import escape
from html.parser import HTMLParser
from types import SimpleNamespace

from . import ocr_service
from .document_structure_service import normalize_layout

_managed_backend = None
VISUAL_OCR_POLICY = "surya-image-text-only-v22-single-pass"
BODY_OCR_POLICY = "surya-high-resolution-v3-source-html"
# Layout labels whose text VietOCR may read; everything else stays with Surya.
VIETOCR_TEXT_LABELS = {
    "paragraph",
    "title",
    "list_item",
    "list_group",
    "page_header",
    "page_footer",
    "figure_caption",
    "table_caption",
}
LANGUAGE_SAMPLE_BOXES = 2
VIETOCR_DOUBT = 0.8
# Surya's time grows with the text it writes. A block this share of the page holds a line or two.
LANGUAGE_SAMPLE_MIN_AREA = 0.02


BLOCK_PIXELS_PER_TOKEN = 150
BLOCK_MIN_TOKENS = 128


# ========================================================================================
# LUỒNG 1: đọc một trang
# Surya tìm bố cục -> chọn VietOCR hay Surya đọc chữ theo ngôn ngữ -> đọc thêm chữ trong hình (luồng 2)
# ========================================================================================


# Được gọi bởi: _page_regions, _read_figure_children
def native_reading_order(blocks, scope="page", source="surya_layout_model"):
    """Kiểm tra và dùng thứ tự đọc do Surya đưa ra.

    Use Surya's trained output order, never OCR completion time or bbox sorting.

    Surya 2 exposes the layout sequence as reading_order (box.position).
    Validate the sequence structurally; this is not a visual accuracy score.
    Missing/duplicate ranks retain evidence but cannot authorize NEXT edges.
    """
    blocks = list(blocks)
    ranks = [getattr(block, "reading_order", None) for block in blocks]
    valid = all(type(rank) is int and rank >= 0 for rank in ranks)
    valid = valid and len(set(ranks)) == len(ranks)
    ordered = sorted(zip(blocks, ranks), key=lambda item: item[1]) if valid else zip(blocks, ranks)
    return [
        (
            block,
            dict(
                reading_order=rank if type(rank) is int and rank >= 0 else None,
                reading_order_source=source,
                reading_order_scope=scope,
                reading_order_status="model_predicted" if valid else "unresolved",
                reading_order_unresolved=not valid,
            ),
        )
        for block, rank in ordered
    ]


# Được gọi bởi: surya_page
def _page_regions(blocks, source):
    """Các vùng bố cục và dòng chữ theo thứ tự đọc.

    Layout regions and OCR lines of a page, in the model's reading order."""
    regions, lines = ([], [])
    for block, order in native_reading_order(blocks, source=source):
    # [TRÍCH XUẤT HỢP ĐỒNG 36] THỨ TỰ ĐỌC TRONG TRANG: kiểm tra và dùng số thứ tự Surya đưa ra. Xong thì quay lại surya_page
        bbox = [float(value) for value in block.bbox]
        score = float(getattr(block, "confidence", None) or 0)
        region_id = f"surya:{len(regions)}"
        regions.append(
            dict(
                bbox=bbox,
                label=block.label,
                confidence=score,
                region_id=region_id,
                chunk_policy="surya_layout_region",
                ocr_status="failed" if block.error else "skipped" if block.skipped else "completed",
                source_region_order=len(regions),
                **order,
            )
        )
        if block.skipped or block.error:
            continue
        regions[-1].update(source_html_metadata(block.html))
        text = _html_text(block.html)
        if text:
            lines.append(dict(text=text, score=score, bbox=bbox, region_id=region_id))
    return regions, lines


# Được gọi bởi: surya_page
def _read_full_page(image, predictor, high_resolution_image, manager):
    """Cho Surya đọc cả trang một lần.

    One full-page Surya read, with polygons mapped back to the page image."""
    source_image = (
        (high_resolution_image or image) if isinstance(manager, SuryaStreamManager) else image
    )
    result = predictor([source_image], full_page=True)[0]
    # No blocks after a failed generation is an OCR failure, not a blank page.
    calls = manager.calls if isinstance(manager, SuryaStreamManager) else []
    if not result.blocks and (
        getattr(result, "error", False) or any(call["status"] != "completed" for call in calls)
    ):
        raise RuntimeError(
            "Surya could not read the page: "
            + ",".join(sorted({call["status"] for call in calls}))
        )
    if source_image is not image:
        sx, sy = source_image.width / image.width, source_image.height / image.height
        for block in result.blocks:
            block.polygon = [[x / sx, y / sy] for x, y in block.polygon]
    return result


# Được gọi bởi: _layout_ocr_page
def language_sample(text_boxes, page_area):
    """Chọn vài khối chữ ngắn để nhận biết ngôn ngữ của trang.

    The shortest blocks that still hold words. A sample with no Vietnamese letter only costs time:
    the page is then read by Surya, which handles every language."""
    area = lambda box: (box.bbox[2] - box.bbox[0]) * (box.bbox[3] - box.bbox[1])
    ordered = sorted(text_boxes, key=area)
    wordy = [box for box in ordered if area(box) >= LANGUAGE_SAMPLE_MIN_AREA * page_area]
    return (wordy or ordered[::-1])[:LANGUAGE_SAMPLE_BOXES]


# Được gọi bởi: _layout_ocr_page
def _read_with_surya(predictor, layout, image, sharp, boxes):
    """Cho Surya đọc chữ trong các khung đã biết.

    Surya reads the given layout boxes from the sharp copy; blocks report layout coordinates."""
    if not boxes:
        return []
    sx, sy = sharp.width / image.width, sharp.height / image.height
    subset = deepcopy(layout)
    subset.bboxes = deepcopy(boxes)
    for box in subset.bboxes:
        box.polygon = [[x * sx, y * sy] for x, y in box.polygon]
    subset.image_bbox = [0, 0, sharp.width, sharp.height]
    read = predictor([sharp], layout_results=[subset], full_page=False)[0]
    if len(read.blocks) != len(boxes):
        raise RuntimeError("Surya block result count mismatch")
    # Surya computes bbox from its sharp-image polygon; report layout coordinates.
    return [
        SimpleNamespace(
            bbox=list(box.bbox),
            label=block.label,
            confidence=getattr(block, "confidence", None),
            reading_order=box.position,
            skipped=block.skipped,
            error=block.error,
            html=block.html,
        )
        for block, box in zip(read.blocks, boxes)
    ]


# Được gọi bởi: _layout_ocr_page
def _text_block(box, text):
    """Tạo một khối chữ theo định dạng của Surya."""
    return SimpleNamespace(
        bbox=list(box.bbox),
        label=box.label,
        confidence=None,
        reading_order=box.position,
        skipped=False,
        error=not text.strip(),
        html="<p>" + escape(text).replace("\n", "<br>") + "</p>",
    )


# Được gọi bởi: surya_page
def _layout_ocr_page(image, predictor, high_resolution_image, text_engine):
    """Surya tìm bố cục, rồi chọn VietOCR hay Surya đọc chữ theo ngôn ngữ của trang.

    Surya keeps layout, tables and figures; VietOCR reads Vietnamese body text.

    With text_engine 'auto', Surya reads a sample of text blocks and fastText names the page's language:
    a Vietnamese page goes to VietOCR, any other to Surya. Measured in the main flow, Surya read Japanese,
    Korean and scanned pages better than Tesseract, which lost 21 of 22 numbers on a Japanese page.
    """
    from surya.layout import LayoutPredictor  # lazy: GPU library

    layout = LayoutPredictor(predictor.manager)([image])
    # [TRÍCH XUẤT HỢP ĐỒNG 31] TÌM BỐ CỤC: khối nào là đoạn văn, tiêu đề, bảng, hình (Surya)
    if len(layout) != 1 or layout[0].error:
        raise RuntimeError("Surya could not detect source layout")
    sharp = high_resolution_image or image
    text_boxes = [
        box for box in layout[0].bboxes if normalize_layout(box.label) in VIETOCR_TEXT_LABELS
    ]
    other_boxes = [
        box for box in layout[0].bboxes if normalize_layout(box.label) not in VIETOCR_TEXT_LABELS
    ]
    if text_engine == "auto":
        sample = language_sample(text_boxes, image.width * image.height)
        sampled = _read_with_surya(predictor, layout[0], image, sharp, sample)
        # [TRÍCH XUẤT HỢP ĐỒNG 32] đọc thử tối đa 2 khối (Surya); if ngay dưới dùng fastText xem là tiếng gì
        if (
            ocr_service.language(" ".join(_html_text(block.html or "") for block in sampled))
            != "vi"
        ):
            chosen = {id(box) for box in sample}
            rest = [box for box in layout[0].bboxes if id(box) not in chosen]
            boxes = sample + rest
            blocks = sampled + _read_with_surya(predictor, layout[0], image, sharp, rest)
            # A Vietnamese passage on a page in another language goes back to VietOCR, which reads Vietnamese better.
            readable = {id(box) for box in text_boxes}
            vietnamese = [
                i
                for i, (box, block) in enumerate(zip(boxes, blocks))
                if id(box) in readable
                and not block.error
                and ocr_service.language(_html_text(block.html or "")) == "vi"
            ]
            if vietnamese:
                for i, text in zip(
                    vietnamese,
                    ocr_service.read_blocks(image, [list(boxes[i].bbox) for i in vietnamese]),
                ):
                    blocks[i] = _text_block(boxes[i], text)
            return SimpleNamespace(
                blocks=blocks, text_engine="surya+vietocr" if vietnamese else "surya"
            )
    blocks = _read_with_surya(predictor, layout[0], image, sharp, other_boxes)
    # [TRÍCH XUẤT HỢP ĐỒNG 33] trang tiếng Việt: đọc bảng, hình, công thức... (Surya)
    # VietOCR invents words at the end of long lines on sharper pages. Measured on 10 law pages against
    # their source: 300 dpi 19 invented numbers and 98.30% of characters, 150 dpi none and 99.71%.
    read = ocr_service.read_blocks(
    # [TRÍCH XUẤT HỢP ĐỒNG 34] trang tiếng Việt: ĐỌC CHỮ đoạn văn, tiêu đề, danh sách... (VietOCR). Xong thì quay lại surya_page
        image, [list(box.bbox) for box in text_boxes], confidence=text_engine == "auto"
    )
    if text_engine != "auto":
        return SimpleNamespace(
            blocks=blocks + [_text_block(box, text) for box, text in zip(text_boxes, read)],
            text_engine=text_engine,
        )
    first = len(blocks)
    blocks += [_text_block(box, text) for box, (text, _) in zip(text_boxes, read)]
    # VietOCR writes a Chinese or Korean line as Latin noise ('E15(E4)') or bare digits ('038150012428').
    # A block is in doubt when fastText calls its text foreign or VietOCR itself is unsure of a line;
    # Surya then reads it, and its reading stands only when fastText calls that reading foreign.
    # On 4 bilingual pages and 20 law pages: doubt below .8 held 28 of 29 foreign lines and 15 of 814 Vietnamese ones.
    doubtful = [
        i
        for i, (text, probability) in enumerate(read)
        if probability < VIETOCR_DOUBT or ocr_service.language(text) not in (None, "vi")
    ]
    foreign = []
    rereads = _read_with_surya(predictor, layout[0], image, sharp, [text_boxes[i] for i in doubtful])
    for i, block in zip(doubtful, rereads):
        if not block.error and ocr_service.language(_html_text(block.html or "")) not in (
            None,
            "vi",
        ):
            blocks[first + i] = block
            foreign.append(i)
    return SimpleNamespace(blocks=blocks, text_engine="vietocr+surya" if foreign else "vietocr")


# Được gọi bởi: layout_extractor.read_page, inference_service.read_page
def surya_page(image, predictor, high_resolution_image=None, text_engine="surya"):
    """Đọc đầy đủ một trang: bố cục, chữ và chữ trong hình.

    Normalize source OCR, including text inside previously skipped figures."""
    if text_engine not in {"surya", "vietocr", "auto"}:
        raise ValueError("Unsupported text_engine")
    manager = getattr(predictor, "manager", None)
    if isinstance(manager, SuryaStreamManager):
        manager.begin_page()
    started = time.perf_counter()
    mode = "full_page"
    used_layout = False
    if text_engine in {"vietocr", "auto"}:
        try:
            result = _layout_ocr_page(image, predictor, high_resolution_image, text_engine)
            # [TRÍCH XUẤT HỢP ĐỒNG 30] tìm bố cục rồi đọc chữ
            text_engine = result.text_engine
            mode = "surya_layout_" + text_engine
            used_layout = True
        except RuntimeError as error:
            if "detect source layout" not in str(error) or not isinstance(
                manager, SuryaStreamManager
            ):
                raise
            # Dark divider slides can trap LayoutPredictor in a token-budget loop; fall back to full_page.
            mode = "full_page_layout_fallback"
    if not used_layout:
        result = _read_full_page(image, predictor, high_resolution_image, manager)
    source = "surya_layout_model" if used_layout else "surya_full_page_model"
    regions, lines = _page_regions(result.blocks, source)
    # [TRÍCH XUẤT HỢP ĐỒNG 35] đổi kết quả đọc thành các vùng và dòng chữ
    metrics = dict(
        elapsed_s=round(time.perf_counter() - started, 3),
        body_ocr_policy=BODY_OCR_POLICY,
        text_engine=text_engine,
        failed_regions=sum(r["ocr_status"] == "failed" for r in regions),
        reading_order=dict(
            source=source,
            scope="page",
            status="unresolved"
            if any(r["reading_order_unresolved"] for r in regions)
            else "model_predicted",
            regions=len(regions),
        ),
    )
    if isinstance(manager, SuryaStreamManager):
        metrics["generation_calls"] = list(manager.calls)
        metrics["ocr_mode"] = mode
    page = dict(layout=regions, ocr_lines=lines, model="surya-ocr-v2", metrics=metrics)
    if any(normalize_layout(r["label"]) == "figure" for r in regions):
        page = merge_visual_ocr(
            page,
            surya_visual_page(
            # [TRÍCH XUẤT HỢP ĐỒNG 37] đọc chữ nằm trong hình, nếu trang có hình (Surya). Xong thì quay lại _read_page_logged (layout_extractor.py)
                image,
                predictor,
                regions,
                reset_budget=False,
                high_resolution_image=high_resolution_image,
            ),
        )
        page["metrics"]["elapsed_s"] = round(time.perf_counter() - started, 3)
        page["metrics"]["ocr_mode"] = mode
        if isinstance(manager, SuryaStreamManager):
            page["metrics"]["generation_calls"] = list(manager.calls)
    else:
        page.update(visual_ocr_policy=VISUAL_OCR_POLICY, cacheable=True)
    page["cacheable"] = page.get("cacheable", True) and not metrics["failed_regions"]
    return page


# ========================================================================================
# LUỒNG 2: đọc chữ nằm trong hình của trang
# ========================================================================================


# Được gọi bởi: _page_text_boxes, _figure_roots, _read_figure_children
def _valid_box(box, width, height):
    """Khung toạ độ có nằm trong ảnh và hợp lệ không."""
    return (
        len(box) == 4
        and all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
            for v in box
        )
        and 0 <= box[0] < box[2] <= width
        and 0 <= box[1] < box[3] <= height
    )


PAGE_TEXT_LABELS = {
    "title",
    "paragraph",
    "list_item",
    "list_group",
    "figure_caption",
    "table_caption",
    "table",
    "code",
    "formula",
    "page_header",
    "page_footer",
}


# Được gọi bởi: surya_visual_page
def _page_text_boxes(layout, image):
    """Các khung chữ của trang, để không đọc lặp khi đọc hình.

    Boxes of page text: a picture that overlaps them must not read their text again."""
    return [
        r["bbox"]
        for r in layout
        if normalize_layout(r.get("label")) in PAGE_TEXT_LABELS
        and r.get("ocr_status", "completed") == "completed"
        and _valid_box(r.get("bbox", []), image.width, image.height)
    ]


# Được gọi bởi: _read_figure_children
def _belongs_to_page_text(box, text_boxes):
    """Vùng này có nằm trong phần chữ của trang không (từ 90% diện tích)."""
    area = (box[2] - box[0]) * (box[3] - box[1])
    return area > 0 and any(
        max(0, min(box[2], b[2]) - max(box[0], b[0]))
        * max(0, min(box[3], b[3]) - max(box[1], b[1]))
        / area
        >= 0.9
        for b in text_boxes
    )


# Được gọi bởi: _read_figure_children
def _masked_crop(sharp, sx, sy, text_boxes, box):
    """Cắt ảnh hình và tô trắng phần chữ của trang nằm đè lên.

    Sharp crop of a figure with the page text inside it painted white."""
    from PIL import ImageDraw

    x0, y0 = int(box[0] * sx), int(box[1] * sy)
    crop = sharp.crop((x0, y0, math.ceil(box[2] * sx), math.ceil(box[3] * sy)))
    draw = ImageDraw.Draw(crop)
    for text_box in text_boxes:
        left, top = max(box[0], text_box[0]), max(box[1], text_box[1])
        right, bottom = min(box[2], text_box[2]), min(box[3], text_box[3])
        if left < right and top < bottom:
            draw.rectangle(
                (
                    int(left * sx) - x0,
                    int(top * sy) - y0,
                    math.ceil(right * sx) - x0 - 1,
                    math.ceil(bottom * sy) - y0 - 1,
                ),
                fill="white",
            )
    return crop


# Được gọi bởi: surya_visual_page
def _figure_roots(layout, image):
    """Danh sách các hình cần đọc chữ bên trong.

    One root per figure region, and the queue of (region id, bbox, depth, root) to read."""
    roots, pending = [], []
    for index, region in enumerate(layout):
        if normalize_layout(region.get("label")) != "figure":
            continue
        box = region.get("bbox", [])
        if not _valid_box(box, image.width, image.height):
            raise ValueError("Visual OCR requires a valid page-pixel bbox")
        root = dict(
            index=index,
            bbox=box,
            label=region["label"],
            status="completed",
            text="",
            ocr_lines=[],
            error_type="",
            confidence=0,
            children=[],
            candidate_failures=0,
            candidate_rejections=0,
            unreadable_lines=0,
            excluded_page_text=0,
            ignored_tiny_text=0,
        )
        roots.append(root)
        pending.append((region.get("region_id", f"surya:{index}"), box, 1, root))
    return roots, pending


# Được gọi bởi: surya_visual_page
def _root_status(root):
    """Trạng thái đọc chữ của một vùng hình."""
    incomplete = root["candidate_failures"] or root["candidate_rejections"]
    return (
        (
            "partial"
            if root["ocr_lines"]
            else "failed"
            if root["candidate_failures"]
            else "unresolved"
        )
        if incomplete
        else "completed"
        if root["ocr_lines"]
        else "no_text"
    )


# Được gọi bởi: _read_figure_crops
def _visual_layout(crops, manager):
    """Tìm bố cục bên trong các vùng hình; ảnh nhỏ thì đặt lên nền trắng trước."""
    from surya.layout import LayoutPredictor
    from PIL import Image

    frames, offsets = [], []
    for crop in crops:
        if crop.width < 256 or crop.height < 128:
            width, height = max(512, crop.width + 32), max(512, crop.height + 32)
            frame = Image.new("RGB", (width, height), "white")
            x, y = (width - crop.width) // 2, (height - crop.height) // 2
            frame.paste(crop, (x, y))
            frames.append(frame)
            offsets.append((x, y))
        else:
            frames.append(crop)
            offsets.append((0, 0))
    detect = LayoutPredictor(manager)
    results = detect(frames)
    failed = [i for i, result in enumerate(results) if getattr(result, "error", False)]
    if failed:
        # Retry only failed image layouts, once. This does not descend into
        # nested pictures; translate the rescue margins back to source pixels.
        rescued = []
        for i in failed:
            frame = Image.new("RGB", (frames[i].width + 64, frames[i].height + 64), "white")
            frame.paste(frames[i], (32, 32))
            rescued.append(frame)
        print(
            json.dumps(dict(event="surya_visual_layout_retry", regions=failed, attempt=1)),
            flush=True,
        )
        retries = detect(rescued)
        if len(retries) != len(failed):
            raise RuntimeError("Visual layout retry count mismatch")
        for i, result in zip(failed, retries):
            results[i] = result
            offsets[i] = (offsets[i][0] + 32, offsets[i][1] + 32)
    for result, crop, (x, y) in zip(results, crops, offsets):
        if not (x or y):
            continue
        boxes = []
        for box in result.bboxes:
            a, b, c, d = box.bbox
            a, b, c, d = (
                max(0, a - x),
                max(0, b - y),
                min(crop.width, c - x),
                min(crop.height, d - y),
            )
            if a >= c or b >= d:
                continue
            box.polygon = [[a, b], [c, b], [c, d], [a, d]]
            boxes.append(box)
        result.bboxes = boxes
        result.image_bbox = [0, 0, crop.width, crop.height]
    return results


# Được gọi bởi: _read_figure_children
def _read_figure_crops(crops, predictor, wave):
    """Tìm vùng chữ trong từng ảnh hình rồi đọc chữ; trả về kết quả mỗi hình, hình lỗi là None.

    OCR only regions labelled as text/table/etc by this layout pass.
    The same RecognitionPredictor skips inner images; they are saved as-is."""

    def failed(indexes, error_type):
        for i in indexes:
            root = wave[i][3]
            root["candidate_failures"] += 1
            root["error_type"] = error_type

    results = [None] * len(crops)
    try:
        layouts = _visual_layout(crops, predictor.manager)
        if len(layouts) != len(crops):
            raise RuntimeError("Visual layout result count mismatch")
    except Exception as error:
        failed(range(len(crops)), type(error).__name__)
        return results
    usable = [i for i, layout in enumerate(layouts) if not layout.error]
    failed([i for i, layout in enumerate(layouts) if layout.error], "LayoutError")
    if not usable:
        return results
    try:
        recognized = predictor(
            [crops[i] for i in usable],
            layout_results=[layouts[i] for i in usable],
            full_page=False,
        )
        if len(recognized) != len(usable):
            raise RuntimeError("Visual OCR result count mismatch")
    except Exception as error:
        failed(usable, type(error).__name__)
        return results
    for i, result in zip(usable, recognized):
        results[i] = result
    return results


# Được gọi bởi: _read_figure_children
def _add_figure_child(block, order, child_index, box, parent_id, depth, root):
    """Ghi một vùng chữ trong hình vào hình mẹ, kèm chữ đọc được."""
    region_id = parent_id + "/" + str(child_index)
    child = dict(
        region_id=region_id,
        parent_region_id=parent_id,
        bbox=box,
        label=block.label,
        confidence=float(getattr(block, "confidence", None) or 0),
        visual_depth=depth,
        chunk_policy="surya_layout_region",
        ocr_status="failed" if block.error else "completed",
        **order,
    )
    root["children"].append(child)
    if block.error:
        root["candidate_failures"] += 1
        return child
    raw = block.html or ""
    text = _html_text(raw)
    if not text:
        child["ocr_status"] = "empty"
        return child
    child["ocr_validation"] = "surya_single_pass_unverified"
    child.update(source_html_metadata(raw))
    root["ocr_lines"].append(
        dict(
            text=text,
            bbox=box,
            score=child["confidence"],
            region_id=region_id,
            parent_region_id=parent_id,
            text_source="surya_image_layout_ocr",
            text_bbox_scope="surya_layout_region",
        )
    )
    return child


# Được gọi bởi: surya_visual_page
def _read_figure_children(image, predictor, sharp, text_boxes, wave):
    """Tìm và đọc các vùng chữ bên trong hình.

    Layout then block OCR on the figure crops; returns the text regions found inside them."""
    sx, sy = sharp.width / image.width, sharp.height / image.height
    # Exactly one batch of page-level image regions. Inner images are never queued.
    crops = [_masked_crop(sharp, sx, sy, text_boxes, box) for _, box, _, _ in wave]
    print(
        json.dumps(dict(event="surya_visual_layout", depth=wave[0][2], regions=len(wave))),
        flush=True,
    )
    results = _read_figure_crops(crops, predictor, wave)
    children = []
    for crop, result, (parent_id, parent_box, depth, root) in zip(crops, results, wave):
        if result is None:
            continue
        origin_x, origin_y = int(parent_box[0] * sx), int(parent_box[1] * sy)
        for child_index, (block, order) in enumerate(
            native_reading_order(result.blocks, scope=parent_id)
        ):
            # The extra pass extracts text only. Inner pictures are not
            # source chunks, graph nodes, or inputs to Granite.
            if normalize_layout(block.label) == "figure":
                continue
            local = list(block.bbox)
            if not _valid_box(local, crop.width, crop.height):
                root["candidate_failures"] += 1
                continue
            box = [
                (origin_x + local[0]) / sx,
                (origin_y + local[1]) / sy,
                min(image.width, (origin_x + local[2]) / sx),
                min(image.height, (origin_y + local[3]) / sy),
            ]
            if _belongs_to_page_text(box, text_boxes):
                root["excluded_page_text"] += 1
                continue
            children.append(
                _add_figure_child(block, order, child_index, box, parent_id, depth, root)
            )
    return children


# Được gọi bởi: surya_page
def surya_visual_page(image, predictor, layout, *, reset_budget=True, high_resolution_image=None):
    """Đọc thêm một lượt chữ nằm trong hình của trang.

    Run one extra layout -> block OCR pass inside each page image region.

    Each detected child is independent. Parent images never aggregate child
    text; IDs and bboxes retain the exact source containment and chunk boundary.
    """
    manager = predictor.manager
    if reset_budget and isinstance(manager, SuryaStreamManager):
        manager.begin_page()
    started = time.perf_counter()
    calls_before = len(manager.calls) if isinstance(manager, SuryaStreamManager) else 0
    sharp = high_resolution_image or image
    if abs(sharp.width / sharp.height - image.width / image.height) > 0.01:
        raise ValueError("Visual source images must have the same page aspect ratio")
    text_boxes = _page_text_boxes(layout, image)
    roots, pending = _figure_roots(layout, image)
    children = []
    if isinstance(manager, SuryaStreamManager):
        manager.visual_phase = True
    try:
        if pending:
            children = _read_figure_children(image, predictor, sharp, text_boxes, pending)
    finally:
        if isinstance(manager, SuryaStreamManager):
            manager.visual_phase = False
    for root in roots:
        root["status"] = _root_status(root)
    metrics = dict(
        policy=VISUAL_OCR_POLICY,
        regions=len(roots),
        child_regions=len(children),
        excluded_page_text_regions=sum(r["excluded_page_text"] for r in roots),
        ignored_tiny_text_regions=sum(r["ignored_tiny_text"] for r in roots),
        failed=sum(bool(r["candidate_failures"]) for r in roots),
        unreadable_regions=sum(r["status"] in {"partial", "unresolved"} for r in roots),
        candidate_failures=sum(r["candidate_failures"] for r in roots),
        candidate_rejections=sum(r["candidate_rejections"] for r in roots),
        text_regions=sum(len(r["ocr_lines"]) for r in roots),
        elapsed_s=round(time.perf_counter() - started, 3),
    )
    if isinstance(manager, SuryaStreamManager):
        metrics["generation_calls"] = manager.calls[calls_before:]
    print(
        json.dumps(
            dict(
                event="surya_visual_ocr",
                status="partial"
                if metrics["failed"] or metrics["unreadable_regions"]
                else "completed",
                **{k: v for k, v in metrics.items() if k != "generation_calls"},
            )
        ),
        flush=True,
    )
    return dict(regions=roots, metrics=metrics, cacheable=not metrics["failed"])


# A large figure can overlap an already extracted page text region.
# Deduplicate only equal text at the same location, never by text alone.
# Được gọi bởi: merge_visual_ocr
def _duplicate_line(candidate, lines):
    """Dòng chữ này đã có rồi không (cùng chữ và chồng từ 80%)."""
    text = " ".join(candidate.get("text", "").casefold().split())
    a = candidate.get("bbox", [])
    if not text or len(a) != 4:
        return False
    for existing in lines:
        if text != " ".join(existing.get("text", "").casefold().split()):
            continue
        b = existing.get("bbox", [])
        if len(b) != 4:
            continue
        overlap = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(
            0, min(a[3], b[3]) - max(a[1], b[1])
        )
        largest = max((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
        if largest > 0 and overlap / largest >= 0.8:
            return True
    return False


# Được gọi bởi: surya_page
def merge_visual_ocr(page, supplemental):
    """Ghép chữ đọc được trong hình vào kết quả trang.

    Flatten the region tree in source order, retaining each child as a chunk."""
    roots = [
        dict(r, region_id=r.get("region_id", f"surya:{i}"), chunk_policy="surya_layout_region")
        for i, r in enumerate(page["layout"])
    ]
    lines = []
    for line in page["ocr_lines"]:
        item = dict(line)
        if not item.get("region_id"):
            matches = [r for r in roots if list(r["bbox"]) == list(item["bbox"])]
            if len(matches) == 1:
                item["region_id"] = matches[0]["region_id"]
        lines.append(item)

    descendants = {}
    duplicates = 0
    for row in supplemental["regions"]:
        region = roots[row["index"]]
        if row["bbox"] != region["bbox"] or row["label"] != region["label"]:
            raise ValueError("Visual OCR source region mismatch")
        region.update(
            visual_ocr_status=row["status"],
            visual_ocr_error=row["error_type"],
            visual_ocr_candidate_failures=row.get("candidate_failures", 0),
            visual_ocr_candidate_rejections=row.get("candidate_rejections", 0),
        )
        duplicate_ids = set()
        for line in row.get("ocr_lines", []):
            if _duplicate_line(line, lines):
                duplicate_ids.add(line["region_id"])
                duplicates += 1
            else:
                lines.append(line)
        for child in row.get("children", []):
            if child["region_id"] in duplicate_ids:
                continue
            descendants.setdefault(child["parent_region_id"], []).append(child)
    flattened = []

    def visit(region):
        region = dict(region, source_region_order=len(flattened))
        flattened.append(region)
        for child in descendants.get(region["region_id"], []):
            visit(child)

    for region in roots:
        visit(region)
    result = dict(
        page,
        layout=flattened,
        ocr_lines=lines,
        metrics=dict(
            page.get("metrics", {}),
            visual_ocr=dict(supplemental["metrics"], duplicate_text_regions=duplicates),
            elapsed_s=supplemental["metrics"]["elapsed_s"],
            ocr_mode="single_image_layout_upgrade",
            generation_calls=supplemental["metrics"].get("generation_calls", []),
        ),
        visual_ocr_policy=VISUAL_OCR_POLICY,
        cacheable=supplemental["cacheable"],
    )
    return result


# ========================================================================================
# ĐỔI HTML của Surya thành chữ và bảng
# ========================================================================================


# Được gọi bởi: _html_text
class _TextParser(HTMLParser):
    """Lấy chữ thuần từ HTML mà Surya trả về."""

    def __init__(self):
        """Bộ lấy chữ thuần từ HTML của Surya."""
        super().__init__(convert_charrefs=True)
        self.parts = []

    # Được gọi bởi: thư viện HTMLParser, khi đọc từng thẻ HTML
    def handle_starttag(self, tag, attrs):
        """Gặp thẻ mở của khối thì xuống dòng."""
        if tag in {"br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4"}:
            self.parts.append("\n")

    # Được gọi bởi: thư viện HTMLParser, khi đọc từng thẻ HTML
    def handle_endtag(self, tag):
        """Hết ô thì thêm tab, hết khối thì xuống dòng."""
        if tag in {"td", "th"}:
            self.parts.append("\t")
        elif tag in {"p", "div", "li", "tr", "h1", "h2", "h3", "h4"}:
            self.parts.append("\n")

    # Được gọi bởi: thư viện HTMLParser, khi đọc từng thẻ HTML
    def handle_data(self, data):
        """Gom phần chữ."""
        self.parts.append(data)


# Được gọi bởi: _page_regions, _layout_ocr_page, _add_figure_child, source_html_metadata,
#   table_lines_service._recheck_empty_cell, table_lines_service.read_physical_cells,
#   table_lines_service.read_table_lines, table_lines_service.rescue_table_lines
def _html_text(html):
    """Đổi HTML thành chữ thuần, bỏ dòng trống."""
    parser = _TextParser()
    parser.feed(html)
    parser.close()
    return "\n".join(line.strip() for line in "".join(parser.parts).splitlines() if line.strip())


# Được gọi bởi: source_html_metadata
class _StructureParser(HTMLParser):
    """Lấy bảng và tiêu đề từ HTML mà Surya trả về."""

    def __init__(self):
        """Bộ đọc bảng và tiêu đề từ HTML của Surya."""
        super().__init__(convert_charrefs=True)
        self.rows, self.cells, self.headings = [], [], []
        self.row, self.cell, self.heading, self.table_depth = None, None, None, 0
        self.header_depth = 0
        self.invalid_table = False
        self.table_count = 0
        self.nested_table = False

    # Được gọi bởi: thư viện HTMLParser, khi đọc từng thẻ HTML
    def handle_starttag(self, tag, attrs):
        """Gặp thẻ mở: bắt đầu bảng, hàng, ô hoặc tiêu đề."""
        attrs = dict(attrs)
        if tag == "table":
            if self.table_depth == 0:
                self.table_count += 1
            else:
                self.nested_table = True
            self.table_depth += 1
        if tag == "thead" and self.table_depth == 1:
            self.header_depth += 1
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self.heading = dict(level=int(tag[1]), parts=[])
        if self.table_depth == 1 and tag == "tr":
            self.row = []
        if self.table_depth == 1 and self.row is not None and tag in {"td", "th"}:
            try:
                rowspan, colspan = int(attrs.get("rowspan", 1)), int(attrs.get("colspan", 1))
                if not 1 <= rowspan <= 200 or not 1 <= colspan <= 100:
                    self.invalid_table = True
                    self.cell = None
                    return
            except (TypeError, ValueError):
                self.invalid_table = True
                self.cell = None
                return
            self.cell = dict(
                parts=[],
                rowspan=rowspan,
                colspan=colspan,
                header=tag == "th" or self.header_depth > 0,
            )
        if tag in {"br", "p", "div", "li"} and self.cell is not None:
            self.handle_data("\n")

    # Được gọi bởi: _StructureParser.handle_starttag, _StructureParser.handle_endtag
    def handle_data(self, data):
        """Gom chữ vào ô hoặc tiêu đề đang mở."""
        if self.cell is not None:
            self.cell["parts"].append(data)
        if self.heading is not None:
            self.heading["parts"].append(data)

    # Được gọi bởi: thư viện HTMLParser, khi đọc từng thẻ HTML
    def handle_endtag(self, tag):
        """Gặp thẻ đóng: lưu ô, hàng hoặc tiêu đề vừa xong."""
        if tag in {"p", "div", "li"} and self.cell is not None:
            self.handle_data("\n")
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"} and self.heading is not None:
            self.headings.append(self.heading)
            self.heading = None
        if tag in {"td", "th"} and self.cell is not None:
            self.row.append(self.cell)
            self.cell = None
        if tag == "tr" and self.row is not None:
            self.rows.append(self.row)
            self.row = None
        if tag == "table":
            self.table_depth = max(0, self.table_depth - 1)
        if tag == "thead":
            self.header_depth = max(0, self.header_depth - 1)


# Được gọi bởi: source_html_metadata
def _html_grid(parser, metadata, strict_table):
    """Đặt các ô của bảng HTML vào lưới hàng và cột.

    Table cells with spans placed on a grid; an overlapping or ragged table is marked unresolved."""
    occupied, cells, rows = set(), [], []
    for row_number, row in enumerate(parser.rows, 1):
        column = 1
        for cell in row:
            while (row_number, column) in occupied:
                column += 1
            value = "".join(cell.pop("parts")).strip()
            cells.append(dict(row=row_number, column=column, text=value, **cell))
            for r in range(row_number, row_number + cell["rowspan"]):
                for c in range(column, column + cell["colspan"]):
                    if (r, c) in occupied or r > len(parser.rows):
                        return dict(
                            metadata,
                            table_structure_status="unresolved",
                            table_structure_error="overlapping_or_out_of_grid_span",
                        )
                    occupied.add((r, c))
            column += cell["colspan"]
        width = max((c for r, c in occupied if r == row_number), default=0)
        rows.append(
            [
                next(
                    (c["text"] for c in cells if c["row"] == row_number and c["column"] == col),
                    "",
                )
                for col in range(1, width + 1)
            ]
        )
    if strict_table and (not rows or len({len(row) for row in rows}) != 1):
        return dict(
            metadata,
            table_structure_status="unresolved",
            table_structure_error="incomplete_grid",
        )
    metadata.update(
        table_rows=rows,
        table_cells=cells,
        table_header_origin="surya_html_unreviewed",
        table_structure_status="model_supplied",
    )
    return metadata


# Được gọi bởi: _page_regions, _add_figure_child, table_lines_service.native_table_structure
def source_html_metadata(html, *, strict_table=False):
    """Lấy bảng và tiêu đề từ HTML của Surya.

    Preserve Surya's explicit HTML structure; never infer levels or columns."""
    parser = _StructureParser()
    parser.feed(html or "")
    parser.close()
    metadata = {}
    if strict_table and (
        parser.table_count != 1
        or parser.table_depth
        or parser.nested_table
        or parser.cell is not None
        or parser.row is not None
    ):
        return dict(
            table_structure_status="unresolved",
            table_structure_error="incomplete_or_multiple_tables",
        )
    if (
        len(parser.headings) == 1
        and "".join(parser.headings[0]["parts"]).strip() == _html_text(html).strip()
    ):
        metadata.update(
            heading_level=parser.headings[0]["level"],
            heading_source="surya_html",
            hierarchy_level_status="model_supplied",
        )
    if parser.invalid_table:
        metadata.update(
            table_structure_status="unresolved", table_structure_error="invalid_cell_span"
        )
    elif parser.rows:
        return _html_grid(parser, metadata, strict_table)
    return metadata


# ========================================================================================
# GỬI YÊU CẦU cho Surya và chặn đọc lặp
# ========================================================================================


# Được gọi bởi: SuryaStreamManager._token_budget, table_lines_service._read_line_boxes
def block_token_cap(image):
    """Số token tối đa khi đọc một khối, theo diện tích ảnh."""
    return max(BLOCK_MIN_TOKENS, int(image.width * image.height / BLOCK_PIXELS_PER_TOKEN))


# Được gọi bởi: SuryaStreamManager._stream
def repeating_output(text):
    """Phát hiện mô hình đang lặp đi lặp lại một nội dung.

    Detect repeated content, not indentation or a drawing's separator line."""
    tail = " ".join(text[-4000:].split())
    for cut in (0, 50):
        value = tail[:-cut] if cut else tail
        for size in range(24, min(500, len(value) // 4) + 1):
            unit = value[-size:]
            if any(char.isalnum() for char in unit) and value.endswith(unit * 4):
                return True
    return False


# Được gọi bởi: SuryaStreamManager._read, table_lines_service._read_line_boxes,
#   table_lines_service._recheck_empty_cell, table_lines_service._table_frame,
#   table_lines_service.native_table_structure, table_lines_service.read_physical_cells
def frame_text_crop(image, rescue=False):
    """Thêm lề cho ảnh chữ quá nhỏ hoặc quá hẹp.

    Keep every source pixel; give tiny/narrow text stable image-grid margins."""
    from PIL import Image, ImageOps

    if not rescue and image.height >= 48 and image.width <= 12 * image.height:
        return image
    crop = image.convert("RGB")
    if rescue:
        crop = ImageOps.autocontrast(crop)
    scale = min(4, max(1, 64 / crop.height), 2048 / crop.width)
    if scale > 1:
        crop = crop.resize(
            (round(crop.width * scale), round(crop.height * scale)), Image.Resampling.LANCZOS
        )
    frame = Image.new("RGB", (max(256, crop.width + 32), max(128, crop.height + 32)), "white")
    frame.paste(crop, ((frame.width - crop.width) // 2, (frame.height - crop.height) // 2))
    return frame


TRANSPORT_ERRORS = {"APITimeoutError", "APIConnectionError", "ReadError", "RemoteProtocolError"}


# Được gọi bởi: _read_full_page, surya_page, surya_visual_page, create_surya_predictor
class SuryaStreamManager:
    """Gọi Surya đọc ảnh, dừng sớm khi kết quả bị lặp và đọc lại khi cần.

    Use Surya's prompts/parsers, cancel repetition before decoding a whole page again."""

    def __init__(self, manager):
        """Bọc Surya để theo dõi và cắt sớm các lượt đọc bị lặp."""
        self.manager = manager
        self.client = None
        # Set around the figure pass: the library calls generate() itself, so it cannot be an argument.
        self.visual_phase = False
        self.begin_page()

    # Được gọi bởi: surya_page, surya_visual_page, SuryaStreamManager.__init__,
    #   inference_service.read_table
    def begin_page(self):
        """Bắt đầu đo thời gian cho một trang mới."""
        self.started = time.perf_counter()
        self.calls = []

    # Được gọi bởi: SuryaStreamManager.generate
    def _read(self, item, handle, retry, retry_reason, rescue):
        """Đọc một ảnh, lỗi thì thử lại một lần.

        One crop through the streaming server, with its single retry or whitespace rescue."""
        from surya.inference.schema import BatchOutputItem  # lazy: GPU library
        from surya.settings import settings  # lazy: GPU library

        started = time.perf_counter()
        page_budget = float(os.getenv("SURYA_PAGE_GENERATION_TIMEOUT", "0"))
        request_budget = float(os.getenv("SURYA_REQUEST_GENERATION_TIMEOUT", "0"))
        remaining = page_budget - (started - self.started) if page_budget > 0 else float("inf")
        limit = min(remaining, request_budget if request_budget > 0 else float("inf"))
        if item.metadata.get("table_cell_ocr"):
            limit = min(limit, 45, item.metadata["table_cell_deadline"] - started)
        visual_block = item.prompt_type == "block" and (
            item.metadata.get("visual_ocr") or self.visual_phase
        )
        crop = (
            frame_text_crop(item.image, rescue=True) if visual_block and rescue else item.image
        )
        messages, submitted_image = self._messages(item, crop)
        token_budget, area_capped, read_timeout = self._token_budget(item, retry, rescue)
        options = dict(
            model=handle.model_name,
            messages=messages,
            stream=True,
            stream_options={"include_usage": True},
            temperature=0,
            top_p=0.1,
            max_tokens=token_budget,
            timeout=max(1, min(limit, read_timeout)),
            logprobs=bool(item.request_logprobs or settings.SURYA_INFERENCE_LOGPROBS),
        )
        if item.guided_json is not None:
            options["response_format"] = dict(
                type="json_schema",
                json_schema=dict(name="surya_layout", schema=item.guided_json, strict=True),
            )
        if item.guided_regex is not None:
            options["extra_body"] = {"guided_regex": item.guided_regex}
        raw, status, tokens, logprobs = self._stream(
            options, item, started, limit, (area_capped, rescue)
        )
        probabilities = [
            math.exp(entry["logprob"]) for entry in logprobs if entry.get("logprob") is not None
        ]
        mean = sum(probabilities) / len(probabilities) if probabilities else None
        event = dict(
            prompt=item.prompt_type,
            status=status,
            elapsed_s=round(time.perf_counter() - started, 3),
            output_tokens=tokens or None,
            output_chars=len(raw),
            retries=int(retry),
            block_index=item.metadata.get("block_idx"),
            max_new_tokens=token_budget,
            retry_reason=retry_reason,
            rescue=rescue,
            region_index=item.metadata.get("page_idx"),
            source_image_size=list(item.image.size),
            input_image_size=list(submitted_image.size),
        )
        if item.metadata.get("visual_ocr") or self.visual_phase:
            event["visual_ocr"] = True
        self.calls.append(event)
        print(json.dumps(dict(event="surya_runtime", **event)), flush=True)
        if (
            not retry
            and item.prompt_type == "block"
            and status in {"whitespace_loop_cancelled", "token_budget_exceeded", *TRANSPORT_ERRORS}
            and (page_budget <= 0 or time.perf_counter() - self.started < page_budget)
        ):
            # Retry only this failed crop once; optional deadlines are opt-in.
            replacement = self._retry_item(item, status)
            return self.generate([replacement], retry=True, retry_reason=status)[0]
        if (
            visual_block
            and retry
            and not rescue
            and status == "whitespace_loop_cancelled"
            and (page_budget <= 0 or time.perf_counter() - self.started < page_budget)
        ):
            # One final, deterministic rescue; never repeat successful siblings
            # or recurse through pictures. Failed output remains unavailable.
            replacement = copy(item)
            return self.generate([replacement], retry=True, retry_reason=status, rescue=True)[0]
        return BatchOutputItem(
            raw=raw if status == "completed" else "",
            token_count=tokens,
            error=status != "completed",
            mean_token_prob=mean,
            logprobs=logprobs,
            metadata=item.metadata,
        )

    # Được gọi bởi: SuryaStreamManager._read
    @staticmethod
    def _messages(item, crop):
        """Tin nhắn chứa ảnh gửi cho Surya.

        Chat messages carrying the crop as a PNG data URL; also returns the image actually sent."""
        from surya.inference.prompts import PROMPT_MAPPING  # lazy: GPU library
        from surya.inference.util import scale_to_fit  # lazy: GPU library

        buffer = io.BytesIO()
        submitted_image = scale_to_fit(crop)
        submitted_image.save(buffer, format="PNG")
        messages = [
            dict(
                role="user",
                content=[
                    dict(
                        type="image_url",
                        image_url=dict(
                            url="data:image/png;base64,"
                            + base64.b64encode(buffer.getvalue()).decode("ascii")
                        ),
                    ),
                    dict(type="text", text=item.prompt or PROMPT_MAPPING[item.prompt_type]),
                ],
            )
        ]
        return messages, submitted_image

    # Được gọi bởi: SuryaStreamManager._read
    @staticmethod
    def _token_budget(item, retry, rescue):
        """Giới hạn độ dài và thời gian đọc cho một ảnh.

        (max tokens, whether the crop's area capped it, read timeout) for one crop."""
        token_budget = item.max_tokens or 2048
        area_capped = False
        # A whole page can take minutes to reach its first token; a crop cannot.
        read_timeout = (
            30
            if item.prompt_type == "block"
            else float(os.getenv("SURYA_PAGE_READ_TIMEOUT_SECONDS", "300"))
        )
        if item.prompt_type == "block":
            # Layout count estimates omit markup/code punctuation. Provide headroom
            # up front; EOS still ends short crops immediately without a retry.
            minimum = max(1024, int(os.getenv("SURYA_MIN_BLOCK_TOKENS", "1024")))
            if retry:
                minimum *= 2
            token_budget = min(8192, max(minimum, token_budget * 2))
            if rescue:
                token_budget = min(token_budget, 1024)
            area_cap = block_token_cap(item.image)
            area_capped = area_cap < token_budget
            token_budget = min(token_budget, area_cap)
        return token_budget, area_capped, read_timeout

    # Được gọi bởi: SuryaStreamManager._read
    def _stream(self, options, item, started, limit, caps):
        """Nhận kết quả dần và dừng sớm nếu bị lặp.

        Stream the completion and cancel loops early; returns (raw, status, tokens, logprobs)."""
        area_capped, rescue = caps
        raw, status, tokens, logprobs, last_check = "", "unfinished", 0, [], 0
        try:
            if limit <= 0:
                raise TimeoutError("Surya page generation budget exceeded")
            with self.client.chat.completions.create(**options) as stream:
                for chunk in stream:
                    if time.perf_counter() - started >= limit:
                        status = "deadline_exceeded"
                        break
                    if chunk.usage:
                        tokens = chunk.usage.completion_tokens
                    if not chunk.choices:
                        continue
                    choice = chunk.choices[0]
                    raw += choice.delta.content or ""
                    if choice.logprobs and choice.logprobs.content:
                        logprobs.extend(entry.model_dump() for entry in choice.logprobs.content)
                    whitespace_run = len(raw) - len(raw.rstrip(" \t\u00a0"))
                    if whitespace_run >= max(256, item.image.width // 2):
                        status = "whitespace_loop_cancelled"
                        break
                    if len(raw) >= (384 if rescue else 1000) and len(raw) - last_check >= (
                        128 if rescue else 200
                    ):
                        last_check = len(raw)
                        if repeating_output(raw):
                            status = "repetition_cancelled"
                            break
                    if choice.finish_reason:
                        status = (
                            "completed"
                            if choice.finish_reason == "stop"
                            # More tokens than the crop can hold: a loop, not a long text cut short.
                            else (
                                "area_budget_exceeded"
                                if area_capped
                                else "token_budget_exceeded"
                            )
                        )
            # Closing the SSE stream cancels the llama.cpp task, including loops.
        except Exception as error:
            status = type(error).__name__
        return raw, status, tokens, logprobs

    # Được gọi bởi: SuryaStreamManager._read
    @staticmethod
    def _retry_item(item, status):
        """Chuẩn bị ảnh cho lần đọc lại.

        The crop to retry: wider framing after a whitespace loop, a doubled budget unless transport failed."""
        replacement = copy(item)
        if status == "whitespace_loop_cancelled":
            from PIL import Image  # lazy: GPU-side imaging

            # Wider framing prevents the decoder's endless <pre> indentation.
            # Every original pixel and the source layout bbox remain unchanged.
            framed = Image.new(
                "RGB", (int(item.image.width * 1.32), item.image.height), "white"
            )
            framed.paste(item.image.convert("RGB"), (0, 0))
            replacement.image = framed
        # Transport failure does not justify changing pixels, sampling or
        # token budget. Retry the original crop; completed siblings stay.
        if status not in TRANSPORT_ERRORS:
            replacement.max_tokens = min(4096, (item.max_tokens or 2048) * 2)
        return replacement

    # Được gọi bởi: SuryaStreamManager._read, thư viện Surya, table_lines_service._read_line_boxes,
    #   table_lines_service._recheck_empty_cell, table_lines_service.read_physical_cells
    def generate(self, batch, *, retry=False, retry_reason=None, rescue=False):
        """Đọc một lô ảnh, giữ đúng thứ tự."""
        if not batch:
            return []
        from openai import OpenAI

        handle = self.manager.backend.start()
        if self.client is None:
            # Disable hidden HTTP retries as well as the library's three OCR retries.
            self.client = OpenAI(api_key="EMPTY", base_url=handle.base_url, max_retries=0)

        def read(item):
            return self._read(item, handle, retry, retry_reason, rescue)

        workers = min(
            len(batch),
            max(1, int(os.getenv("SURYA_CROP_CONCURRENCY", "2"))),
            self.manager.backend.capacity(),
        )
        if workers <= 1:
            return [read(item) for item in batch]
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="surya-crop") as pool:
            # map retains source order even when a later crop finishes first.
            return list(pool.map(read, batch))


# ========================================================================================
# MÁY CHỦ SURYA: bật, tự khởi động lại, tắt
# ========================================================================================


# Được gọi bởi: ManagedSuryaBackend.start
def _bind_windows_child_lifetime(process):
    """Để Windows tự tắt Surya khi tiến trình cha dừng.

    Close a Windows job on parent exit, including a native crash."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class IoCounters(ctypes.Structure):
        _fields_ = [
            (name, ctypes.c_ulonglong)
            for name in (
                "ReadOperationCount",
                "WriteOperationCount",
                "OtherOperationCount",
                "ReadTransferCount",
                "WriteTransferCount",
                "OtherTransferCount",
            )
        ]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BasicLimits),
            ("IoInfo", IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    if not isinstance(getattr(process, "_handle", None), int):
        return None
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    )
    kernel.SetInformationJobObject.restype = wintypes.BOOL
    kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    kernel.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    limits = ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
        error = ctypes.get_last_error()
        kernel.CloseHandle(job)
        raise ctypes.WinError(error)
    if not kernel.AssignProcessToJobObject(job, wintypes.HANDLE(int(process._handle))):
        error = ctypes.get_last_error()
        kernel.CloseHandle(job)
        raise ctypes.WinError(error)
    return job


# Được gọi bởi: ManagedSuryaBackend.suspend
def _close_windows_child_job(job):
    """Đóng nhóm tiến trình con trên Windows."""
    if job is not None:
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel.CloseHandle.restype = wintypes.BOOL
        if not kernel.CloseHandle(job):
            raise ctypes.WinError(ctypes.get_last_error())


# Được gọi bởi: create_surya_predictor
class ManagedSuryaBackend:
    """Bật, tắt và kiểm tra máy chủ Surya chạy trên máy này.

    Own the existing local binary, restart crashes without downloading weights."""

    def __init__(self, backend):
        """Quản lý máy chủ Surya chạy trên máy này."""
        self.backend, self.process, self.job = backend, None, None
        self.lock = RLock()
        self.url = os.environ["SURYA_INFERENCE_URL"].rstrip("/")
        parsed = urlparse(self.url)
        if parsed.hostname not in {"127.0.0.1", "localhost"} or parsed.scheme != "http":
            raise ValueError("Managed Surya requires a local HTTP endpoint")
        self.port = parsed.port
        atexit.register(self.suspend)

    # Được gọi bởi: ManagedSuryaBackend.start
    def ready(self):
        """Máy chủ Surya đã sẵn sàng chưa."""
        try:
            with urlopen(self.url + "/models", timeout=2) as response:
                return any(
                    row["id"] == "datalab-to/surya-ocr-2"
                    for row in json.load(response).get("data", [])
                )
        except (OSError, ValueError, KeyError):
            return False

    # Được gọi bởi: SuryaStreamManager.generate
    def start(self):
        """Bật máy chủ Surya nếu chưa chạy và chờ tới khi sẵn sàng."""
        with self.lock:
            if not self.ready():
                self.suspend()
                binary = Path(os.environ["LLAMA_CPP_BINARY"])
                model = Path(os.environ["SURYA_GGUF_LOCAL_MODEL_PATH"])
                projection = Path(os.environ["SURYA_GGUF_LOCAL_MMPROJ_PATH"])
                template = model.parent / "chat_template.jinja"
                if not all(path.is_file() for path in (binary, model, projection, template)):
                    raise RuntimeError("Existing local Surya files are unavailable")
                # Never start over an unrelated service bound to this port.
                import socket

                with socket.socket() as check:
                    if check.connect_ex(("127.0.0.1", self.port)) == 0:
                        raise RuntimeError(
                            "Surya port is occupied by an unhealthy or different service"
                        )
                command = [
                    str(binary),
                    "-m",
                    str(model),
                    "--mmproj",
                    str(projection),
                    "--chat-template-file",
                    str(template),
                    "--image-min-tokens",
                    "1024",
                    "--alias",
                    "datalab-to/surya-ocr-2",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(self.port),
                    "--parallel",
                    os.getenv("SURYA_INFERENCE_PARALLEL", "2"),
                    "--ctx-size",
                    os.getenv("SURYA_INFERENCE_CTX_SIZE", "32768"),
                    "--n-gpu-layers",
                    "99",
                    "--jinja",
                    *os.getenv("SURYA_INFERENCE_EXTRA_ARGS", "").split(),
                ]
                # runtime/models/surya/<model> -> runtime/logs/surya-managed.log
                log = model.parent.parent.parent / "logs" / "surya-managed.log"
                log.parent.mkdir(parents=True, exist_ok=True)
                with log.open("ab") as output:
                    self.process = subprocess.Popen(
                        command,
                        stdout=output,
                        stderr=subprocess.STDOUT,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                try:
                    self.job = _bind_windows_child_lifetime(self.process)
                except Exception:
                    self.process.terminate()
                    self.process.wait(timeout=5)
                    self.process = None
                    raise
                print(
                    json.dumps(
                        dict(event="surya_backend", status="starting", pid=self.process.pid)
                    ),
                    flush=True,
                )
                deadline = time.monotonic() + 60
                while not self.ready():
                    if self.process.poll() is not None or time.monotonic() >= deadline:
                        self.suspend()
                        raise RuntimeError("Surya backend could not recover within startup budget")
                    time.sleep(0.25)
                self.backend.stop()  # Invalidate the library's stale HTTP handle.
                print(
                    json.dumps(dict(event="surya_backend", status="ready", pid=self.process.pid)),
                    flush=True,
                )
            return self.backend.start()

    # Được gọi bởi: SuryaStreamManager.generate
    def capacity(self):
        """Số yêu cầu Surya xử lý được cùng lúc."""
        return self.backend.capacity()

    # Được gọi bởi: ManagedSuryaBackend.__init__, ManagedSuryaBackend.start, release_surya_backend
    def suspend(self):
        """Tắt máy chủ Surya để trả bộ nhớ GPU."""
        with self.lock:
            if self.process is not None:
                if self.process.poll() is None:
                    self.process.terminate()
                    try:
                        self.process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        self.process.kill()
                        self.process.wait(timeout=5)
                self.process = None
                job, self.job = self.job, None
                _close_windows_child_job(job)
                self.backend.stop()
                print(json.dumps(dict(event="surya_backend", status="released")), flush=True)


# Được gọi bởi: layout_extractor.local_predictor, inference_service.with_surya
def create_surya_predictor():
    """Tạo bộ đọc Surya.

    One Surya backend, with bounded streaming over layout and OCR crops."""
    from surya.inference import SuryaInferenceManager
    from surya.recognition import RecognitionPredictor

    global _managed_backend
    manager = SuryaInferenceManager()
    if os.getenv("SURYA_MANAGED_BACKEND") == "1":
        if _managed_backend is None:
            _managed_backend = ManagedSuryaBackend(manager.backend)
        manager.backend = _managed_backend
    return RecognitionPredictor(SuryaStreamManager(manager))


# Được gọi bởi: inference_service.on_gpu, inference_service.release_idle_models
def release_surya_backend():
    """Tắt máy chủ Surya để lấy lại bộ nhớ GPU.

    Release only the process owned by this runtime, for CUDA recovery."""
    if _managed_backend is not None:
        _managed_backend.suspend()
