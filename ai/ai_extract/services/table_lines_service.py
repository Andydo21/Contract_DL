"""Rebuild table body rows from the positions of text lines, column by column.

A rate table often rules only its frame: the body is one physical band holding many text lines. Rows taken
from a learned row detector then drift from the text. On the BXD appendix, page 15, every value after
"Thiết bị kiểm tra đèn chiếu sáng / phía trước" (a name over two lines) moved one row down: "Thiết bị đo khí
thải" got 0,0042 instead of 0,0085, and the last row was lost.

Here a band's rows come from its name column, the column with the most lines. A value level with a name line
belongs to it; a value midway between two name lines marks one name wrapped over both. A name line with no
value joins the line above only when it sits closer to it than rows sit to each other (a wrapped heading such
as "Vật liệu, nhiên liệu, dụng cụ / lao động"); otherwise it stays a row of its own (a heading such as
"Nhân công"). A column whose lines form one unbroken block, such as a service name merged down the body, or
whose single line sits mid-band, stays one merged cell. A value that fits none of this, or two values landing
in one row, marks the table for review instead of being placed silently.
Only geometry is used; the text of a line never decides where it goes. The first band (the header) and bands
holding one logical row keep the grid they were given, with its spans.
"""

import math
import os
import re
import statistics
import time
from pathlib import Path
from threading import RLock

from .surya_inference_service import (
    VIETOCR_DOUBT,
    _html_text,
    block_token_cap,
    frame_text_crop,
    source_html_metadata,
)

ALIGN = 0.35  # of the median line height: a value this close to a name line is level with it
FULL_RULE = 0.85  # of the table width: a rule this long separates bands
MIN_BODY_LINES = 3  # name lines that make a band worth realigning
WRAP_GAP = 0.88  # of the median gap between name lines: closer than this is one wrapped name
FULL_LINE = 0.15  # of the column width: a line ending this close to the column's right edge is full
MIN_PIECE = 8  # pixels: a detected line crossing a column cut is split only into pieces this wide
SLIVER = 0.6  # of the line height: a piece narrower than this is a spilled glyph, not a cell's text
WARNING = "row_alignment_unverified"


# ========================================================================================
# DÙNG CHUNG: tính toán trên toạ độ khung
# ========================================================================================


# Được gọi bởi: text_bands, _merged_column, _visual_lines, body_bands, _place_values, _name_groups,
#   align_band, band_row, header_grid
def _center(box):
    """Toạ độ giữa theo chiều dọc của khung."""
    return (box[1] + box[3]) / 2


# Được gọi bởi: body_bands, align_band, band_row
def _column(box, x_cuts):
    """Khung này thuộc cột nào."""
    middle = (box[0] + box[2]) / 2
    for index in range(len(x_cuts) - 1):
        if x_cuts[index] <= middle < x_cuts[index + 1]:
            return index
    return 0 if middle < x_cuts[0] else len(x_cuts) - 2


# Được gọi bởi: body_bands, _rebuild_from_lines
def _pitch(lines):
    """Chiều cao dòng chữ thường gặp (trung vị)."""
    return statistics.median([line["bbox"][3] - line["bbox"][1] for line in lines] or [1])


# Được gọi bởi: chưa có chỗ nào trong hệ thống
def inside(cell, band, slack):
    """Ô có nằm trong dải ngang này không."""
    return band[0] - slack <= cell["bbox"][1] and cell["bbox"][3] <= band[1] + slack


# Được gọi bởi: infer_table_structure
def box_iou(a, b):
    """Tỉ lệ chồng nhau của hai khung (0 tới 1)."""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    inter = max(0, w) * max(0, h)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


# Được gọi bởi: _snap_model_columns, _column_cuts, physical_table_grid
def _cluster(values, distance=None, *, tolerance):
    """Gộp các toạ độ gần nhau thành một.

    Medians of runs of sorted values closer than distance (default: tolerance)."""
    distance = tolerance if distance is None else distance
    groups = []
    for value in sorted(values):
        if not groups or value - groups[-1][-1] > distance:
            groups.append([value])
        else:
            groups[-1].append(value)
    return [float(statistics.median(group)) for group in groups]


# Được gọi bởi: _merged_groups, physical_table_grid
def _coverage(intervals, low, high, *, tolerance):
    """Đường kẻ phủ bao nhiêu phần của đoạn.

    Share of [low, high] covered by the intervals, gaps up to tolerance bridged."""
    merged = []
    for a, b in sorted(
        (max(a, low), min(b, high)) for a, b in intervals if min(b, high) > max(a, low)
    ):
        if merged and a <= merged[-1][1] + tolerance:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return sum(b - a for a, b in merged) / max(1, high - low)


# Được gọi bởi: table_line_boxes, vietocr_table_lines
def split_at_columns(boxes, x_cuts):
    """Cắt dòng chữ chạy qua ranh giới cột.

    A detected line running over a column boundary is two cells' text: cut it there."""
    pieces = []
    for x0, y0, x1, y1 in boxes:
        # A sliver narrower than a glyph is the last letter spilling over the cut ("Scalar" read as a lone "R").
        least = max(MIN_PIECE, SLIVER * (y1 - y0))
        edges = [x0, *(cut for cut in x_cuts[1:-1] if x0 + least < cut < x1 - least), x1]
        pieces.extend([a, y0, b, y1] for a, b in zip(edges, edges[1:]))
    return pieces


# Được gọi bởi: text_bands
def bands(horizontal, x_cuts, top, bottom):
    """Chia bảng thành các dải ngang theo những đường kẻ chạy hết chiều rộng."""
    width = x_cuts[-1] - x_cuts[0]
    cuts = sorted(
        {
            round(line[1])
            for line in horizontal
            if line[2] - line[0] >= width * FULL_RULE and top < line[1] < bottom
        }
    )
    edges = [top, *cuts, bottom]
    return [(a, b) for a, b in zip(edges, edges[1:]) if b - a > 2]


# Được gọi bởi: body_bands, _rebuilt_bands
def text_bands(lines, x_cuts, horizontal, top, bottom):
    """Các dải ngang có chứa chữ."""
    return [
        band
        for band in bands(horizontal, x_cuts, top, bottom)
        if any(band[0] <= _center(l["bbox"]) < band[1] for l in lines)
    ]


# ========================================================================================
# BƯỚC 1: tìm đường kẻ và dựng lưới ô từ đường kẻ
# ========================================================================================


