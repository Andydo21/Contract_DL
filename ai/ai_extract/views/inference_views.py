"""Register the inference gateway's HTTP routes over the A3 model services.

Model services are imported inside the routes (lazy: they load heavy GPU libraries, and tests patch them at
their source module)."""

import base64
import importlib.util
import io
import json
import logging
import os
import threading
from contextlib import nullcontext
from pathlib import Path

from ai.ai_extract.services.inference_runtime_service import (
    TextModelRuntime,
    configure_idle_model_cleanup,
    gpu_stage,
    model_inputs,
    rerank_pairs,
    run_batches,
)

logger = logging.getLogger(__name__)

MAX_IMAGE_BASE64 = 16000000


# ========================================================================================
# DÙNG CHUNG: lỗi HTTP và xếp hàng GPU
# ========================================================================================


# Được gọi bởi: _fail, _check_rerank_request, _tokenizer_request, _count_tokens,
#   _check_embed_request, _add_text_routes, _page_image, _add_ocr_routes
def _http_error(status, detail, headers=None):
    """Tạo lỗi HTTP của máy GPU."""
    from fastapi import HTTPException  # lazy: only the gateway container has fastapi

    if headers:
        return HTTPException(status, detail, headers=headers)
    return HTTPException(status, detail)


# Được gọi bởi: _gpu_route, _add_ocr_routes
def _fail(error, log, unavailable, *, invalid=None, busy=None, with_message=False):
    """Chọn mã lỗi HTTP phù hợp và ghi log.

    The HTTP error for a failed route. ValueError maps to `invalid` and TimeoutError to `busy` when the route
    has one (invalid detail None = the error text; busy = (detail, headers)); anything else is logged as 503."""
    if invalid and isinstance(error, ValueError):
        return _http_error(invalid[0], invalid[1] or str(error))
    if busy and isinstance(error, TimeoutError):
        return _http_error(503, busy[0], busy[1])
    logger.exception(log)
    detail = unavailable + type(error).__name__ + (f": {error}" if with_message else "")
    return _http_error(503, detail)


# Được gọi bởi: _gliner_entities, _gliner_passages, _passage_mentions, _contract_clauses,
#   _heading_roles, _gliner_identity, _gliner_references, _add_text_routes
def _on_gpu(call, *args, autocast=False, **kwargs):
    """Chạy mô hình khi đã giành được GPU.

    Run a model call alone on the GPU stage, with the OCR backend released first."""
    import torch  # lazy: heavy
    from ai.ai_extract.services.surya_inference_service import release_surya_backend

    cast = torch.autocast("cuda", dtype=torch.float16) if autocast else nullcontext()
    with gpu_stage(), torch.inference_mode(), cast:
        release_surya_backend()
        return call(*args, **kwargs)


# ========================================================================================
# KIỂM TRA yêu cầu gửi tới máy GPU
# ========================================================================================


# Được gọi bởi: decode_visual_source, _page_image, _add_ocr_routes
def _decode_image(encoded, max_pixels, too_large, *, rgb=True):
    """Giải mã ảnh gửi lên và chặn ảnh quá lớn."""
    from PIL import Image

    image = Image.open(io.BytesIO(base64.b64decode(encoded, validate=True)))
    if rgb:
        image = image.convert("RGB")
    if image.width * image.height > max_pixels:
        raise ValueError(too_large)
    return image


# Được gọi bởi: _add_ocr_routes
def decode_visual_source(data):
    """Giải mã ảnh nét hơn của cùng trang, nếu có.

    Optional sharper rendering of the same page; never a PDF text layer."""
    encoded = data.get("high_resolution_image_base64")
    if encoded is None:
        return None
    if not isinstance(encoded, str) or len(encoded) > 32000000:
        raise ValueError("Invalid visual source image")
    return _decode_image(encoded, 24000000, "Visual source image too large")


# Được gọi bởi: _gliner_entities
def _check_gliner_units(units, batch_size):
    """Kiểm tra lô văn bản gửi cho GLiNER."""
    if (
        not isinstance(units, list)
        or len(units) > batch_size
        or any(
            not isinstance(u, dict)
            or not isinstance(u.get("id"), str)
            or not isinstance(u.get("text"), str)
            or not isinstance(u.get("group", ""), str)
            for u in units
        )
        or len({u["id"] for u in units}) != len(units)
    ):
        raise ValueError("Invalid GLiNER source batch")


