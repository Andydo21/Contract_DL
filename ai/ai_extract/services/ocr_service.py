"""Page-level OCR helpers: fastText language ID, docTR page orientation, and VietOCR Vietnamese text reader."""

import base64
import functools
import io
import logging
import os
import re
import threading

_lang_lock = threading.Lock()
_lang_model = []
LETTER = re.compile(r"[^\W\d_]")


# ========================================================================================
# NHẬN DIỆN NGÔN NGỮ (fastText lid.176)
# ========================================================================================


# Được gọi bởi: language
def _load_language():
    """Nạp mô hình nhận diện ngôn ngữ fastText, chỉ một lần."""
    with _lang_lock:
        if not _lang_model:
            import fasttext

            # fastText prints a deprecation notice on every load.
            fasttext.FastText.eprint = lambda *args, **kwargs: None
            _lang_model.append(
                fasttext.load_model(
                    os.path.abspath(
                        os.getenv("LANGID_MODEL_PATH", "runtime/models/langid/lid.176.ftz")
                    )
                )
            )
    return _lang_model[0]


# Được gọi bởi: contract_pipeline_service.query_in_document_language,
#   contract_pipeline_service.request_qwen, surya_inference_service._layout_ocr_page,
#   table_lines_service._prefer_vietocr, table_lines_service._read_vietnamese_cells,
#   table_lines_service.rescue_table_lines, table_lines_service.vietocr_table_cells,
#   table_lines_service.vietocr_table_lines
def language(text):
    """Nhận biết ngôn ngữ của đoạn chữ.

    The ISO 639-1 code of a text, or None when it holds no letter, such as '30.000.000'.
    The text is lower-cased: on 599 benchmark blocks, capital headings such as 'HỢP ĐỒNG DỊCH VỤ'
    came back Swedish or Ukrainian 14 times; lower-cased, every block was told Vietnamese or not correctly."""
    if not LETTER.search(text or ""):
        return None
    labels, _ = _load_language().predict(" ".join(text.split()).lower(), k=1)
    return labels[0].removeprefix("__label__")


# ========================================================================================
# XOAY TRANG CHO THẲNG (docTR MobileNetV3)
# ========================================================================================


MODEL_ID = "doctr-mobilenet_v3_small_page_orientation-8e60325c"
MIN_CONFIDENCE = 0.9
# The model looks at the page at 512 pixels; a smaller copy is enough to send.
SEND_SIZE = 1024
ANGLES = {0, 90, 180, 270}
_orient_lock = threading.Lock()
_orient_model = []


# Được gọi bởi: infer
def _load_orientation():
    """Nạp mô hình nhận biết trang bị xoay, chỉ một lần."""
    with _orient_lock:
        if not _orient_model:
            import torch
            from doctr.models import page_orientation_predictor

            predictor = page_orientation_predictor(pretrained=False)
            path = os.getenv(
                "PAGE_ORIENTATION_MODEL_PATH",
                "runtime/models/doctr/mobilenet_v3_small_page_orientation-8e60325c.pt",
            )
            # The checkpoint is downloaded; load tensors only, never pickled code.
            predictor.model.load_state_dict(
                torch.load(os.path.abspath(path), map_location="cpu", weights_only=True)
            )
            predictor.model.eval()
            _orient_model.append(predictor)
    return _orient_model[0]


# Được gọi bởi: detect, inference_service.page_orientation
def infer(image):
    """Phần chạy trên máy GPU: tìm góc xoay của trang.

    Runtime side: the counter-clockwise turn that puts the page upright."""
    import numpy as np

    predictor = _load_orientation()
    with _orient_lock:
        _, angles, confidences = predictor([np.asarray(image.convert("RGB"))])
    return dict(angle=int(angles[0]) % 360, confidence=float(confidences[0]), model=MODEL_ID)


# Được gọi bởi: upright
def detect(image):
    """Tìm góc xoay của trang; có máy GPU thì gửi sang đó."""
    from django.conf import settings

    url = getattr(settings, "RAG_INFERENCE_URL", "")
    if not url:
        return infer(image)
    import requests
    from .layout_extractor import NGROK_HEADERS  # lazy: imports this module

    small = image.copy()
    small.thumbnail((SEND_SIZE, SEND_SIZE))
    buffer = io.BytesIO()
    small.save(buffer, format="PNG")
    response = requests.post(
    # [TRÍCH XUẤT HỢP ĐỒNG 21] gửi ảnh thu nhỏ sang máy GPU. MỞ TỆP views/inference_views.py, hàm page_orientation
        url.rstrip("/") + "/rag/page_orientation",
        headers=NGROK_HEADERS,
        timeout=(5, 120),
        json=dict(image_base64=base64.b64encode(buffer.getvalue()).decode("ascii")),
    )
    response.raise_for_status()
    result = response.json()
    if result.get("model") != MODEL_ID or result.get("angle") not in ANGLES:
        raise ValueError("Page orientation runtime is outdated or invalid")
    return result