# Được gọi bởi: native_table_structure, _recognize_physical_table
def table_rule_observations(image, column_boxes=None):
    """Tìm và đo các đường kẻ trong ảnh bảng.

    Measure image strokes; return evidence separately from reconstruction."""
    import cv2
    import numpy as np

    gray = cv2.cvtColor(np.array(image.convert("RGB")), cv2.COLOR_RGB2GRAY)
    height, width = gray.shape
    binary = cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 15, 2
    )
    horizontal_mask = cv2.morphologyEx(
        binary, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (max(20, width // 25), 1))
    )
    # A shaded header has a real color boundary even where no dark rule is
    # drawn. Measure long horizontal contrast edges as separator evidence.
    contrast = cv2.convertScaleAbs(cv2.Sobel(gray, cv2.CV_16S, 0, 1, ksize=3))
    contrast = cv2.threshold(contrast, 12, 255, cv2.THRESH_BINARY)[1]
    contrast = cv2.morphologyEx(
        contrast,
        cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (max(20, width // 25), 1)),
    )
    contrast = cv2.morphologyEx(
        contrast,
        cv2.MORPH_CLOSE,
        cv2.getStructuringElement(cv2.MORPH_RECT, (max(3, round(width * 0.008)), 1)),
    )
    horizontal_mask |= contrast
    vertical_mask = cv2.morphologyEx(
        binary,
        cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(18, height // 15))),
    )
    vcontrast = cv2.convertScaleAbs(cv2.Sobel(gray, cv2.CV_16S, 1, 0, ksize=3))
    vcontrast = cv2.threshold(vcontrast, 12, 255, cv2.THRESH_BINARY)[1]
    vcontrast = cv2.morphologyEx(
        vcontrast,
        cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(8, round(width * 0.004)))),
    )
    vertical_mask |= vcontrast
    horizontal = []
    horizontal_segments = []
    vertical = []
    for contour in cv2.findContours(horizontal_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
        x, y, w, h = cv2.boundingRect(contour)
        segment = [x, y + (h - 1) / 2, x + w, y + (h - 1) / 2]
        if w > max(8, width * 0.02):
            horizontal_segments.append(segment)
        if w > width * 0.15:
            horizontal.append(segment)
    for contour in cv2.findContours(vertical_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
        x, y, w, h = cv2.boundingRect(contour)
        if h > max(6, height * 0.01):
            vertical.append([x + (w - 1) / 2, y, x + (w - 1) / 2, y + h])
    return dict(
        width=width,
        height=height,
        horizontal=horizontal,
        horizontal_segments=horizontal_segments,
        vertical=vertical,
        ink=binary,
        horizontal_mask=horizontal_mask,
        vertical_mask=vertical_mask,
    )


# Được gọi bởi: physical_table_grid
def _rectangular_cells(groups, xs, ys):
    """Tạo ô từ các nhóm gộp; nhóm không vuông vắn thì coi là chưa rõ.

    One cell per merged group of grid positions; a group that is not a rectangle is ambiguous."""
    cells = []
    for group in groups:
        r0 = min(r for r, c in group)
        r1 = max(r for r, c in group) + 1
        c0 = min(c for r, c in group)
        c1 = max(c for r, c in group) + 1
        if len(group) != (r1 - r0) * (c1 - c0):
            raise ValueError("Ambiguous nonrectangular merged cell")
        cells.append(
            dict(
                row=r0 + 1,
                column=c0 + 1,
                rowspan=r1 - r0,
                colspan=c1 - c0,
                bbox=[xs[c0], ys[r0], xs[c1], ys[r1]],
            )
        )
    return cells


# Được gọi bởi: _column_cuts
def _snap_model_columns(xs, observed, ends, support, tolerance):
    """Dời các vạch cột mô hình đoán về đúng đường kẻ thấy trên ảnh ở gần đó.

    A partial physical rule gives a sharper column boundary than the approximate detector box.
    Only snap within its local column gap."""
    for i in range(1, len(xs) - 1):
        reach = min(xs[i] - xs[i - 1], xs[i + 1] - xs[i]) * 0.2
        nearby = [x for x in observed if abs(x - xs[i]) < reach]
        best = max(nearby, key=support) if nearby else None
        if nearby and support(best) >= 0.5:
            xs[i] = best
            continue
        candidates = [v for v in ends if abs(v - xs[i]) < reach]
        if candidates:
            xs[i] = max(
                _cluster(candidates, tolerance=tolerance),
                key=lambda x: (sum(abs(v - x) <= tolerance for v in candidates), -abs(x - xs[i])),
            )
    return xs


# Được gọi bởi: physical_table_grid
def _column_cuts(horizontal, vertical, column_boxes, left, right, support, tolerance, x_tolerance):
    """Các vạch chia cột, lấy từ mô hình nếu có, không thì từ đường kẻ dọc; kèm nơi lấy."""
    inner = [l[0] for l in vertical if left + 2 * x_tolerance < l[0] < right - 2 * x_tolerance]
    observed = _cluster(inner, x_tolerance, tolerance=tolerance)
    if column_boxes and 1 <= len(column_boxes) <= 64:
        boxes = sorted(column_boxes, key=lambda box: box[0])
        xs = [float(left), *[(a[2] + b[0]) / 2 for a, b in zip(boxes, boxes[1:])], float(right)]
        ends = [
            v
            for line in horizontal
            for v in (line[0], line[2])
            if left + tolerance < v < right - tolerance
        ]
        xs, origin = _snap_model_columns(xs, observed, ends, support, tolerance), "model_columns"
    elif observed:
        xs, origin = [float(left), *observed, float(right)], "visible_rules"
    else:
        raise ValueError("Column boundaries unresolved")
    if any(b - a < 2 for a, b in zip(xs, xs[1:])):
        raise ValueError("Conflicting column boundaries")
    return xs, origin


# Được gọi bởi: physical_table_grid
def _full_rules(horizontal, xs, tolerance):
    """Các đường kẻ ngang có hai đầu chạm vạch cột.

    A short mark inside a cell cannot authorize a new row. Separator ends
    must reach actual column boundaries, including partial rules at spans."""
    return [
        line
        for line in horizontal
        if all(min(abs(end - x) for x in xs) <= 3 * tolerance for end in (line[0], line[2]))
    ]


# Được gọi bởi: physical_table_grid
def _model_spans(spanning_boxes, xs, ys):
    """Đổi các ô gộp mô hình nhìn ra thành những hàng và cột nó phủ lên.

    The detector can express a colspan on a borderless axis. Align it to
    physical rows and learned columns, as in TATR's structure postprocessing."""
    spans = []
    for x0, y0, x1, y1 in spanning_boxes:
        rows = {r for r, (a, b) in enumerate(zip(ys, ys[1:])) if y0 <= (a + b) / 2 <= y1}
        columns = {c for c, (a, b) in enumerate(zip(xs, xs[1:])) if x0 <= (a + b) / 2 <= x1}
        if rows and len(columns) > 1:
            spans.append((rows, columns))
    return spans


# Được gọi bởi: physical_table_grid
def _merged_groups(xs, ys, row_rules, vertical, spans, ruled, tolerance, x_tolerance):
    """Gộp hai ô kề nhau khi giữa chúng không có đường kẻ; trả về các nhóm (hàng, cột)."""
    rows, columns = len(ys) - 1, len(xs) - 1
    parents = list(range(rows * columns))

    def find(i):
        while parents[i] != i:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i

    def divided(segments, low, high, margin, enough):
        """Các đoạn kẻ có phủ đủ cạnh chung của hai ô không, bỏ qua một ít ở hai đầu."""
        inset = (high - low) * margin
        return _coverage(segments, low + inset, high - inset, tolerance=tolerance) >= enough

    for row in range(rows):
        for col in range(columns):
            identity = row * columns + col
            x0, x1 = xs[col : col + 2]
            y0, y1 = ys[row : row + 2]
            if row + 1 < rows:
                below = [(l[0], l[2]) for l in row_rules if abs(l[1] - y1) <= tolerance]
                if not divided(below, x0, x1, 0.12, 0.5):
                    parents[find(identity + columns)] = find(identity)
            # Missing dividers authorize a colspan only on an axis which has
            # actual internal ruling. Borderless model columns stay distinct.
            if col + 1 < columns:
                beside = [(l[1], l[3]) for l in vertical if abs(l[0] - x1) <= x_tolerance]
                spanned = any(row in rr and {col, col + 1} <= cc for rr, cc in spans)
                if spanned or (ruled and not divided(beside, y0, y1, 0.03, 0.9)):
                    parents[find(identity + 1)] = find(identity)
    groups = {}
    for row in range(rows):
        for col in range(columns):
            groups.setdefault(find(row * columns + col), []).append((row, col))
    return list(groups.values())


# Được gọi bởi: _physical_rows, corroborated_table_grid, _recognize_physical_table
def physical_table_grid(
    width,
    height,
    horizontal,
    vertical,
    column_boxes=None,
    spanning_boxes=(),
    *,
    atomic=False,
    row_segments=None,
    flexible_rows=False,
):
    """Dựng lưới ô từ các đường kẻ nhìn thấy trên ảnh.

    Decode observed separators, never text baselines, into physical cells.

    Production column counts come from the structure model; observed rules
    refine their boundaries. Missing rules imply spans on a visibly ruled axis.
    """
    tolerance = max(2, round(min(width, height) * 0.004))
    x_tolerance = max(tolerance, round(width * 0.005))
    if len(horizontal) < 2:
        raise ValueError("No reliable physical row separators")
    left = min(line[0] for line in horizontal)
    right = max(line[2] for line in horizontal)
    top = min((l[1] for l in vertical), default=0)
    bottom = max((l[3] for l in vertical), default=height)

    def vertical_support(x):
        """Tỉ lệ chiều cao bảng có đường kẻ dọc ở vị trí x."""
        near = [(l[1], l[3]) for l in vertical if abs(l[0] - x) <= x_tolerance]
        return _coverage(near, top, bottom, tolerance=tolerance)

    xs, column_origin = _column_cuts(
        horizontal, vertical, column_boxes, left, right, vertical_support, tolerance, x_tolerance
    )
    if not flexible_rows:
        horizontal = _full_rules(horizontal, xs, tolerance)
    ys = _cluster([line[1] for line in horizontal], tolerance=tolerance)
    if not 2 <= len(ys) <= 201:
        raise ValueError("Physical row boundaries unresolved")
    if not atomic and any(
        abs(line[1] - ys[0]) <= 3 * tolerance
        and line[3] > ys[-1] + 3 * tolerance
        and min(abs(line[0] - left), abs(line[0] - right)) <= x_tolerance
        for line in vertical
    ):
        raise ValueError("Table bottom is clipped; preserve source for review")
    rows, columns = len(ys) - 1, len(xs) - 1
    if rows * columns > 2048:
        raise ValueError("Physical grid exceeds cell budget")
    if atomic:
        groups = [[(r, c)] for r in range(rows) for c in range(columns)]
    else:
        ruled = any(vertical_support(x) >= 0.5 for x in xs[1:-1])
        spans = _model_spans(spanning_boxes, xs, ys)
        groups = _merged_groups(
            xs, ys, row_segments or horizontal, vertical, spans, ruled, tolerance, x_tolerance
        )
    cells = _rectangular_cells(groups, xs, ys)
    return dict(
        rows=rows,
        columns=columns,
        x_cuts=xs,
        y_cuts=ys,
        column_origin=column_origin,
        cells=sorted(cells, key=lambda cell: (cell["row"], cell["column"])),
    )


# ========================================================================================
# BƯỚC 2: đối chiếu đường kẻ với Table Transformer
# ========================================================================================


_table_structure_lock = RLock()
_table_structure_model = {}


# Được gọi bởi: infer_table_structure
def _table_structure():
    """Nạp mô hình Table Transformer, chỉ một lần.

    Load the table structure model once per process: loading it for every table printed a load report
    and read the weights from disk each time. It is small (about 29M parameters) and runs on CPU."""
    with _table_structure_lock:
        if not _table_structure_model:
            from transformers import AutoImageProcessor, TableTransformerForObjectDetection

            location = os.getenv(
                "TABLE_COLUMN_MODEL_PATH",
                str(Path(__file__).resolve().parents[3] / "runtime/models/table-transformer"),
            )
            _table_structure_model.update(
                processor=AutoImageProcessor.from_pretrained(location, local_files_only=True),
                model=TableTransformerForObjectDetection.from_pretrained(
                    location, local_files_only=True
                ).eval(),
            )
        return _table_structure_model["processor"], _table_structure_model["model"]


# Được gọi bởi: _recognize_physical_table, recognize_physical_table
def infer_table_structure(image):
    """Dùng Table Transformer tìm cột và ô gộp.

    Read column and spanning-cell objects from the local structure model."""
    import torch

    processor, model = _table_structure()
    with _table_structure_lock, torch.inference_mode():
        prediction = model(**processor(images=image, return_tensors="pt"))
    result = processor.post_process_object_detection(
        prediction, threshold=0.7, target_sizes=torch.tensor([[image.height, image.width]])
    )[0]
    objects = [
        dict(label=model.config.id2label[int(label)], bbox=box.tolist(), score=float(score))
        for label, box, score in zip(result["labels"], result["boxes"], result["scores"])
    ]
    # DETR can emit one column/row twice; keep the higher-scoring box of a near-identical pair.
    kept = []
    for o in sorted(objects, key=lambda o: -o["score"]):
        if o["label"] in ("table column", "table row") and any(
            k["label"] == o["label"] and box_iou(k["bbox"], o["bbox"]) > 0.5 for k in kept
        ):
            continue
        kept.append(o)
    objects = kept
    return dict(
        columns=[o["bbox"] for o in objects if o["label"] == "table column"],
        spans=[
            o["bbox"]
            for o in sorted(objects, key=lambda o: -o["score"])
            if o["label"] == "table spanning cell"
        ],
        rows=[
            o["bbox"]
            for o in sorted(objects, key=lambda o: o["bbox"][1])
            if o["label"] == "table row"
        ],
    )


# Được gọi bởi: corroborated_table_grid
def _physical_rows(image, rules, columns, model_rows, prediction):
    """Ranh giới hàng theo đường kẻ; không dùng được thì trả None.

    Rows from the ink rules, trimmed of caption padding; None when the rules give no usable grid."""
    import numpy as np

    physical = None
    try:
        horizontal = rules["horizontal"]
        native = prediction.get("structure_provider") == "surya_table_rec"
        if native and model_rows:
            # A letter's contrast edge is not a new physical row. Require a
            # nearby learned row boundary before using short/full ink rules.
            bands = [(b[1], b[3]) for b in model_rows]
            horizontal = [
                line
                for line in horizontal
                if any(
                    min(abs(line[1] - a), abs(line[1] - b)) <= max(3, (b - a) * 0.25)
                    for a, b in bands
                )
            ]
        physical = physical_table_grid(
            image.width,
            image.height,
            horizontal,
            rules["vertical"],
            columns,
            atomic=True,
            flexible_rows=native,
        )
        # Padding can include a caption underline followed by an empty strip.
        # It is not a table row. Never trim a row containing source pixels.
        while physical["rows"] > 1:
            x0, x1 = physical["x_cuts"][0], physical["x_cuts"][-1]
            y0, y1 = physical["y_cuts"][:2]
            pad = min(max(3, round(min(image.size) * 0.006)), max(1, int((y1 - y0) / 4)))
            ink = rules["ink"][
                math.ceil(y0) + pad : math.floor(y1) - pad,
                math.ceil(x0) + pad : math.floor(x1) - pad,
            ]
            if ink.size == 0 or np.count_nonzero(ink) > 2:
                break
            physical["y_cuts"].pop(0)
            physical["rows"] -= 1
    except ValueError:
        pass
    return physical


# Được gọi bởi: corroborated_table_grid
def _choose_row_source(prediction, rules, physical, model_rows, source_rows):
    """Chọn nguồn để chia hàng: đường kẻ, mô hình hay chữ gốc.

    Which row evidence wins (origin label, whether the ruled cells are used); raises when they disagree."""
    physical_count = physical["rows"] if physical else 0
    full_rules = False
    if physical:
        width = physical["x_cuts"][-1] - physical["x_cuts"][0]
        full_rules = all(
            any(abs(l[1] - y) < 4 and l[2] - l[0] >= width * 0.85 for l in rules["horizontal"])
            for y in physical["y_cuts"]
        )
    native_coalescing = (
        prediction.get("structure_provider") == "surya_table_rec"
        and physical
        and min(source_rows, prediction.get("reference_row_count", source_rows))
        < physical_count
        < max(source_rows, prediction.get("reference_row_count", source_rows))
        and physical["y_cuts"][0] >= model_rows[0][1] - 5
        and physical["y_cuts"][-1] <= model_rows[-1][3] + 5
    )
    if prediction.get("structure_provider") != "surya_table_rec" and model_rows:
        # The learned TATR row boxes define rows even on borderless tables.
        # Missing interior rules do not prove that separate rows are merged.
        origin = "tatr_model_rows"
        use_physical = False
    elif native_coalescing:
        origin = "physical_cells_with_native_columns"
        use_physical = True
    elif physical and full_rules and len(model_rows) >= 2 * physical_count:
        origin = "physical_cells_override_wrapped_model_rows"
        use_physical = True
    elif source_rows and source_rows == len(model_rows):
        origin = "source_model_row_consensus"
        use_physical = False
    elif physical and source_rows == physical_count:
        origin = "physical_source_row_consensus"
        use_physical = True
    elif physical and physical_count == len(model_rows):
        origin = "physical_model_row_consensus"
        use_physical = False
    elif (
        physical
        and source_rows
        and min(source_rows, len(model_rows)) < physical_count < max(source_rows, len(model_rows))
    ):
        origin = "physical_rows_between_independent_predictions"
        use_physical = True
    else:
        raise ValueError("Independent row predictions disagree; retain original source")
    native = prediction.get("structure_provider") == "surya_table_rec"
    if native and physical and physical_count == len(model_rows):
        use_physical = True
        origin = "physical_native_row_consensus"
    return origin, use_physical


# Được gọi bởi: corroborated_table_grid
def _snap_native_rows(ys, physical):
    """Chỉnh ranh giới hàng về đúng đường kẻ gần nhất.

    Match learned row boundaries to distinct observed rules; None when they would shift any row too far."""
    # Match learned boundaries to distinct observed rules. A glyph edge
    # can add an extra rule inside a header; it must not shift all rows.
    candidates = physical["y_cuts"]
    states = {0: (0.0, [])}
    for target in ys:
        following = {}
        best = None
        for j, value in enumerate(candidates):
            if j in states and (best is None or states[j][0] < best[0]):
                best = states[j]
            if best is not None:
                following[j + 1] = (best[0] + abs(value - target), best[1] + [value])
        states = following
    if states:
        matched = min(states.values(), key=lambda item: item[0])[1]
        limits = [
            max(8, (ys[min(i + 1, len(ys) - 1)] - ys[max(0, i - 1)]) * 0.45)
            for i in range(len(ys))
        ]
        if all(abs(a - b) <= limit for a, b, limit in zip(ys, matched, limits)):
            return matched
    return None


# Được gọi bởi: corroborated_table_grid
def _row_column_cuts(xs, ys, rules, native):
    """Vị trí chia cột của từng hàng.

    Column cuts per row; native rows move a cut onto a full-height vertical rule near it."""
    rows, cols = len(ys) - 1, len(xs) - 1
    row_xs = [xs[:] for _ in range(rows)]
    if native:
        for row in range(rows):
            y0, y1 = ys[row : row + 2]
            for col in range(cols - 1):
                low = (xs[col] + xs[col + 1]) / 2
                high = (xs[col + 1] + xs[col + 2]) / 2
                candidates = [
                    l
                    for l in rules["vertical"]
                    if low < l[0] < high
                    and l[1] <= y0 + (y1 - y0) * 0.1
                    and l[3] >= y1 - (y1 - y0) * 0.1
                ]
                if candidates:
                    row_xs[row][col + 1] = min(candidates, key=lambda l: abs(l[0] - xs[col + 1]))[0]
    return row_xs


# Được gọi bởi: corroborated_table_grid
def _apply_spans(prediction, rules, xs, ys, row_xs):
    """Gộp các ô theo kết quả của mô hình.

    Merge grid cells under the model's spans, unless a rule divides them or a span overlaps another."""
    rows, cols = len(ys) - 1, len(xs) - 1
    native = prediction.get("structure_provider") == "surya_table_rec"

    def has_divider(row, col):
        y0, y1 = ys[row : row + 2]
        x = row_xs[row][col + 1]
        radius = (
            max(3, min(xs[col + 1] - xs[col], xs[col + 2] - xs[col + 1]) * 0.05)
            if native
            else min(xs[col + 1] - xs[col], xs[col + 2] - xs[col + 1]) * 0.2
        )
        inset = 0.15 if prediction.get("structure_provider") == "surya_table_rec" else 0.03
        return any(
            abs(l[0] - x) <= radius
            and l[1] <= y0 + (y1 - y0) * inset
            and l[3] >= y1 - (y1 - y0) * inset
            for l in rules["vertical"]
        )

    def row_separators(row):
        radius = min(ys[row + 1] - ys[row], ys[row + 2] - ys[row + 1]) * 0.12
        return [
            l
            for l in rules.get("horizontal_segments", rules["horizontal"])
            if abs(l[1] - ys[row + 1]) <= max(3, radius)
        ]

    def row_divides(row, col):
        a, b = row_xs[row][col : col + 2]
        return any(min(b, l[2]) - max(a, l[0]) >= (b - a) * 0.5 for l in row_separators(row))

    groups = [{(r, c)} for r in range(rows) for c in range(cols)]
    for a, b, c, d in prediction.get("spans", []):
        rr = [r for r in range(rows) if b <= (ys[r] + ys[r + 1]) / 2 <= d]
        cc = [k for k in range(cols) if a <= (xs[k] + xs[k + 1]) / 2 <= c]
        region = {(r, k) for r in rr for k in cc}
        if len(region) < 2:
            continue
        if any(has_divider(r, k) for r in rr for k in cc if k + 1 in cc):
            continue
        if any(row_divides(r, k) for r in rr if r + 1 in rr for k in cc):
            continue
        overlaps = [g for g in groups if g & region]
        if any(not g <= region for g in overlaps):
            continue  # TATR span NMS.
        groups = [g for g in groups if not g & region] + [region]
    return groups


# Được gọi bởi: _recognize_physical_table
def corroborated_table_grid(image, rules, prediction, source_cells):
    """Dựng lưới khi đường kẻ và mô hình khớp nhau; không khớp thì để chưa rõ.

    Require agreement for row topology; align model spans to a learned grid.

    Columns always come from the detector. Physical ruling can recover a row
    omitted by the model or coalesce wrapped OCR lines into physical cells.
    A disagreement is retained as unresolved, never accepted as a new fact.
    """
    columns = sorted(prediction["columns"], key=lambda b: b[0])
    model_rows = sorted(prediction.get("rows", []), key=lambda b: b[1])
    if not columns or len(columns) > 64:
        raise ValueError("Table model did not confirm columns")
    source_rows = max((c["row"] + c.get("rowspan", 1) - 1 for c in source_cells), default=0)
    source_columns = max((c["column"] + c.get("colspan", 1) - 1 for c in source_cells), default=0)
    if (
        source_columns
        and source_columns != len(columns)
        and not prediction.get("columns_confirmed")
    ):
        raise ValueError("Independent column predictions disagree; retain original source")
    physical = _physical_rows(image, rules, columns, model_rows, prediction)
    origin, use_physical = _choose_row_source(
        prediction, rules, physical, model_rows, source_rows
    )
    native = prediction.get("structure_provider") == "surya_table_rec"
    if use_physical and not native:
        # Re-run on the selected boundaries so source/caption padding cannot
        # reintroduce a trimmed row. Geometry, rather than text, owns spans.
        selected = [
            l
            for l in rules["horizontal"]
            if physical["y_cuts"][0] - 2 <= l[1] <= physical["y_cuts"][-1] + 2
        ]
        grid = physical_table_grid(
            image.width,
            image.height,
            selected,
            rules["vertical"],
            columns,
            row_segments=rules.get("horizontal_segments"),
        )
        grid["row_origin"] = origin
        return grid
    xs = [
        max(0, min(b[0] for b in columns)),
        *[(a[2] + b[0]) / 2 for a, b in zip(columns, columns[1:])],
        min(image.width, max(b[2] for b in columns)),
    ]
    ys = [
        max(0, model_rows[0][1]),
        *[(a[3] + b[1]) / 2 for a, b in zip(model_rows, model_rows[1:])],
        min(image.height, model_rows[-1][3]),
    ]
    if physical:
        xs = physical["x_cuts"][:]
    if use_physical:
        ys = physical["y_cuts"][:]
    elif native and physical and len(physical["y_cuts"]) >= len(ys):
        snapped = _snap_native_rows(ys, physical)
        if snapped is not None:
            ys = snapped
            origin = "native_rows_snapped_to_observed_rules"
    rows, cols = len(ys) - 1, len(xs) - 1
    if rows * cols > 2048 or any(b <= a for cuts in (xs, ys) for a, b in zip(cuts, cuts[1:])):
        raise ValueError("Invalid learned table grid")
    row_xs = _row_column_cuts(xs, ys, rules, native)

    groups = _apply_spans(prediction, rules, xs, ys, row_xs)
    # A missing line is not evidence of a merged cell: borderless tables and
    # partially ruled tables still have separate model-predicted cells.
    cells = []
    for group in groups:
        r0 = min(r for r, c in group)
        r1 = max(r for r, c in group) + 1
        c0 = min(c for r, c in group)
        c1 = max(c for r, c in group) + 1
        cells.append(
            dict(
                row=r0 + 1,
                column=c0 + 1,
                rowspan=r1 - r0,
                colspan=c1 - c0,
                bbox=[
                    min(row_xs[r][c0] for r in range(r0, r1)),
                    ys[r0],
                    max(row_xs[r][c1] for r in range(r0, r1)),
                    ys[r1],
                ],
            )
        )
    return dict(
        rows=rows,
        columns=cols,
        x_cuts=xs,
        y_cuts=ys,
        row_origin=origin,
        column_origin="model_columns",
        cells=sorted(cells, key=lambda c: (c["row"], c["column"])),
    )


# ========================================================================================
# DỰ PHÒNG: dùng lưới của Surya khi bước 1 và 2 không được
# ========================================================================================


# Được gọi bởi: recognize_physical_table
def native_table_structure(image, predictor, original, source_cells):
    """Dùng lưới của Surya khi cách đầu tiên thất bại.

    Use Surya's trained table_rec rows/columns when the first grid fails."""
    import numpy as np
    from surya.table_rec import TableRecPredictor

    framed = frame_text_crop(image)
    result = TableRecPredictor(manager=predictor.manager)([framed])[0]
    if result.error:
        raise ValueError("Surya table structure prediction failed")
    scale = 1 if framed is image else min(4, max(1, 64 / image.height), 2048 / image.width)
    dx = (framed.width - round(image.width * scale)) // 2
    dy = (framed.height - round(image.height * scale)) // 2

    def original_box(box):
        return [
            max(0, min(image.width, (box[0] - dx) / scale)),
            max(0, min(image.height, (box[1] - dy) / scale)),
            max(0, min(image.width, (box[2] - dx) / scale)),
            max(0, min(image.height, (box[3] - dy) / scale)),
        ]

    rows = sorted([original_box(r.bbox) for r in result.rows], key=lambda b: b[1])
    columns = sorted([original_box(c.bbox) for c in result.cols], key=lambda b: b[0])
    rows = [b for b in rows if b[3] > b[1]]
    columns = [b for b in columns if b[2] > b[0]]
    if not rows or not columns:
        raise ValueError("Surya did not confirm table rows and columns")
    rules = table_rule_observations(image)

    # Padding is often returned as a row by tiny-table inference. Remove it
    # only when its interior contains no text pixels after separator removal.
    def blank(box):
        a, b, c, d = map(lambda v: max(0, int(v)), box)
        ink = rules["ink"][b + 3 : min(image.height, d) - 3, a + 3 : min(image.width, c) - 3].copy()
        if not ink.size:
            return True
        separators = rules["horizontal_mask"][
            b + 3 : min(image.height, d) - 3, a + 3 : min(image.width, c) - 3
        ].copy()
        if "vertical_mask" in rules:
            separators |= rules["vertical_mask"][
                b + 3 : min(image.height, d) - 3, a + 3 : min(image.width, c) - 3
            ]
        ink[separators > 0] = 0
        return np.count_nonzero(ink) <= 2

    while len(rows) > 1 and blank(rows[0]):
        rows.pop(0)
    while len(rows) > 1 and blank(rows[-1]):
        rows.pop()
    source_rows = max((c["row"] + c.get("rowspan", 1) - 1 for c in source_cells), default=0)
    source_columns = max((c["column"] + c.get("colspan", 1) - 1 for c in source_cells), default=0)
    primary_rows = original.get("rows", [])
    # A neighboring caption can be inside the padded crop but above a table
    # independently located by the source and first structure detector.
    if primary_rows and len(original["columns"]) == source_columns:
        top = min((b[1] for b in primary_rows), default=0)
        while len(rows) > source_rows and rows[0][3] <= top:
            rows.pop(0)
    if source_rows == 1 and len(rows) > 1:
        # A narrow header can be split into padding/text bands. The full-HTML
        # task supplies a second learned row-count observation for this case.
        full = TableRecPredictor(manager=predictor.manager).predict_full([framed])[0]
        if not full.error:
            cells = source_html_metadata(full.html or full.raw or "").get("table_cells", [])
            populated = {c["row"] for c in cells if c.get("text", "").strip()}
            if len(populated) == 1:
                rows = [
                    [
                        min(b[0] for b in rows),
                        min(b[1] for b in rows),
                        max(b[2] for b in rows),
                        max(b[3] for b in rows),
                    ]
                ]
    confirmed = len(columns) in {len(original["columns"]), source_columns}
    if not confirmed:
        raise ValueError("Native columns lack independent confirmation")
    primary_columns = sorted(original["columns"], key=lambda b: b[0])
    if len(columns) == len(primary_columns):
        extent = primary_columns[-1][2] - primary_columns[0][0]
        coverage = sum(max(0, b[2] - b[0]) for b in primary_columns) / max(1, extent)
        if coverage >= 0.8:
            columns = primary_columns
    return dict(
        rows=rows,
        columns=columns,
        spans=original.get("spans", []) if len(columns) == len(original["columns"]) else [],
        columns_confirmed=True,
        reference_row_count=len(primary_rows),
        structure_provider="surya_table_rec",
    )


# ========================================================================================
# BƯỚC 3a: tìm và đọc các dòng chữ trong bảng
# ========================================================================================


_line_detector_lock = RLock()
_line_detector = []


# Được gọi bởi: table_line_boxes
def _table_line_detector():
    """Nạp bộ tìm dòng chữ của Surya, chỉ một lần.

    Surya's text line detector (datalab-to/line_det_2.20), loaded once per process."""
    with _line_detector_lock:
        if not _line_detector:
            import torch
            from surya.detection import DetectionPredictor

            location = os.getenv(
                "SURYA_TEXT_DETECTION_PATH",
                str(Path(__file__).resolve().parents[3] / "runtime/models/surya-text-detection"),
            )
            detector = DetectionPredictor.local(
                checkpoint=os.path.abspath(location),
                device="cuda" if torch.cuda.is_available() else "cpu",
            )
            detector.disable_tqdm = True
            _line_detector.append(detector)
        return _line_detector[0]


# Được gọi bởi: _rebuild_from_lines
def table_line_boxes(image, x_cuts, horizontal=(), vertical=(), detector=None):
    """Khung của mọi dòng chữ trong bảng.

    Every text line of a table as a box in table pixels, from Surya's line detector; None when unavailable."""
    if len(x_cuts) < 2:
        return None
    try:
        detector = detector or _table_line_detector()
        with _line_detector_lock:
            boxes = [list(line.bbox) for line in detector([image])[0].bboxes]
    except Exception as error:
        import logging

        logging.getLogger(__name__).warning(
            "Table line detector unavailable, keeping model rows: %s: %s",
            type(error).__name__,
            error,
        )
        return None
    import numpy as np

    body = body_bands([dict(bbox=box) for box in boxes], x_cuts, horizontal, 0, image.height)
    near = 0.02 * (x_cuts[-1] - x_cuts[0])
    dark = np.asarray(image.convert("L")) < 160

    def blank_gap(box, cut):
        y0, y1 = max(0, int(box[1])), min(dark.shape[0], int(math.ceil(box[3])))
        x0, x1 = max(0, int(box[0])), min(dark.shape[1], int(math.ceil(box[2])))
        column = dark[y0:y1, x0:x1].any(axis=0)
        at = int(cut) - x0
        if not 0 <= at < len(column) or column[at]:
            return False
        left = right = at
        while left > 0 and not column[left - 1]:
            left -= 1
        while right < len(column) - 1 and not column[right + 1]:
            right += 1
        return left > 0 and right < len(column) - 1 and right - left + 1 >= box[3] - box[1]

    pieces = []
    for box in boxes:
        middle = (box[1] + box[3]) / 2
        if any(a <= middle < b for a, b in body):
            pieces.extend(split_at_columns([box], x_cuts))
        else:
            height = box[3] - box[1]
            ruled = sorted(
                {
                    rule[0]
                    for rule in vertical
                    if rule[1] <= box[1]
                    and rule[3] >= box[3]
                    and rule[3] - rule[1] >= 2 * height
                    and any(abs(rule[0] - cut) <= near for cut in x_cuts[1:-1])
                }
                | {cut for cut in x_cuts[1:-1] if blank_gap(box, cut)}
            )
            pieces.extend(split_at_columns([box], [float("-inf"), *ruled, float("inf")]))
    return pieces


# Được gọi bởi: _rebuild_from_lines
def vietocr_table_lines(image, x_cuts, horizontal=(), scale=1.0, vertical=()):
    """Đọc mọi dòng chữ trong bảng tiếng Việt.

    Every text line of a Vietnamese table in table pixels; None otherwise. A body line running over a
    column boundary is cut there. A header line is cut only at a vertical rule drawn at its height: "Mã dịch vụ"
    and "Tên dịch vụ" are one detected line with a rule between them, while "Hao phí" spans two columns and
    has none under it."""
    from . import ocr_service

    if len(x_cuts) < 2:
        return None
    source = (
        image
        if scale == 1
        else image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))))
    )

    near = 0.02 * (x_cuts[-1] - x_cuts[0])

    def split(boxes):
        full = [[value / scale for value in box] for box in boxes]
        body = body_bands([dict(bbox=box) for box in full], x_cuts, horizontal, 0, image.height)
        pieces = []
        for box, original in zip(boxes, full):
            middle = (original[1] + original[3]) / 2
            if any(a <= middle < b for a, b in body):
                pieces.extend(split_at_columns([box], [cut * scale for cut in x_cuts]))
            else:
                # A rule, not a glyph stroke: it runs through the whole line, at least twice its height,
                # beside a column boundary. Strokes of letters passed the looser test and cut headers to slivers.
                height = original[3] - original[1]
                ruled = sorted(
                    {
                        rule[0] * scale
                        for rule in vertical
                        if rule[1] <= original[1]
                        and rule[3] >= original[3]
                        and rule[3] - rule[1] >= 2 * height
                        and any(abs(rule[0] - cut) <= near for cut in x_cuts[1:-1])
                    }
                )
                pieces.extend(split_at_columns([box], [float("-inf"), *ruled, float("inf")]))
        return pieces

    try:
        lines = ocr_service.read_lines(source, split=split)
    except ImportError:
        return None
    if not lines or ocr_service.language(" ".join(line["text"] for line in lines)) not in (
        None,
        "vi",
    ):
        return None
    for line in lines:
        line["bbox"] = [value / scale for value in line["bbox"]]
    return lines


# Được gọi bởi: rescue_table_lines, read_table_lines
def _read_line_boxes(image, predictor, boxes, deadline):
    """Cho Surya đọc từng khung dòng.

    Surya block-prompt reading of each box (4 px margin, white border), in batches of 128."""
    from PIL import ImageOps  # lazy: GPU-side imaging
    from surya.inference.schema import BatchInputItem  # lazy: GPU library

    batch = []
    for x0, y0, x1, y1 in boxes:
        crop = image.crop(
            (
                max(0, math.floor(x0) - 4),
                max(0, math.floor(y0) - 4),
                min(image.width, math.ceil(x1) + 4),
                min(image.height, math.ceil(y1) + 4),
            )
        ).convert("RGB")
        crop = ImageOps.expand(crop, border=8, fill="white")
        batch.append(
            BatchInputItem(
                image=frame_text_crop(crop),
                prompt_type="block",
                max_tokens=block_token_cap(crop),
                metadata=dict(table_cell_ocr=True, table_cell_deadline=deadline),
            )
        )
    results = []
    for offset in range(0, len(batch), 128):
        results.extend(predictor.manager.generate(batch[offset : offset + 128]))
    return results


# Được gọi bởi: _rebuild_from_lines
def rescue_table_lines(image, predictor, lines):
    """Dòng VietOCR đọc không chắc thì cho Surya đọc lại.

    A line VietOCR doubted is read by Surya too; Surya's reading wins only when fastText calls it
    Vietnamese and VietOCR's not, the rule already used for table cells."""
    from . import ocr_service

    doubtful = [
        line
        for line in lines
        if line["probability"] < VIETOCR_DOUBT
        or ocr_service.language(line["text"]) not in (None, "vi")
    ]
    if not doubtful:
        return lines
    deadline = time.perf_counter() + max(120, 10 * len(doubtful))
    results = _read_line_boxes(image, predictor, [line["bbox"] for line in doubtful], deadline)
    for line, result in zip(doubtful, results):
        text = _html_text(result.raw or "").strip() if not result.error else ""
        if (
            text
            and "\n" not in text
            and ocr_service.language(text) == "vi"
            and ocr_service.language(line["text"]) != "vi"
        ):
            line.update(text=text, engine="surya")
    return lines


# Được gọi bởi: _rebuild_from_lines
def read_table_lines(image, predictor, boxes):
    """Cho Surya đọc mọi dòng chữ của bảng.

    Each line box read by Surya with the block prompt, in one batch; lines it cannot read are left out."""
    deadline = time.perf_counter() + max(240, 10 * len(boxes))
    results = _read_line_boxes(image, predictor, boxes, deadline)
    if len(results) != len(boxes):
        raise ValueError("Surya table line OCR count mismatch")
    lines = []
    for box, result in zip(boxes, results):
        text = " ".join(_html_text(result.raw or "").split()) if not result.error else ""
        if text:
            lines.append(dict(bbox=list(box), text=text, probability=1.0))
    return lines


# ========================================================================================
# BƯỚC 3b: chia hàng theo dòng chữ khi thiếu đường kẻ ngang
# ========================================================================================


# Được gọi bởi: body_bands, align_band
def _merged_column(lines, pitch, band, rows=None):
    """Cột này trong dải có phải một ô gộp không.

    One unbroken block of lines, or one line near the band's middle: a cell merged down the band.
    A column with a line for every name line (rows) is a column of values in a single-spaced table, not one
    merged cell."""
    if rows is not None and len(lines) >= rows:
        return False
    centers = sorted(_center(line["bbox"]) for line in lines)
    if len(centers) == 1:
        return abs(centers[0] - (band[0] + band[1]) / 2) <= (band[1] - band[0]) * 0.15
    return all(b - a <= pitch * 1.5 for a, b in zip(centers, centers[1:]))


# Được gọi bởi: body_bands, align_band
def _visual_lines(lines, pitch):
    """Gộp các khung cùng độ cao thành một dòng.

    Boxes of one column at one height are one visual line: justified text such as
    "Phôi   giấy   chứng   nhận," came back as three boxes, and counted as three name lines."""
    merged = []
    for line in sorted(lines, key=lambda l: _center(l["bbox"])):
        last = merged[-1] if merged else None
        if last and abs(_center(line["bbox"]) - _center(last["parts"][0]["bbox"])) < pitch * 0.5:
            last["parts"].append(line)
        else:
            merged.append(dict(parts=[line]))
    result = []
    for group in merged:
        parts = sorted(group["parts"], key=lambda l: l["bbox"][0])
        boxes = [p["bbox"] for p in parts]
        result.append(
            dict(
                parts[0],
                text=" ".join(p.get("text", "") for p in parts).strip(),
                bbox=[
                    min(b[0] for b in boxes),
                    min(b[1] for b in boxes),
                    max(b[2] for b in boxes),
                    max(b[3] for b in boxes),
                ],
            )
        )
    return result


# Được gọi bởi: table_line_boxes, vietocr_table_lines, _rebuild_from_lines
def body_bands(lines, x_cuts, horizontal, top, bottom):
    """Các dải thân bảng chứa nhiều hàng.

    Bands below the header whose lines hold several logical rows."""
    columns, pitch, chosen = len(x_cuts) - 1, _pitch(lines), []
    for band in text_bands(lines, x_cuts, horizontal, top, bottom)[1:]:
        inside = [l for l in lines if band[0] <= _center(l["bbox"]) < band[1]]
        per_column = [
            _visual_lines([l for l in inside if _column(l["bbox"], x_cuts) == c], pitch)
            for c in range(columns)
        ]
        name = max(range(columns), key=lambda c: len(per_column[c]))
        values = [
            c
            for c in range(columns)
            if c != name
            and per_column[c]
            and not _merged_column(per_column[c], pitch, band, len(per_column[name]))
        ]
        if len(per_column[name]) >= MIN_BODY_LINES and any(len(per_column[c]) >= 2 for c in values):
            chosen.append(band)
    return chosen


# Được gọi bởi: align_band
def _place_values(per_column, name, merged, tolerance):
    """Đặt giá trị vào hàng có tên ngang với nó.

    Anchor each value line to the name line level with it; values between two name lines join them."""
    columns = len(per_column)
    names = per_column[name]
    centers = [_center(l["bbox"]) for l in names]
    issues, joins, placed = [], set(), {}
    for c in range(columns):
        if c == name or c in merged:
            continue
        for line in per_column[c]:
            y = _center(line["bbox"])
            nearest = min(range(len(centers)), key=lambda i: abs(centers[i] - y))
            anchor = nearest
            if abs(centers[nearest] - y) > tolerance:
                upper = nearest if centers[nearest] < y else nearest - 1
                if (
                    0 <= upper < len(centers) - 1
                    and abs((centers[upper] + centers[upper + 1]) / 2 - y) <= tolerance
                ):
                    anchor = upper
                    joins.add(upper)
                else:
                    issues.append(
                        dict(
                            kind="value_beside_no_name_line",
                            text=line["text"],
                            y=round(y),
                            nearest=names[nearest]["text"],
                        )
                    )
            placed.setdefault(anchor, {}).setdefault(c, []).append(line)
    return issues, joins, placed


# Được gọi bởi: align_band
def _name_groups(names, x_cuts, name, placed, joins):
    """Gom các dòng tên thành từng hàng.

    Name lines grouped into rows; joins (extended here) are name lines continuing the one above."""
    centers = [_center(l["bbox"]) for l in names]
    gaps = [q - p for p, q in zip(centers, centers[1:])]
    usual = statistics.median(gaps) if gaps else 0
    # A name line with no value continues the line above when it sits closer than rows do, or when the line
    # above has no value either and runs to the column's edge: it wrapped for want of room. Page 21 spaces
    # "Vật liệu, nhiên liệu, dụng cụ / lao động" like separate rows. "Nhân công" follows a line with values
    # and stays a heading of its own.
    edge = x_cuts[name + 1] - FULL_LINE * (x_cuts[name + 1] - x_cuts[name])
    for index in range(1, len(names)):
        if index in placed or index - 1 in joins:
            continue
        if gaps[index - 1] < usual * WRAP_GAP or (
            index - 1 not in placed and names[index - 1]["bbox"][2] >= edge
        ):
            joins.add(index - 1)
    groups, current = [], [0]
    for index in range(1, len(names)):
        if index - 1 in joins:
            current.append(index)
        else:
            groups.append(current)
            current = [index]
    groups.append(current)
    return groups


# Được gọi bởi: _rebuilt_bands
def align_band(lines, x_cuts, band, pitch, *, ocr_engine="vietocr"):
    """Chia một dải thành các hàng thẳng nhau.

    Rows of one band: (rows of texts, cells numbered from 1 within the band, issues: values that fit no row or share one)."""
    a, b = band
    columns = len(x_cuts) - 1
    inside = [l for l in lines if a <= _center(l["bbox"]) < b]
    per_column = [
        _visual_lines([l for l in inside if _column(l["bbox"], x_cuts) == c], pitch)
        for c in range(columns)
    ]
    name = max(range(columns), key=lambda c: len(per_column[c]))
    names = per_column[name]
    centers = [_center(l["bbox"]) for l in names]
    tolerance = pitch * ALIGN
    merged = {
        c
        for c in range(columns)
        if c != name and per_column[c] and _merged_column(per_column[c], pitch, band, len(names))
    }
    issues, joins, placed = _place_values(per_column, name, merged, tolerance)
    groups = _name_groups(names, x_cuts, name, placed, joins)
    rows, cells = [], []
    for number, group in enumerate(groups):
        values = {}
        for index in group:
            for c, found in placed.get(index, {}).items():
                values.setdefault(c, []).extend(found)
        texts = [""] * columns
        texts[name] = " ".join(names[i]["text"] for i in group)
        for c, found in values.items():
            if len(found) > 1:
                issues.append(
                    dict(
                        kind="several_values_in_one_row",
                        text=" / ".join(l["text"] for l in found),
                        nearest=texts[name],
                    )
                )
            texts[c] = " / ".join(
                l["text"] for l in sorted(found, key=lambda l: _center(l["bbox"]))
            )
        top_y = a if number == 0 else (centers[groups[number - 1][-1]] + centers[group[0]]) / 2
        bottom_y = (
            b
            if number == len(groups) - 1
            else (centers[group[-1]] + centers[groups[number + 1][0]]) / 2
        )
        rows.append(texts)
        for column in range(columns):
            if column not in merged:
                cells.append(
                    dict(
                        row=len(rows),
                        column=column + 1,
                        rowspan=1,
                        colspan=1,
                        text=texts[column],
                        bbox=[x_cuts[column], top_y, x_cuts[column + 1], bottom_y],
                    )
                )
    for column in merged:
        text = " ".join(l["text"] for l in per_column[column])
        rows[0][column] = text
        cells.append(
            dict(
                row=1,
                column=column + 1,
                rowspan=len(rows),
                colspan=1,
                text=text,
                bbox=[x_cuts[column], a, x_cuts[column + 1], b],
            )
        )
    for cell in cells:
        cell.update(
            header=False,
            ocr_status="completed",
            ocr_engine=ocr_engine,
            row_origin="text_line_positions",
        )
    return rows, cells, issues


# Được gọi bởi: header_grid
def band_row(lines, x_cuts, band, *, ocr_engine="vietocr"):
    """Đọc cả dải như một hàng duy nhất.

    A band holding one logical row, such as a header, as one row: each column's lines in reading order.
    Used when the given grid cannot be kept because its rows cross the band's rules."""
    columns = len(x_cuts) - 1
    inside_band = [l for l in lines if band[0] <= _center(l["bbox"]) < band[1]]
    texts = [
        " ".join(
            l["text"]
            for l in sorted(
                (l for l in inside_band if _column(l["bbox"], x_cuts) == c),
                key=lambda l: (round(_center(l["bbox"])), l["bbox"][0]),
            )
        )
        for c in range(columns)
    ]
    cells = [
        dict(
            row=1,
            column=c + 1,
            rowspan=1,
            colspan=1,
            text=texts[c],
            bbox=[x_cuts[c], band[0], x_cuts[c + 1], band[1]],
            header=False,
            ocr_status="completed",
            ocr_engine=ocr_engine,
            row_origin="text_line_positions",
        )
        for c in range(columns)
    ]
    return [texts], cells, []


# Được gọi bởi: header_grid
def _header_edges(x_cuts, band, segments, slack):
    """Các ranh giới hàng bên trong phần tiêu đề bảng.

    Per column, the y of short rules splitting the band; and the band's row edges, near ones merged."""
    a, b = band
    columns = len(x_cuts) - 1
    width = lambda c: x_cuts[c + 1] - x_cuts[c]
    splits = [
        sorted(
            {
                round(s[1])
                for s in segments
                if a + slack < s[1] < b - slack
                and s[0] <= x_cuts[c] + 0.1 * width(c)
                and s[2] >= x_cuts[c + 1] - 0.1 * width(c)
            }
        )
        for c in range(columns)
    ]
    edges = sorted({a, b, *(y for column in splits for y in column)})
    merged_edges = []
    for y in edges:
        if merged_edges and y - merged_edges[-1] <= slack:
            continue
        merged_edges.append(y)
    if merged_edges[-1] != b:
        merged_edges[-1] = b
    return splits, merged_edges


# Được gọi bởi: _rebuilt_bands
def header_grid(lines, x_cuts, band, segments, vertical, slack=4, *, ocr_engine="vietocr"):
    """Dựng các ô của tiêu đề bảng theo đường kẻ.

    A header band as cells drawn by its own rules, for a table whose given grid could not be kept.
    A short horizontal rule splits only the columns it runs under ("Hao phí" over "Hao phí kiểm định" and
    "Hao phí cấp GCN"); two neighbouring cells merge where no vertical rule runs the height between them, so
    "Hao phí" spans two columns and "Mã dịch vụ" two rows. Falls back to one row when no rule splits the band."""
    a, b = band
    columns = len(x_cuts) - 1
    splits, merged_edges = _header_edges(x_cuts, band, segments, slack)
    if len(merged_edges) <= 2:
        return band_row(lines, x_cuts, band, ocr_engine=ocr_engine)
    snap = lambda y: min(range(len(merged_edges)), key=lambda i: abs(merged_edges[i] - y))
    # Each column's own pieces as (first row, last row) over the band's row edges.
    pieces = []
    for c in range(columns):
        own = [0, *sorted({snap(y) for y in splits[c]}), len(merged_edges) - 1]
        pieces.append([(top, bottom - 1) for top, bottom in zip(own, own[1:]) if bottom > top])

    def ruled(cut, top, bottom):
        y0, y1 = merged_edges[top] + slack, merged_edges[bottom + 1] - slack
        if any(
            abs(rule[0] - x_cuts[cut]) <= 0.02 * (x_cuts[-1] - x_cuts[0])
            and rule[1] <= y0
            and rule[3] >= y1
            for rule in vertical
        ):
            return True
        # Without a rule (a borderless table), names standing apart on each side of the cut with none running
        # across it are separate cells: "Source" | "Format". A name running across ("Feedback") spans both.
        level = [l for l in lines if y0 - slack <= _center(l["bbox"]) < y1 + slack]
        x = x_cuts[cut]
        return (
            not any(l["bbox"][0] < x < l["bbox"][2] for l in level)
            and any(x_cuts[cut - 1] < l["bbox"][2] <= x for l in level)
            and any(x <= l["bbox"][0] < x_cuts[cut + 1] for l in level)
        )

    cells, taken = [], set()
    for c in range(columns):
        for top, bottom in pieces[c]:
            if (top, c) in taken:
                continue
            span = 1
            while (
                c + span < columns
                and (top, bottom) in pieces[c + span]
                and not ruled(c + span, top, bottom)
            ):
                span += 1
            box = [x_cuts[c], merged_edges[top], x_cuts[c + span], merged_edges[bottom + 1]]
            text = " ".join(
                l["text"]
                for l in sorted(
                    (
                        l
                        for l in lines
                        if box[0] <= (l["bbox"][0] + l["bbox"][2]) / 2 < box[2]
                        and box[1] <= _center(l["bbox"]) < box[3]
                    ),
                    key=lambda l: (round(_center(l["bbox"])), l["bbox"][0]),
                )
            )
            cells.append(
                dict(
                    row=top + 1,
                    column=c + 1,
                    rowspan=bottom - top + 1,
                    colspan=span,
                    text=text,
                    bbox=box,
                    header=True,
                    ocr_status="completed",
                    ocr_engine=ocr_engine,
                    row_origin="text_line_positions",
                )
            )
            taken.update((r, c + k) for r in range(top, bottom + 1) for k in range(span))
    rows = [[""] * columns for _ in range(len(merged_edges) - 1)]
    for cell in cells:
        rows[cell["row"] - 1][cell["column"] - 1] = cell["text"]
    return rows, cells, []


# Được gọi bởi: _recognize_physical_table
def assemble(grid_cells, chosen, aligned, columns):
    """Ghép phần lưới giữ lại với các hàng vừa dựng.

    Grid cells outside the rebuilt bands plus the rebuilt rows, renumbered top to bottom.
    grid_cells: cells of the given grid lying outside every chosen band. aligned: align_band output per band."""
    pieces = []
    for original in sorted({c["row"] for c in grid_cells}):
        tops = [c["bbox"][1] for c in grid_cells if c["row"] == original]
        pieces.append((min(tops), "grid", original))
    for band, result in zip(chosen, aligned):
        pieces.append((band[0], "band", result))
    pieces.sort(key=lambda piece: piece[0])
    rows, cells, renumber = [], [], {}
    for _, kind, value in pieces:
        if kind == "grid":
            rows.append([""] * columns)
            renumber[value] = len(rows)
        else:
            offset = len(rows)
            rows.extend(list(row) for row in value[0])
            cells.extend(dict(cell, row=cell["row"] + offset) for cell in value[1])
    for cell in grid_cells:
        cells.append(dict(cell, row=renumber[cell["row"]]))
    for cell in cells:
        rows[cell["row"] - 1][cell["column"] - 1] = cell["text"]
    cells.sort(key=lambda c: (c["row"], c["column"]))
    return rows, cells


# Được gọi bởi: _rebuild_from_lines
def _rebuilt_bands(image, grid, rules, lines, chosen, slack, pitch, engine):
    """Dựng lại từng dải của bảng từ các dòng chữ.

    Text bands inside the table frame, each aligned (body) or read as header, from the given lines."""
    frame = (grid["y_cuts"][0] - slack, grid["y_cuts"][-1] + slack)
    everything = [
        band
        for band in text_bands(lines, grid["x_cuts"], rules["horizontal"], 0, image.height)
        if frame[0] <= (band[0] + band[1]) / 2 <= frame[1]
    ]
    return (
        everything,
        [
            align_band(lines, grid["x_cuts"], band, pitch, ocr_engine=engine)
            if band in chosen
            else header_grid(
                lines,
                grid["x_cuts"],
                band,
                rules.get("horizontal_segments", ()),
                rules.get("vertical", ()),
                ocr_engine=engine,
            )
            for band in everything
        ],
    )


# Được gọi bởi: _recognize_physical_table
def _rebuild_from_lines(image, predictor, grid, rules, vietocr_scale):
    """Dựng lại hàng của bảng dựa trên dòng chữ thay vì đường kẻ.

    Rebuild rows from text lines (VietOCR, else Surya) when a body band is found; empties grid cells then."""
    rebuilt = None
    body = []
    rebuilt_engine = "vietocr"
    boxes = None
    lines = vietocr_table_lines(
        image, grid["x_cuts"], rules.get("horizontal", ()), vietocr_scale, rules.get("vertical", ())
    )
    if lines:
        chosen = body_bands(lines, grid["x_cuts"], rules["horizontal"], 0, image.height)
        slack = _pitch(lines) * 0.5
        if chosen:
            lines = rescue_table_lines(image, predictor, lines)
            pitch = _pitch(lines)
            body = chosen
            rebuilt = _rebuilt_bands(
                image, grid, rules, lines, chosen, slack, pitch, "vietocr"
            )
            grid["cells"] = []
    else:
        boxes = table_line_boxes(
            image, grid["x_cuts"], rules.get("horizontal", ()), rules.get("vertical", ())
        )
        if boxes:
            if body_bands(
                [dict(bbox=box) for box in boxes],
                grid["x_cuts"],
                rules["horizontal"],
                0,
                image.height,
            ):
                surya_lines = read_table_lines(image, predictor, boxes)
                chosen = (
                    body_bands(surya_lines, grid["x_cuts"], rules["horizontal"], 0, image.height)
                    if surya_lines
                    else []
                )
                body = chosen
                if chosen:
                    rebuilt_engine = "surya_text_lines"
                    pitch = _pitch(surya_lines)
                    slack = pitch * 0.5
                    rebuilt = _rebuilt_bands(
                        image, grid, rules, surya_lines, chosen, slack, pitch, rebuilt_engine
                    )
                    grid["cells"] = []
    return rebuilt, body, rebuilt_engine, boxes


# ========================================================================================
# BƯỚC 4: đọc chữ trong từng ô
# ========================================================================================


# A crop holds about one character per 1,250 square pixels (12 pt text at 300 dpi). One token per 150
# leaves eight times that, so real text is never cut; a 193x92 table cell that ran to 2,048 tokens in 37 s
# and was then retried at 4,096 stops near 128 instead.


# Được gọi bởi: _cell_crops, _reread_empty_cell, _mark_image_cells
def table_crop_has_text(ink):
    """Vùng này có chữ thật không, hay chỉ là đường kẻ.

    Ignore long separators; preserve short isolated glyphs such as I/1."""
    import numpy as np

    if not ink.size:
        return False
    height, width = ink.shape
    clean = ink.copy()
    horizontal = (
        (np.count_nonzero(ink, axis=1) >= width * 0.85)
        & np.any(ink[:, :2], axis=1)
        & np.any(ink[:, -2:], axis=1)
    )
    vertical = (
        (np.count_nonzero(ink, axis=0) >= height * 0.85)
        & np.any(ink[:2, :], axis=0)
        & np.any(ink[-2:, :], axis=0)
    )
    clean[horizontal, :] = 0
    clean[:, vertical] = 0
    return np.count_nonzero(clean[2:-2, 2:-2] if min(clean.shape) > 4 else clean) > 2


# Được gọi bởi: read_physical_cells, table_structure_warnings, _recognize_physical_table
def normalize_table_ocr_comparison(text):
    """Chuẩn hoá chữ để so hai kết quả đọc, không sửa chữ gốc.

    Compare equivalent OCR markup without changing extracted text."""
    import unicodedata

    if "\\" in text:
        from latex2mathml.symbols_parser import convert_symbol

        # A TeX command followed by _4 or _{4} renders a subscript. Preserve
        # the characters while discarding only this markup for comparison.
        text = re.sub(r"(\\[A-Za-z]+)_\s*\{([^{}]*)\}", r"\1\2", text)
        text = re.sub(r"(\\[A-Za-z]+)_([0-9])", r"\1\2", text)

        def symbol(match):
            code = convert_symbol(match[0])
            try:
                return chr(int(code, 16)) if code else match[0]
            except ValueError:
                return match[0]

        text = re.sub(r"\\[A-Za-z]+", symbol, text)
    text = re.sub(r"\\(?:mathrm|textrm|text|mathbf|mathsf)\s*\{([^{}]*)\}", r"\1", text)
    text = re.sub(r"\^\s*\{([^{}]*)\}", r"\1", text)
    text = re.sub(r"\^([\u2218\d])", r"\1", text)
    text = unicodedata.normalize("NFKC", text).translate(
        str.maketrans(
            {
                "\u2022": "",
                "\u00ae": "",
                "\u2122": "",
                "*": "",
                "\u2212": "-",
                "\u2013": "-",
                "\u2014": "-",
                "\u00b0": "\u2218",
                "\u00d7": "x",
                "\u00d8": "\u03c6",
                "\u2300": "\u03c6",
                "\u2205": "\u03c6",
            }
        )
    )
    # OCR can insert an apostrophe between a label and its numeric footnote.
    # This affects comparison only; keep apostrophes inside words and numbers.
    text = re.sub(r"(?<=[^\W\d_])['\u2019](?=\d)", "", text)
    return "".join(text.split()).casefold()


# Được gọi bởi: _read_vietnamese_cells
def vietocr_table_cells(image, cell_boxes, scale=1.0):
    """Đọc mọi ô của bảng tiếng Việt trong một lượt VietOCR.

    All cells of a Vietnamese table in one line detection and one VietOCR batch, as body text is read.
    One Surya generation per cell took about 97 s for a page of 80 cells and wrote Vietnamese without its
    accents (Giảy, tò, bö). Lines are read whole, so a merged cell sliced into rows is not read as slivers.
    scale brings a 300 dpi crop to 150 dpi, where VietOCR stopped inventing words at line ends.
    Returns {} when the table is not Vietnamese, so Surya reads it cell by cell as before."""
    from . import ocr_service

    if not cell_boxes:
        return {}
    source = (
        image
        if scale == 1
        else image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))))
    )
    order = list(cell_boxes)
    try:
        read = ocr_service.read_blocks(
            source,
            [[value * scale for value in cell_boxes[index]] for index in order],
            confidence=True,
            split_lines=True,
        )
    except ImportError:
        # A runtime without VietOCR keeps reading tables cell by cell with Surya.
        return {}
    if ocr_service.language(" ".join(text for text, _ in read)) not in (None, "vi"):
        return {}
    return dict(zip(order, read))