# Được gọi bởi: _add_ocr_routes
def _check_table_request(encoded, source_cells, vietocr_scale):
    """Kiểm tra yêu cầu đọc bảng."""
    if type(vietocr_scale) not in (int, float) or not 0.25 <= vietocr_scale <= 1:
        raise ValueError("Invalid VietOCR scale")
    if (
        not isinstance(encoded, str)
        or len(encoded) > MAX_IMAGE_BASE64
        or not isinstance(source_cells, list)
        or len(source_cells) > 2048
        or any(
            not isinstance(c, dict)
            or not isinstance(c.get("text", ""), str)
            or len(c.get("text", "")) > 32000
            or any(
                type(c.get(k, 1)) is not int or not 1 <= c.get(k, 1) <= 2048
                for k in ("row", "column", "rowspan", "colspan")
            )
            for c in source_cells
        )
        or sum(len(c.get("text", "")) for c in source_cells) > 128000
    ):
        raise ValueError("Invalid table crop")


# Được gọi bởi: _add_text_routes
def _check_rerank_request(pairs, query, passages):
    """Kiểm tra yêu cầu chấm điểm liên quan."""
    valid_pairs = (
        isinstance(pairs, list)
        and 0 < len(pairs) <= 120
        and all(
            isinstance(p, (list, tuple)) and len(p) == 2 and all(isinstance(t, str) for t in p)
            for p in pairs
        )
    )
    if (pairs is not None and not valid_pairs) or (
        pairs is None
        and (
            not isinstance(query, str)
            or (not isinstance(passages, list))
            or (not 0 < len(passages) <= 30)
            or any(not isinstance(p, str) for p in passages)
        )
    ):
        raise _http_error(400, "Invalid reranking batch")


# Được gọi bởi: _count_tokens
def _tokenizer_request(data):
    """Kiểm tra yêu cầu đếm token.

    Validated chat-template options and messages of a /rag/tokenize request."""
    options = data.get("chat_template_kwargs") or {}
    if not isinstance(options, dict) or set(options) - {"enable_thinking"}:
        raise _http_error(400, "Unsupported chat template options")
    messages = data.get("messages")
    if (
        not isinstance(messages, list)
        or not messages
        or any(
            not isinstance(m, dict) or not isinstance(m.get("content"), (str, list))
            for m in messages
        )
    ):
        raise _http_error(400, "Invalid tokenizer messages")
    if any(
        isinstance(m["content"], list)
        and any(not isinstance(p, dict) or p.get("type") != "text" for p in m["content"])
        for m in messages
    ):
        raise _http_error(400, "Use the serving multimodal tokenizer for image requests")
    return options, messages


# ========================================================================================
# KHAI BÁO các API /rag/...
# ========================================================================================


# Được gọi bởi: _add_gliner_routes, _add_text_routes, _add_ocr_routes
def _gpu_route(call, log, unavailable, **failures):
    """Tạo một API: nhận dữ liệu, gọi call(data), lỗi thì đổi thành mã HTTP và ghi log."""

    def route(data: dict):
        from fastapi import HTTPException

        try:
            return call(data)
        except HTTPException:
            raise
        except Exception as error:
            raise _fail(error, log, unavailable, **failures) from error

    return route


# Được gọi bởi: _add_gliner_routes
def _gliner_entities(data):
    """Trích thực thể bằng GLiNER2."""
    from ai.ai_extract.services import gliner_entity_service as service

    units = data.get("units")
    _check_gliner_units(units, service.ENTITY_SOURCE_BATCH_SIZE)
    contract = data.get("contract") is True
    return _on_gpu(service.infer_entities, units, contract=contract, autocast=True)


# Được gọi bởi: _add_gliner_routes
def _gliner_passages(data):
    """Xem hai đoạn có nói về cùng một việc không."""
    from ai.ai_extract.services.gliner_identity_classifier import infer_passage_links

    return _on_gpu(infer_passage_links, data.get("pairs"))