# Được gọi bởi: layout_extractor.image_records, layout_extractor.pdf_pages
def upright(image, *companions):
    """Xoay trang cho thẳng.

    Turn the page and its sharper copies by the angle the model names; an unsure answer leaves them.
    Returns the images in the order given, then the angle applied."""
    if os.getenv("PAGE_ORIENTATION", "model").lower() == "off":
        return (image, *companions, 0)
    try:
        found = detect(image)
        # [TRÍCH XUẤT HỢP ĐỒNG 20] hỏi docTR trang bị xoay bao nhiêu độ; chắc từ 0,9 mới xoay
    except Exception as error:
        # A failed orientation call must not fail the document; read the page as it lies.
        logging.getLogger(__name__).warning(
            "Page orientation unavailable, page kept as is: %s: %s", type(error).__name__, error
        )
        return (image, *companions, 0)
    angle = found["angle"] if found["confidence"] >= MIN_CONFIDENCE else 0
    if not angle:
        return (image, *companions, 0)
    turned = []
    for picture in (image, *companions):
        if picture is None:
            turned.append(None)
            continue
        turned.append(picture.rotate(angle, expand=True))
        picture.close()
    return (*turned, angle)


# ========================================================================================
# ĐỌC CHỮ TIẾNG VIỆT (Surya tìm dòng, VietOCR đọc)
# ========================================================================================


_vietocr_lock = threading.Lock()
_vietocr_models = {}
LINE_BATCH = 64
CELL_PIECE = 8  # pixels: a line is cut at a cell edge only into pieces this wide


# Được gọi bởi: read_lines, read_blocks
def _load_vietocr():
    """Nạp VietOCR và bộ tìm dòng chữ, chỉ một lần."""
    with _vietocr_lock:
        if not _vietocr_models:
            import torch
            from surya.detection import DetectionPredictor
            from vietocr.tool.config import Cfg
            from vietocr.tool.predictor import Predictor

            device = "cuda" if torch.cuda.is_available() else "cpu"
            detector = DetectionPredictor.local(
                checkpoint=os.path.abspath(
                    os.getenv("SURYA_TEXT_DETECTION_PATH", "runtime/models/surya-text-detection")
                ),
                device=device,
            )
            detector.disable_tqdm = True
            # load_config_from_name downloads the config from vocr.vn on every load; its certificate expired
            # (2026-12) and every page failed, so the same config is kept with the weights.
            config = Cfg.load_config_from_file(
                os.getenv("VIETOCR_CONFIG", "runtime/models/vietocr/config.yml")
            )
            config["weights"] = os.path.abspath(
                os.getenv("VIETOCR_WEIGHTS", "runtime/models/vietocr/vgg_transformer.pth")
            )
            config["device"] = "cuda:0" if device == "cuda" else "cpu"
            config["predictor"]["beamsearch"] = False
            # VietOCR loads its checkpoint with plain torch.load; refuse pickled code.
            original = torch.load
            torch.load = functools.partial(original, weights_only=True)
            try:
                reader = Predictor(config)
            finally:
                torch.load = original
            _vietocr_models.update(detector=detector, reader=reader)
    return _vietocr_models["detector"], _vietocr_models["reader"]


# Được gọi bởi: inference_service.release_idle_models
def unload():
    """Gỡ VietOCR khỏi bộ nhớ GPU."""
    with _vietocr_lock:
        if not _vietocr_models:
            return
        _vietocr_models.clear()
    import torch

    if torch.cuda.is_available():
        torch.cuda.empty_cache()


# Được gọi bởi: _read_crops
def restore_vietocr_quotes(text):
    """Sửa dấu ngoặc kép bị VietOCR đọc thành dấu hỏi.

    VietOCR's vocab lacks curly quotes (“ ”) and reads bold curly quote pairs as ?...? around a phrase.
    A real Vietnamese question mark never opens a word, so ?<letter>...<alnum>? on one line is a quote pair."""
    if text.count("?") < 2:
        return text
    chars = list(text)
    n, i = len(chars), 0
    while i < n:
        if chars[i] == "?" and (i == 0 or chars[i - 1] in " ([{\t") and i + 1 < n and chars[i + 1].isalpha():
            j = i + 2
            while j < n and chars[j] != "\n":
                if (
                    chars[j] == "?"
                    and chars[j - 1].isalnum()
                    and (j + 1 == n or chars[j + 1] in " )]}.,;:\t")
                ):
                    chars[i] = '"'
                    chars[j] = '"'
                    i = j
                    break
                j += 1
        i += 1
    return "".join(chars)