# Được gọi bởi: _cell_crops, _reread_empty_cell
def _cell_lines(box, boxes):
    """Các dòng chữ nằm trong một ô.

    Detected text lines inside a cell box, clipped to it; None when no line detection ran."""
    if not boxes:
        return None
    return [
        (max(box[0], x0), max(box[1], y0), min(box[2], x1), min(box[3], y1))
        for x0, y0, x1, y1 in boxes
        if box[0] <= (x0 + x1) / 2 <= box[2] and box[1] <= (y0 + y1) / 2 <= box[3]
    ]


# Được gọi bởi: _recheck_empty_cell
def _table_frame(crop, *, rescue=False):
    """Đặt ảnh ô lên khung để đọc chữ; lượt đọc lại thì phóng to ảnh nhỏ."""
    from PIL import Image  # lazy: GPU-side imaging

    if rescue:
        scale = min(3, max(1, 128 / crop.height), 2048 / crop.width)
        if scale > 1:
            crop = crop.resize(
                (round(crop.width * scale), round(crop.height * scale)),
                Image.Resampling.LANCZOS,
            )
    return frame_text_crop(crop, rescue=rescue)


# Được gọi bởi: read_physical_cells
def _cell_crops(image, cells, rules, boxes, force_cell_ocr):
    """Vùng ảnh của các ô có thể có chữ.

    Pixel box per cell that may hold text; the others get their empty status here."""
    import numpy as np

    cell_boxes = {}
    occupied = {}
    for index, cell in enumerate(cells):
        a, b, c, d = cell["bbox"]
        if a >= c or b >= d:
            raise ValueError("Physical cell has invalid bounds")
        box = (
            max(0, math.floor(a)),
            max(0, math.floor(b)),
            min(image.width, math.ceil(c)),
            min(image.height, math.ceil(d)),
        )
        if box[0] >= box[2] or box[1] >= box[3]:
            raise ValueError("Physical cell has invalid bounds")
        cell.update(text="", header=False, ocr_status="empty_source_crop")
        ink = rules["ink"][box[1] : box[3], box[0] : box[2]].copy()
        margin = max(2, round(min(image.width, image.height) * 0.004)) + 3
        interior = ink[margin:-margin, margin:-margin] if min(ink.shape) > 2 * margin else ink
        if np.count_nonzero(interior) <= 2:
            continue
        if (force_cell_ocr or np.count_nonzero(ink) < 0.3 * ink.size) and not table_crop_has_text(
            ink
        ):
            cell["ocr_status"] = "empty_separator_only_crop"
            continue
        if _cell_lines(box, boxes) == []:
            cell["ocr_status"] = "empty_no_text_line"
            continue
        occupied[index] = cell
        cell_boxes[index] = box
    return occupied, cell_boxes