# Được gọi bởi: _add_gliner_routes
def _passage_mentions(data):
    """Tìm các chỗ trong đoạn nhắc tới mục, hình hoặc bảng khác."""
    from ai.ai_extract.services.passage_reference_service import infer_mentions

    return _on_gpu(infer_mentions, data.get("units"))


# Được gọi bởi: _add_gliner_routes
def _contract_clauses(data):
    """Tách điều khoản. gliner2-multi stays loaded: entity extraction and references read with it next."""
    from ai.ai_extract.services.contract_clause_service import infer_contract_clauses

    return _on_gpu(infer_contract_clauses, data.get("text"), data.get("units"))


# Được gọi bởi: _add_gliner_routes
def _heading_roles(data):
    """Nhận ra dòng nào là tiêu đề và thuộc cấp nào."""
    from ai.ai_extract.services.document_structure_service import infer_roles

    return _on_gpu(infer_roles, data.get("units"), task=data.get("task", "role"))


# Được gọi bởi: _add_gliner_routes
def _gliner_identity(data):
    """Xem hai tên có chỉ cùng một thực thể không."""
    from ai.ai_extract.services.gliner_identity_classifier import infer_pairs

    return _on_gpu(infer_pairs, data.get("pairs"))


# Được gọi bởi: _add_gliner_routes
def _gliner_references(data):
    """Tìm các dẫn chiếu viết bằng lời, không ghi số."""
    from ai.ai_extract.services.gliner_entity_service import infer_reference_entities

    contract = data.get("contract") is True
    return _on_gpu(infer_reference_entities, data.get("blocks"), contract=contract)


# Được gọi bởi: register_contract_rag
def _add_gliner_routes(app):
    """Các API của GLiNER2. GLiNER2 stays loaded beside the text models; make_room frees them only when memory runs short."""
    busy = "GPU stage busy; retry after the current page"
    retry = {"Retry-After": "30"}
    for path, route in {
        "/rag/gliner_entities": _gpu_route(
            _gliner_entities, "GLiNER source extraction failed", "GLiNER unavailable: "
        ),
        "/rag/gliner2_passages": _gpu_route(
            _gliner_passages,
            "Passage review failed",
            "Passage review unavailable: ",
            invalid=(400, "Invalid passage source pairs"),
        ),
        "/rag/passage_mentions": _gpu_route(
            _passage_mentions,
            "Passage mention inference failed",
            "Passage mentions unavailable: ",
            invalid=(400, "Invalid passage units"),
        ),
        "/rag/contract_clauses": _gpu_route(
            _contract_clauses,
            "Contract clause inference failed",
            "Contract clauses unavailable: ",
            invalid=(400, "Invalid contract text"),
        ),
        "/rag/heading_roles": _gpu_route(
            _heading_roles,
            "Heading role inference failed",
            "Heading roles unavailable: ",
            invalid=(400, None),
            busy=(busy, None),
        ),
        "/rag/gliner2_identity": _gpu_route(
            _gliner_identity,
            "GLiNER2 identity inference failed",
            "GLiNER2 unavailable: ",
            invalid=(400, "Invalid identity sources"),
            busy=(busy, retry),
        ),
        "/rag/gliner2_references": _gpu_route(
            _gliner_references,
            "GLiNER2 described reference inference failed",
            "Described reference inference unavailable: ",
            invalid=(400, "Invalid described reference sources or output"),
            busy=("GPU stage busy", retry),
        ),
    }.items():
        app.post(path)(route)


# Được gọi bởi: _add_text_routes
def _bge_vectors(tokenizer, network, texts):
    """Chạy BGE-M3 để đổi văn bản thành vector."""
    import torch

    batch = tokenizer(texts, padding=True, truncation=True, max_length=1024, return_tensors="pt")
    vectors = torch.nn.functional.normalize(
        network(**model_inputs(batch, network)).last_hidden_state[:, 0], p=2, dim=1
    )
    return vectors.cpu().float().tolist()