# Được gọi bởi: read_lines, read_blocks
def _read_crops(reader, image, boxes, with_prob):
    """Cho VietOCR đọc từng ô ảnh, theo lô.

    Read each box (4 px margin) in batches; probabilities are empty unless with_prob."""
    width, height = image.size
    crops = [
        image.crop(
            (
                max(0, int(x0) - 4),
                max(0, int(y0) - 4),
                min(width, int(x1) + 4),
                min(height, int(y1) + 4),
            )
        )
        for x0, y0, x1, y1 in boxes
    ]
    read, probability = [], []
    for offset in range(0, len(crops), LINE_BATCH):
        if with_prob:
            texts, probs = reader.predict_batch(crops[offset : offset + LINE_BATCH], return_prob=True)
            read.extend(restore_vietocr_quotes(t) for t in texts)
            probability.extend(float(p) for p in probs)
        else:
            read.extend(restore_vietocr_quotes(t) for t in reader.predict_batch(crops[offset : offset + LINE_BATCH]))
    return read, probability


# Được gọi bởi: table_lines_service.vietocr_table_lines
def read_lines(image, split=None, models=None):
    """Tìm và đọc mọi dòng chữ trong ảnh, kèm độ tin cậy.

    Every detected text line with where it is, what it says and VietOCR's probability for it.
    split may cut detected boxes first, e.g. where a line runs over a table's column boundary."""
    detector, reader = models or _load_vietocr()
    boxes = [list(line.bbox) for line in detector([image])[0].bboxes]
    if split:
        boxes = split(boxes)
    read, probability = _read_crops(reader, image, boxes, True)
    return [
        dict(bbox=box, text=text.strip(), probability=p)
        for box, text, p in zip(boxes, read, probability)
        if text.strip()
    ]


# Được gọi bởi: read_blocks
def lines_in_blocks(lines, blocks, width):
    """Xếp từng dòng chữ vào khối chứa nó.

    Give each detected line to one block and order that block's lines for reading."""
    margin, row = max(4, width // 300), max(8, width // 124)
    used, grouped = set(), []
    for x0, y0, x1, y1 in blocks:
        inside = [
            (index, line)
            for index, line in enumerate(lines)
            if index not in used
            and x0 - margin <= (line[0] + line[2]) / 2 <= x1 + margin
            and y0 - margin <= (line[1] + line[3]) / 2 <= y1 + margin
        ]
        used.update(index for index, _ in inside)
        inside.sort(key=lambda item: (round(item[1][1] / row), item[1][0]))
        # A block with no detected line is still read whole rather than dropped.
        grouped.append([line for _, line in inside] or [[x0, y0, x1, y1]])
    return grouped


# Được gọi bởi: read_blocks
def split_at_cell_edges(lines, blocks):
    """Cắt dòng chữ chạy từ khối này sang khối bên cạnh.

    Cut a detected line where it runs from one block into the next at the same height."""
    pieces = []
    for x0, y0, x1, y1 in lines:
        middle = (y0 + y1) / 2
        edges = sorted(
            {
                edge
                for bx0, by0, bx1, by1 in blocks
                if by0 <= middle <= by1
                for edge in (bx0, bx1)
                if x0 + CELL_PIECE < edge < x1 - CELL_PIECE
            }
        )
        cuts = [x0, *edges, x1]
        pieces.extend([a, y0, b, y1] for a, b in zip(cuts, cuts[1:]))
    return pieces


# Được gọi bởi: surya_inference_service._layout_ocr_page, table_lines_service.vietocr_table_cells
def read_blocks(image, blocks, models=None, confidence=False, split_lines=False):
    """Đọc chữ của từng khối bằng VietOCR.

    Return one text per block; pixels outside the supplied blocks are not read."""
    if not blocks:
        return []
    detector, reader = models or _load_vietocr()
    lines = [line.bbox for line in detector([image])[0].bboxes]
    if split_lines:
        lines = split_at_cell_edges(lines, blocks)
    grouped = lines_in_blocks(lines, blocks, image.size[0])
    boxes = [line for block_lines in grouped for line in block_lines]
    read, probability = _read_crops(reader, image, boxes, confidence)
    texts, cursor = [], 0
    for block_lines in grouped:
        parts = read[cursor : cursor + len(block_lines)]
        text = "\n".join(part for part in parts if part.strip())
        texts.append(
            (text, min(probability[cursor : cursor + len(block_lines)], default=0.0))
            if confidence
            else text
        )
        cursor += len(block_lines)
    return texts