# Được gọi bởi: _reread_empty_cell
def _recheck_empty_cell(image, predictor, box, lines, deadline):
    """Đọc lại ô trống một lần nữa cho chắc.

    Second Surya read of an unread cell, tight around its text lines; None when that read fails."""
    from PIL import ImageOps  # lazy: GPU-side imaging

    text_box = (
        (
            max(box[0], math.floor(min(l[0] for l in lines)) - 4),
            max(box[1], math.floor(min(l[1] for l in lines)) - 4),
            min(box[2], math.ceil(max(l[2] for l in lines)) + 4),
            min(box[3], math.ceil(max(l[3] for l in lines)) + 4),
        )
        if lines
        else box
    )
    crop = ImageOps.expand(image.crop(text_box).convert("RGB"), border=8, fill="white")
    framed = frame_text_crop(crop, rescue=True) if lines else _table_frame(crop, rescue=True)
    check = predictor.manager.generate([_cell_request(framed, deadline)])
    return _html_text(check[0].raw or "") if len(check) == 1 and not check[0].error else None


# Được gọi bởi: _recheck_empty_cell, read_physical_cells
def _cell_request(image, deadline, **metadata):
    """Yêu cầu Surya đọc chữ trong ảnh một ô."""
    from surya.inference.schema import BatchInputItem  # lazy: GPU library

    return BatchInputItem(
        image=image,
        prompt_type="block",
        max_tokens=1024,
        metadata=dict(**metadata, table_cell_ocr=True, table_cell_deadline=deadline),
    )