# Được gọi bởi: _add_text_routes
def _count_tokens(data, tokenizers, lock):
    """Đếm số token của một yêu cầu gửi Qwen, dùng đúng bộ tách từ của mô hình đó.

    One tokenizer per served model (runtime/models/tokenizers/<org>--<name>); the older single folder stays
    as the fallback for the model it was saved for."""
    model = str(data.get("model") or "")
    path = Path("runtime/models/tokenizers") / model.replace("/", "--")
    if not model or ".." in model or not (path / "tokenizer-manifest.json").is_file():
        path = Path(os.getenv("QWEN_TOKENIZER_PATH", "runtime/models/qwen-tokenizer"))
    manifest = json.loads((path / "tokenizer-manifest.json").read_text(encoding="utf-8"))
    if model != manifest["model"]:
        raise _http_error(400, "Tokenizer model mismatch")
    options, messages = _tokenizer_request(data)
    with lock:
        from transformers import AutoTokenizer

        if model not in tokenizers:
            tokenizers[model] = AutoTokenizer.from_pretrained(path, local_files_only=True)
        ids = tokenizers[model].apply_chat_template(
            messages, tokenize=True, add_generation_prompt=True, return_dict=False, **options
        )
    return dict(model=manifest["model"], revision=manifest["revision"], count=len(ids))


# Được gọi bởi: _add_text_routes
def _check_embed_request(data):
    """Kiểm tra yêu cầu đổi văn bản thành vector."""
    texts = data.get("texts", [])
    if (
        not isinstance(texts, list)
        or not 0 < len(texts) <= 32
        or any((not isinstance(t, str) or len(t) > 20000 for t in texts))
    ):
        raise _http_error(400, "Invalid embedding batch")
    if data.get("purpose") not in (None, "query", "document"):
        raise _http_error(400, "Invalid embedding purpose")
    return texts


# Được gọi bởi: register_contract_rag
def _add_text_routes(app, runtime):
    """Các API đếm token, tạo vector và chấm điểm liên quan."""
    tokenizers, tokenizer_lock = {}, threading.Lock()
    query_runtime, query_lock = TextModelRuntime(device="cpu"), threading.Lock()

    @app.post("/rag/tokenize")
    def tokenize(data: dict):
        from fastapi import HTTPException

        try:
            return _count_tokens(data, tokenizers, tokenizer_lock)
        except HTTPException:
            raise
        except Exception as error:
            raise _http_error(
                503, f"Text tokenizer unavailable: {type(error).__name__}"
            ) from error

    def embed_queries(texts):
        """Questions are a few short lines: a CPU copy of BGE-M3 embeds them without taking the GPU
        from OCR or the reranker, which each question otherwise unloaded and reloaded."""
        import torch

        with query_lock, torch.inference_mode():
            tokenizer, network = query_runtime.get("BAAI/bge-m3")
            return _bge_vectors(tokenizer, network, texts)

    def embed_documents(texts):
        import torch

        tokenizer, network = runtime.get("BAAI/bge-m3")
        encode = lambda chunk: _bge_vectors(tokenizer, network, chunk)
        return run_batches(texts, 8, encode, torch)

    def embed(data):
        texts = _check_embed_request(data)
        on_cpu = os.getenv("RAG_QUERY_EMBED_DEVICE", "cpu") == "cpu"
        if data.get("purpose") == "query" and on_cpu:
            return dict(model="BAAI/bge-m3", embeddings=embed_queries(texts), device="cpu")
        return dict(model="BAAI/bge-m3", embeddings=_on_gpu(embed_documents, texts))

    def rerank(data):
        passages, query, pairs = data.get("passages", []), data.get("query", ""), data.get("pairs")
        _check_rerank_request(pairs, query, passages)
        rows = pairs if pairs is not None else [[query, text] for text in passages]
        scores = _on_gpu(rerank_pairs, runtime, rows)
        return dict(model="BAAI/bge-reranker-v2-m3", scores=scores)

    # GLiNER2 stays resident beside bge-m3; make_room frees it only when the GPU runs short.
    app.post("/rag/embed")(
        _gpu_route(embed, "BGE embedding failed", "BGE embedding unavailable: ", with_message=True)
    )
    app.post("/rag/rerank")(
        _gpu_route(rerank, "BGE reranking failed", "BGE reranker unavailable: ", with_message=True)
    )


