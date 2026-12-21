"""Việc của máy GPU: chờ lượt dùng GPU, nạp mô hình rồi chạy. API nằm ở views/inference_views.py."""

import base64
import importlib.util
import io
import json
import os
import threading
from contextlib import nullcontext
from pathlib import Path

from PIL import Image

from ai.ai_extract.services import gliner_entity_service, ocr_service, surya_inference_service
from ai.ai_extract.services.inference_runtime_service import (
    TextModelRuntime,
    gpu_stage,
    model_inputs,
    rerank_pairs,
    run_batches,
)

EMBED_MODEL = "BAAI/bge-m3"
RERANK_MODEL = "BAAI/bge-reranker-v2-m3"

# Mô hình đã nạp, dùng chung cho mọi yêu cầu.
text_models = TextModelRuntime()  # BGE-M3 và reranker trên GPU
query_models = TextModelRuntime(device="cpu")  # bản BGE-M3 trên CPU, chỉ cho câu hỏi
query_lock = threading.Lock()
surya_models = {}
tokenizers = {}
tokenizer_lock = threading.Lock()


# ========================================================================================
# LƯỢT DÙNG GPU
# ========================================================================================


# Được gọi bởi: các API GLiNER2 trong inference_views, embed, rerank
def on_gpu(call, *args, autocast=False, **kwargs):
    """Chờ tới lượt dùng GPU, giải phóng Surya rồi chạy mô hình."""
    import torch  # nặng, chỉ nạp khi cần

    cast = torch.autocast("cuda", dtype=torch.float16) if autocast else nullcontext()
    with gpu_stage(), torch.inference_mode(), cast:
        surya_inference_service.release_surya_backend()
        return call(*args, **kwargs)
        # call là hàm được đưa vào, ví dụ infer_entities; xem chỗ gọi on_gpu trong inference_views.py


# Được gọi bởi: read_page, read_table_cells
def with_surya(read, image, *args, **kwargs):
    """Chờ tới lượt dùng GPU, cất các mô hình văn bản, nạp Surya rồi gọi read(image, surya, ...)."""
    with gpu_stage():
        gliner_entity_service.unload()
        text_models.park()
        if "surya" not in surya_models:
            surya_models["surya"] = surya_inference_service.create_surya_predictor()
        return read(image, surya_models["surya"], *args, **kwargs)
        # read là hàm được đưa vào: surya_page (khi đọc trang) hoặc read_table (khi đọc bảng)


# Được gọi bởi: inference_app.lifespan (khi không ai dùng GPU một lúc)
def release_idle_models():
    """Bỏ mọi mô hình khỏi GPU; một bước lỗi thì các bước sau vẫn chạy."""
    try:
        surya_inference_service.release_surya_backend()
    finally:
        try:
            gliner_entity_service.unload()
            ocr_service.unload()
        finally:
            text_models.unload_all()


# Được gọi bởi: inference_views.health
def health():
    """Máy GPU đang giữ mô hình nào và đã cài đủ thư viện chưa."""
    return {
        "model_family": "contract-a3",
        "loaded": list(surya_models) + list(text_models.models),
        "text_runtime": text_models.health(),
        "dependencies": {
            name: importlib.util.find_spec(name) is not None
            for name in ("torch", "transformers", "surya")
        },
    }


# ========================================================================================
# TÌM KIẾM: đếm token, tạo vector, xếp hạng
# ========================================================================================


# Được gọi bởi: inference_views.tokenize
def count_tokens(model, messages, options):
    """Đếm số token của một yêu cầu gửi Qwen, dùng đúng bộ tách từ của mô hình đó."""
    from transformers import AutoTokenizer  # nạp chậm, chỉ nạp khi cần

    folder = tokenizer_folder(model)
    manifest = json.loads((folder / "tokenizer-manifest.json").read_text(encoding="utf-8"))
    if model != manifest["model"]:
        raise ValueError("Tokenizer model mismatch")
    with tokenizer_lock:
        if model not in tokenizers:
            tokenizers[model] = AutoTokenizer.from_pretrained(folder, local_files_only=True)
        ids = tokenizers[model].apply_chat_template(
            messages, tokenize=True, add_generation_prompt=True, return_dict=False, **options
        )
    return {"model": manifest["model"], "revision": manifest["revision"], "count": len(ids)}


# Được gọi bởi: count_tokens
def tokenizer_folder(model):
    """Folder bộ tách từ của mô hình; không có thì dùng folder chung QWEN_TOKENIZER_PATH."""
    folder = Path("runtime/models/tokenizers") / model.replace("/", "--")
    if model and ".." not in model and (folder / "tokenizer-manifest.json").is_file():
        return folder
    return Path(os.getenv("QWEN_TOKENIZER_PATH", "runtime/models/qwen-tokenizer"))