# Được gọi bởi: read_physical_cells
def _read_vietnamese_cells(image, cell_boxes, scale):
    """Đọc các ô bằng VietOCR; trả về (ô đọc chắc chắn, ô còn ngờ cần Surya đọc lại), đều là số thứ tự ô → chữ."""
    from . import ocr_service

    sure, doubtful = {}, {}
    for index, (text, probability) in vietocr_table_cells(image, cell_boxes, scale).items():
        if not text.strip():
            continue
        confident = probability >= VIETOCR_DOUBT and ocr_service.language(text) in (None, "vi")
        (sure if confident else doubtful)[index] = text
    return sure, doubtful


# Được gọi bởi: read_physical_cells
def _prefer_vietocr(vietocr_text, result, text):
    """Giữ chữ VietOCR khi Surya lỗi, không thấy chữ, hoặc không rõ hơn về tiếng Việt."""
    from . import ocr_service

    if not vietocr_text:
        return False
    if result.error or not text.strip():
        return True
    return ocr_service.language(text) != "vi" or ocr_service.language(vietocr_text) == "vi"


# Được gọi bởi: read_physical_cells
def _reread_empty_cell(image, predictor, box, rules, boxes, deadline):
    """Đọc lại ô Surya không thấy chữ; trả về (chữ, trạng thái) để biết ô trống thật hay chưa đọc được."""
    lines = _cell_lines(box, boxes)
    has_text = (
        bool(lines)
        if lines is not None
        else table_crop_has_text(rules["ink"][box[1] : box[3], box[0] : box[2]])
    )
    text = _recheck_empty_cell(image, predictor, box, lines, deadline)
    if text is None:
        return "", "ocr_failed"
    if text.strip():
        return text, "completed"
    return "", "unverified" if has_text else "confirmed_empty_crop"