# Được gọi bởi: _add_ocr_routes
def _page_image(data, *, rgb=True):
    """Ảnh trang gửi lên, đã kiểm tra dung lượng."""
    encoded = data.get("image_base64", "")
    if not isinstance(encoded, str) or not encoded or len(encoded) > MAX_IMAGE_BASE64:
        raise _http_error(400, "Invalid image")
    return _decode_image(encoded, 16000000, "Image too large", rgb=rgb)


# Được gọi bởi: register_contract_rag
def _add_ocr_routes(app, on_surya):
    """Các API đọc chữ: cả trang, ô bảng và chiều xoay của trang."""
    from ai.ai_extract.services.surya_inference_service import surya_page

    def table_cells(data):
        """Bounded physical-cell OCR used before source persistence."""
        from ai.ai_extract.services.table_lines_service import recognize_physical_table

        encoded = data.get("image_base64", "")
        source_cells = data.get("source_cells", [])
        scale = data.get("vietocr_scale", 1.0)
        _check_table_request(encoded, source_cells, scale)
        image = _decode_image(encoded, 16000000, "Table image too large")

        def read(predictor):
            predictor.manager.begin_page()
            return recognize_physical_table(
                image, predictor, source_cells, vietocr_scale=float(scale)
            )

        return on_surya(read)

    def extract_page(data):
        image = _page_image(data)
        options = {}
        sharp = decode_visual_source(data)
        if sharp is not None:
            options["high_resolution_image"] = sharp
        if data.get("text_engine", "surya") != "surya":
            options["text_engine"] = data["text_engine"]
        return on_surya(lambda predictor: surya_page(image, predictor, **options))

    app.post("/rag/table_cells")(
        _gpu_route(
            table_cells,
            "Physical table OCR failed",
            "Table OCR unavailable: ",
            invalid=(422, None),
        )
    )
    app.post("/rag/extract_page")(
        _gpu_route(extract_page, "Surya page inference failed", "Page extraction unavailable: ")
    )

    @app.post("/rag/page_orientation")
    def page_orientation(data: dict):
        from fastapi import HTTPException
        from ai.ai_extract.services.ocr_service import infer

        try:
            image = _page_image(data, rgb=False)
        except HTTPException:
            raise
        except Exception as error:
            raise _http_error(400, f"Invalid image: {type(error).__name__}") from error
        try:
            return infer(image)
        except Exception as error:
            raise _fail(
                error, "Page orientation failed", "Page orientation unavailable: "
            ) from error


# Được gọi bởi: file inference_app
def register_contract_rag(app):
    """Khai báo mọi API /rag/... của máy GPU."""
    from ai.ai_extract.services.surya_inference_service import (
        create_surya_predictor,
        release_surya_backend,
    )
    from ai.ai_extract.services import gliner_entity_service, ocr_service

    ocr_lock = threading.Lock()
    models = {}
    runtime = TextModelRuntime()

    def release_idle_models():
        """Không ai dùng một lúc thì bỏ mọi mô hình khỏi GPU."""
        try:
            release_surya_backend()
        finally:
            try:
                gliner_entity_service.unload()
                ocr_service.unload()
            finally:
                runtime.unload_all()

    def on_surya(call):
        """Run call(predictor) alone on the GPU with the Surya predictor loaded and the text models parked."""
        with gpu_stage(), ocr_lock:
            gliner_entity_service.unload()
            runtime.park()
            if "surya" not in models:
                models["surya"] = create_surya_predictor()
            return call(models["surya"])

    @app.get("/rag/health")
    def health():
        return dict(
            model_family="contract-a3",
            loaded=list(models) + list(runtime.models),
            text_runtime=runtime.health(),
            dependencies={
                name: importlib.util.find_spec(name) is not None
                for name in ("torch", "transformers", "surya")
            },
        )

    configure_idle_model_cleanup(
        release_idle_models, float(os.getenv("RAG_IDLE_UNLOAD_SECONDS", "120"))
    )
    _add_gliner_routes(app)
    _add_text_routes(app, runtime)
    _add_ocr_routes(app, on_surya)