# Được gọi bởi: inference_views.embed
def embed(texts, purpose):
    """Đổi văn bản thành vector bằng BGE-M3.

    Câu hỏi chỉ vài dòng nên chạy trên CPU, khỏi tranh GPU với phần đọc chữ và xếp hạng."""
    if purpose == "query" and os.getenv("RAG_QUERY_EMBED_DEVICE", "cpu") == "cpu":
        return {"model": EMBED_MODEL, "embeddings": embed_on_cpu(texts), "device": "cpu"}
    return {"model": EMBED_MODEL, "embeddings": on_gpu(embed_batches, texts)}
    # [TRÍCH XUẤT HỢP ĐỒNG 110] chạy BGE-M3 tạo vector (embed_batches). Xong thì quay lại index_dense (contract_pipeline_service.py)


# Được gọi bởi: embed
def embed_on_cpu(texts):
    """Tạo vector cho câu hỏi trên CPU."""
    import torch

    with query_lock, torch.inference_mode():
        return bge_vectors(*query_models.get(EMBED_MODEL), texts)


# Được gọi bởi: embed
def embed_batches(texts):
    """Tạo vector cho tài liệu trên GPU, mỗi lần 8 đoạn."""
    import torch

    tokenizer, network = text_models.get(EMBED_MODEL)
    return run_batches(texts, 8, lambda batch: bge_vectors(tokenizer, network, batch), torch)


# Được gọi bởi: embed_on_cpu, embed_batches
def bge_vectors(tokenizer, network, texts):
    """Chạy BGE-M3 để đổi văn bản thành vector."""
    import torch

    batch = tokenizer(texts, padding=True, truncation=True, max_length=1024, return_tensors="pt")
    vectors = network(**model_inputs(batch, network)).last_hidden_state[:, 0]
    return torch.nn.functional.normalize(vectors, p=2, dim=1).cpu().float().tolist()


# Được gọi bởi: inference_views.rerank
def rerank(pairs):
    """Chấm điểm mức liên quan của từng cặp (câu hỏi, đoạn)."""
    return {"model": RERANK_MODEL, "scores": on_gpu(rerank_pairs, text_models, pairs)}


# ========================================================================================
# ĐỌC CHỮ TRONG ẢNH
# ========================================================================================


# Được gọi bởi: inference_views.extract_page
def read_page(image_base64, sharper_image_base64, text_engine):
    """Đọc chữ và bố cục của cả trang; sharper_image là ảnh nét hơn của cùng trang, có thể không có."""
    image = decode_image(image_base64)
    options = {}
    if sharper_image_base64 is not None:
        options["high_resolution_image"] = decode_image(sharper_image_base64, max_pixels=24_000_000)
    if text_engine != "surya":
        options["text_engine"] = text_engine
    return with_surya(surya_inference_service.surya_page, image, **options)
    # [TRÍCH XUẤT HỢP ĐỒNG 29] nạp Surya rồi đọc cả trang bằng surya_page


# Được gọi bởi: inference_views.table_cells
def read_table_cells(image_base64, cells, vietocr_scale):
    """Đọc chữ trong từng ô của bảng."""
    return with_surya(read_table, decode_image(image_base64), cells, vietocr_scale)
    # [TRÍCH XUẤT HỢP ĐỒNG 48] nạp Surya rồi đọc bảng bằng read_table


# Được gọi bởi: read_table_cells
def read_table(image, surya, cells, vietocr_scale):
    """Đọc một bảng bằng Surya và VietOCR."""
    from ai.ai_extract.services.table_lines_service import recognize_physical_table

    surya.manager.begin_page()
    return recognize_physical_table(image, surya, cells, vietocr_scale=vietocr_scale)
    # [TRÍCH XUẤT HỢP ĐỒNG 49] đọc bảng theo đường kẻ


# Được gọi bởi: inference_views.page_orientation
def page_orientation(image_base64):
    """Xem trang bị xoay bao nhiêu độ."""
    return ocr_service.infer(decode_image(image_base64, rgb=False))
    # [TRÍCH XUẤT HỢP ĐỒNG 23] chạy docTR đoán góc xoay (infer trong ocr_service.py). Xong thì quay lại pdf_pages (layout_extractor.py)


# Được gọi bởi: read_page, read_table_cells, page_orientation
def decode_image(encoded, *, max_pixels=16_000_000, rgb=True):
    """Giải mã ảnh gửi lên và chặn ảnh quá lớn."""
    try:
        image = Image.open(io.BytesIO(base64.b64decode(encoded, validate=True)))
        if image.width * image.height > max_pixels:
            raise ValueError("Image too large")
        return image.convert("RGB") if rgb else image
    except OSError as error:  # không phải ảnh, hoặc file ảnh hỏng
        raise ValueError("Invalid image") from error