# Được gọi bởi: _recognize_physical_table
def read_physical_cells(
    image,
    predictor,
    cells,
    rules,
    boxes,
    *,
    force_cell_ocr=False,
    vietocr_scale=1.0,
    header_roles=None,
    use_vietocr=True,
):
    """Đọc chữ từng ô bằng VietOCR hoặc Surya.

    Read cells of a known grid with VietOCR (Vietnamese) or Surya block prompt + detect-then-assign gating."""
    from PIL import ImageOps  # lazy: GPU-side imaging

    header_roles = header_roles or {}

    def write(cell, text, **engine):
        """Ghi chữ đọc được vào ô; ô có phải tiêu đề không thì theo bảng gốc."""
        roles = header_roles.get(normalize_table_ocr_comparison(text), set())
        cell.update(text=text, ocr_status="completed", **engine, header=roles == {True})

    deadline = time.perf_counter() + max(240, 30 * len(cells))
    occupied, cell_boxes = _cell_crops(image, cells, rules, boxes, force_cell_ocr)
    sure, doubtful = {}, {}
    if use_vietocr and cell_boxes:
        sure, doubtful = _read_vietnamese_cells(image, cell_boxes, vietocr_scale)
    for index, text in sure.items():
        write(occupied.pop(index), text, ocr_engine="vietocr")

    batch = []
    for index in occupied:
        crop = ImageOps.expand(image.crop(cell_boxes[index]).convert("RGB"), border=8, fill="white")
        batch.append(_cell_request(frame_text_crop(crop), deadline, block_idx=index))
    results = []
    for offset in range(0, len(batch), 128):
        results.extend(predictor.manager.generate(batch[offset : offset + 128]))
    if len(results) != len(occupied):
        raise ValueError("Surya physical-cell OCR count mismatch")
    for (index, cell), result in zip(occupied.items(), results):
        text = _html_text(result.raw or "")
        if _prefer_vietocr(doubtful.get(index, ""), result, text):
            write(cell, doubtful[index], ocr_engine="vietocr")
            continue
        status = "completed"
        if result.error or not text.strip():
            text, status = _reread_empty_cell(
                image, predictor, cell_boxes[index], rules, boxes, deadline
            )
        if status == "completed":
            write(cell, text)
        else:
            cell.update(text="", ocr_status=status)


TABLE_IMAGE_CELL = "[image]"


# Được gọi bởi: _recognize_physical_table
def _mark_image_cells(cells, rows, body, rules):
    """Đánh dấu ô chứa hình.

    A body cell with no text but ink inside is a picture: mark it as an image cell."""
    for cell in cells:
        x0, y0, x1, y1 = cell["bbox"]
        if (
            cell["text"].strip()
            or cell.get("rowspan", 1) > 1
            or cell.get("colspan", 1) > 1
            or not any(a <= (y0 + y1) / 2 < b for a, b in body)
        ):
            continue
        inset = (y1 - y0) * 0.2
        if table_crop_has_text(
            rules["ink"][
                math.ceil(y0 + inset) : math.floor(y1 - inset), math.ceil(x0) : math.floor(x1)
            ]
        ):
            cell.update(text=TABLE_IMAGE_CELL, content="image")
            rows[cell["row"] - 1][cell["column"] - 1] = TABLE_IMAGE_CELL


# ========================================================================================
# CẢ LUỒNG: đọc một bảng
# ========================================================================================


TABLE_CELL_POLICY = "physical-cell-surya-ocr-v22-model-spans+text-line-rows"


# Được gọi bởi: chưa có chỗ nào trong hệ thống, chỉ có test dùng
def table_structure_warnings(cells, source_cells, reconstructed_columns):
    """Cảnh báo khi số cột không khớp với chữ gốc.

    Expose conflicting source columns without changing the model output."""
    normalize = normalize_table_ocr_comparison
    source_columns = max(
        (c.get("column", 0) + c.get("colspan", 1) - 1 for c in source_cells), default=0
    )
    warnings = []
    if source_columns and source_columns != reconstructed_columns:
        warnings.append("source_column_count_differs_from_reconstructed_grid")
    quotes = [(c.get("row"), c.get("column"), normalize(c.get("text", ""))) for c in source_cells]
    for cell in cells:
        value = normalize(cell.get("text", ""))
        matches = []
        for row, column, quote in quotes:
            if not quote:
                continue
            start = value.find(quote)
            if start >= 0:
                matches.append((row, column, start, start + len(quote)))
        if any(
            a[0] == b[0] and a[1] != b[1] and (a[3] <= b[2] or b[3] <= a[2])
            for i, a in enumerate(matches)
            for b in matches[i + 1 :]
        ):
            warnings.append("multiple_source_columns_combined_in_single_cell")
            break
    return warnings


# Được gọi bởi: recognize_physical_table
def _recognize_physical_table(
    image,
    predictor,
    source_cells=(),
    *,
    column_predictor=None,
    force_cell_ocr=False,
    vietocr_scale=1.0,
):
    """Các bước đọc bảng: tìm đường kẻ, dựng lưới, đọc ô.

    Read the physical cells using VietOCR (Vietnamese tables) or Surya detect-then-assign cell OCR."""
    prediction = column_predictor(image) if column_predictor else infer_table_structure(image)
    columns = prediction["columns"] if isinstance(prediction, dict) else prediction
    spans = prediction.get("spans", []) if isinstance(prediction, dict) else []
    rules = table_rule_observations(image, columns)
    if not columns:
        raise ValueError("Table model did not confirm column boundaries")
    if isinstance(prediction, dict):
        grid = corroborated_table_grid(image, rules, prediction, source_cells)
        # [TRÍCH XUẤT HỢP ĐỒNG 48] DỰNG LƯỚI Ô từ đường kẻ và các cột vừa tìm
    else:
        grid = physical_table_grid(
            image.width, image.height, rules["horizontal"], rules["vertical"], columns, spans
        )
    normalized = normalize_table_ocr_comparison
    header_roles = {}
    source_columns = max(
        (c.get("column", 0) + c.get("colspan", 1) - 1 for c in source_cells), default=0
    )
    for cell in source_cells:
        if cell.get("text", "").strip() and type(cell.get("header")) is bool:
            header_roles.setdefault(normalized(cell["text"]), set()).add(cell["header"])
    rebuilt, body, rebuilt_engine, boxes = _rebuild_from_lines(
    # [TRÍCH XUẤT HỢP ĐỒNG 49] chia lại hàng theo dòng chữ, nếu đường kẻ không tách đủ hàng
        image, predictor, grid, rules, vietocr_scale
    )
    read_physical_cells(
    # [TRÍCH XUẤT HỢP ĐỒNG 50] ĐỌC CHỮ TỪNG Ô (VietOCR, ô không chắc thì Surya). Xong thì quay lại process_page (layout_service.py)
        image,
        predictor,
        grid["cells"],
        rules,
        boxes,
        force_cell_ocr=force_cell_ocr,
        vietocr_scale=vietocr_scale,
        header_roles=header_roles,
    )
    structure_warnings = []
    alignment_issues = []
    if rebuilt:
        chosen, aligned = rebuilt
        rows, grid["cells"] = assemble(grid["cells"], chosen, aligned, grid["columns"])
        grid.update(
            rows=len(rows),
            row_origin="text_line_positions",
            y_cuts=sorted(
                {c["bbox"][1] for c in grid["cells"]} | {max(c["bbox"][3] for c in grid["cells"])}
            ),
        )
        _mark_image_cells(grid["cells"], rows, body, rules)
        alignment_issues = [issue for _, _, issues in aligned for issue in issues]
        if alignment_issues:
            structure_warnings.append(WARNING)
    else:
        grid["cells"].sort(key=lambda c: (c["row"], c["column"]))
        rows = [[""] * grid["columns"] for _ in range(grid["rows"])]
        for cell in grid["cells"]:
            rows[cell["row"] - 1][cell["column"] - 1] = cell["text"]
    if any(c.get("ocr_status") in {"ocr_failed", "unverified"} for c in grid["cells"]):
        structure_warnings.append("cell_ocr_incomplete_or_unverified")
    return dict(
        table_rows=rows,
        table_cells=grid["cells"],
        table_structure_status="cell_aware",
        table_image_cells=sum(c.get("content") == "image" for c in grid["cells"]),
        table_header_origin="surya_cell_source_headers_unreviewed",
        table_structure_policy=TABLE_CELL_POLICY,
        table_structure_review=dict(
            policy=TABLE_CELL_POLICY,
            row_origin=grid.get("row_origin", "visible_rules"),
            column_origin=grid["column_origin"],
            rows=grid["rows"],
            columns=grid["columns"],
            x_cuts=grid["x_cuts"],
            y_cuts=grid["y_cuts"],
            bbox_scope="table_crop_pixels",
            image_size=list(image.size),
            ocr_provider="surya-ocr-v2",
            line_breaks_create_rows=False,
            source_column_count=source_columns,
            structure_warnings=structure_warnings,
            row_alignment_issues=alignment_issues[:20],
            text_source=rebuilt_engine if rebuilt else "surya_table_cell_ocr",
        ),
    )


# Được gọi bởi: inference_service.read_table
def recognize_physical_table(
    image, predictor, source_cells=(), *, column_predictor=None, vietocr_scale=1.0
):
    """Đọc bảng theo đường kẻ; không được thì thử lưới của Surya."""
    if column_predictor is not None:
        return _recognize_physical_table(
            image,
            predictor,
            source_cells,
            column_predictor=column_predictor,
            vietocr_scale=vietocr_scale,
        )
    prediction = infer_table_structure(image)
    # [TRÍCH XUẤT HỢP ĐỒNG 46] TÌM CỘT và ô gộp của bảng (Table Transformer)
    try:
        return _recognize_physical_table(
        # [TRÍCH XUẤT HỢP ĐỒNG 47] dựng lưới rồi đọc từng ô
            image,
            predictor,
            source_cells,
            column_predictor=lambda im: prediction,
            vietocr_scale=vietocr_scale,
        )
    except ValueError as initial:
        recovered = native_table_structure(image, predictor, prediction, source_cells)
        try:
            result = _recognize_physical_table(
                image,
                predictor,
                source_cells,
                column_predictor=lambda im: recovered,
                force_cell_ocr=True,
                vietocr_scale=vietocr_scale,
            )
        except ValueError as error:
            raise ValueError(f"{error}; initial grid: {initial}") from error
        result["table_structure_review"].update(
            recovery="surya_table_rec", initial_grid_reason=str(initial)
        )
        return result
