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


# Được gọi bởi: _fail, _check_rerank_request, _tokenizer_request, register_contract_rag
def _http_error(status, detail, headers=None):
    """Tạo lỗi HTTP của máy GPU."""
    from fastapi import HTTPException  # lazy: only the gateway container has fastapi

    if headers:
        return HTTPException(status, detail, headers=headers)
    return HTTPException(status, detail)


# Được gọi bởi: register_contract_rag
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


# Được gọi bởi: register_contract_rag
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


# Được gọi bởi: decode_visual_source, register_contract_rag
def _decode_image(encoded, max_pixels, too_large, *, rgb=True):
    """Giải mã ảnh gửi lên và chặn ảnh quá lớn."""
    from PIL import Image

    image = Image.open(io.BytesIO(base64.b64decode(encoded, validate=True)))
    if rgb:
        image = image.convert("RGB")
    if image.width * image.height > max_pixels:
        raise ValueError(too_large)
    return image


# Được gọi bởi: register_contract_rag
def decode_visual_source(data):
    """Giải mã ảnh nét hơn của cùng trang, nếu có.

    Optional sharper rendering of the same page; never a PDF text layer."""
    encoded = data.get("high_resolution_image_base64")
    if encoded is None:
        return None
    if not isinstance(encoded, str) or len(encoded) > 32000000:
        raise ValueError("Invalid visual source image")
    return _decode_image(encoded, 24000000, "Visual source image too large")


# Được gọi bởi: register_contract_rag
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


# Được gọi bởi: register_contract_rag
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


# Được gọi bởi: register_contract_rag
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


# Được gọi bởi: register_contract_rag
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


# Được gọi bởi: register_contract_rag
def _bge_vectors(tokenizer, network, texts):
    """Chạy BGE-M3 để đổi văn bản thành vector."""
    import torch

    batch = tokenizer(texts, padding=True, truncation=True, max_length=1024, return_tensors="pt")
    vectors = torch.nn.functional.normalize(
        network(**model_inputs(batch, network)).last_hidden_state[:, 0], p=2, dim=1
    )
    return vectors.cpu().float().tolist()


# Được gọi bởi: file inference_app
def register_contract_rag(app):
    """Khai báo mọi API /rag/... của máy GPU."""
    from ai.ai_extract.services.surya_inference_service import create_surya_predictor, surya_page

    ocr_lock = threading.Lock()
    models = {}
    runtime = TextModelRuntime()

    def release_idle_models():
        from ai.ai_extract.services.surya_inference_service import release_surya_backend
        from ai.ai_extract.services.gliner_entity_service import unload
        from ai.ai_extract.services import ocr_service

        try:
            release_surya_backend()
        finally:
            try:
                unload()
                ocr_service.unload()
            finally:
                runtime.unload_all()

    configure_idle_model_cleanup(
        release_idle_models, float(os.getenv("RAG_IDLE_UNLOAD_SECONDS", "120"))
    )

    def on_surya(call):
        """Run call(predictor) alone on the GPU with the Surya predictor loaded and the text models parked."""
        from ai.ai_extract.services.gliner_entity_service import unload as unload_gliner

        with gpu_stage(), ocr_lock:
            unload_gliner()
            runtime.park()
            if "surya" not in models:
                models["surya"] = create_surya_predictor()
            return call(models["surya"])

    # --- GLiNER2 entity, identity, reference and heading routes ---

    @app.post("/rag/gliner_entities")
    def gliner_entities(data: dict):
        from ai.ai_extract.services import gliner_entity_service as service

        try:
            units = data.get("units")
            _check_gliner_units(units, service.ENTITY_SOURCE_BATCH_SIZE)
            return _on_gpu(
                service.infer_entities, units, contract=data.get("contract") is True, autocast=True
            )
        except Exception as error:
            raise _fail(error, "GLiNER source extraction failed", "GLiNER unavailable: ") from error

    @app.post("/rag/gliner2_passages")
    def gliner2_passages(data: dict):
        from ai.ai_extract.services.gliner_identity_classifier import infer_passage_links

        try:
            return _on_gpu(infer_passage_links, data.get("pairs"))
        except Exception as error:
            raise _fail(
                error,
                "Passage review failed",
                "Passage review unavailable: ",
                invalid=(400, "Invalid passage source pairs"),
            ) from error

    @app.post("/rag/passage_mentions")
    def passage_mentions(data: dict):
        from ai.ai_extract.services.passage_reference_service import infer_mentions

        try:
            return _on_gpu(infer_mentions, data.get("units"))
        except Exception as error:
            raise _fail(
                error,
                "Passage mention inference failed",
                "Passage mentions unavailable: ",
                invalid=(400, "Invalid passage units"),
            ) from error

    @app.post("/rag/contract_clauses")
    def contract_clauses(data: dict):
        from ai.ai_extract.services.contract_clause_service import infer_contract_clauses

        try:
            # gliner2-multi stays loaded: entity extraction and references read with it next.
            return _on_gpu(infer_contract_clauses, data.get("text"), data.get("units"))
        except Exception as error:
            raise _fail(
                error,
                "Contract clause inference failed",
                "Contract clauses unavailable: ",
                invalid=(400, "Invalid contract text"),
            ) from error

    @app.post("/rag/heading_roles")
    def heading_roles(data: dict):
        from ai.ai_extract.services.document_structure_service import infer_roles

        try:
            # GLiNER2 stays loaded beside the text models; make_room frees them only when memory runs short.
            return _on_gpu(infer_roles, data.get("units"), task=data.get("task", "role"))
        except Exception as error:
            raise _fail(
                error,
                "Heading role inference failed",
                "Heading roles unavailable: ",
                invalid=(400, None),
                busy=("GPU stage busy; retry after the current page", None),
            ) from error

    @app.post("/rag/gliner2_identity")
    def gliner2_identity(data: dict):
        from ai.ai_extract.services.gliner_identity_classifier import infer_pairs

        try:
            return _on_gpu(infer_pairs, data.get("pairs"))
        except Exception as error:
            raise _fail(
                error,
                "GLiNER2 identity inference failed",
                "GLiNER2 unavailable: ",
                invalid=(400, "Invalid identity sources"),
                busy=("GPU stage busy; retry after the current page", {"Retry-After": "30"}),
            ) from error

    @app.post("/rag/gliner2_references")
    def gliner2_references(data: dict):
        from ai.ai_extract.services.gliner_entity_service import infer_reference_entities

        try:
            return _on_gpu(
                infer_reference_entities, data.get("blocks"), contract=data.get("contract") is True
            )
        except Exception as error:
            raise _fail(
                error,
                "GLiNER2 described reference inference failed",
                "Described reference inference unavailable: ",
                invalid=(400, "Invalid described reference sources or output"),
                busy=("GPU stage busy", {"Retry-After": "30"}),
            ) from error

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

    # --- text models: tokenizer, embeddings, reranker ---

    tokenizer_lock = threading.Lock()
    text_tokenizers = {}

    @app.post("/rag/tokenize")
    def tokenize(data: dict):
        from fastapi import HTTPException

        # One tokenizer per served model (runtime/models/tokenizers/<org>--<name>); the older single folder stays
        # as the fallback for the model it was saved for.
        model = str(data.get("model") or "")
        path = Path("runtime/models/tokenizers") / model.replace("/", "--")
        if not model or ".." in model or not (path / "tokenizer-manifest.json").is_file():
            path = Path(os.getenv("QWEN_TOKENIZER_PATH", "runtime/models/qwen-tokenizer"))
        try:
            manifest = json.loads((path / "tokenizer-manifest.json").read_text(encoding="utf-8"))
            if model != manifest["model"]:
                raise _http_error(400, "Tokenizer model mismatch")
            options, messages = _tokenizer_request(data)
            with tokenizer_lock:
                from transformers import AutoTokenizer

                if model not in text_tokenizers:
                    text_tokenizers[model] = AutoTokenizer.from_pretrained(
                        path, local_files_only=True
                    )
                ids = text_tokenizers[model].apply_chat_template(
                    messages,
                    tokenize=True,
                    add_generation_prompt=True,
                    return_dict=False,
                    **options,
                )
            return dict(model=manifest["model"], revision=manifest["revision"], count=len(ids))
        except HTTPException:
            raise
        except Exception as error:
            raise _http_error(
                503, f"Text tokenizer unavailable: {type(error).__name__}"
            ) from error

    query_runtime = {}
    query_lock = threading.Lock()

    def embed_queries(texts):
        """Questions are a few short lines: a CPU copy of BGE-M3 embeds them without taking the GPU
        from OCR or the reranker, which each question otherwise unloaded and reloaded."""
        import torch

        with query_lock, torch.inference_mode():
            if "bge" not in query_runtime:
                query_runtime["bge"] = TextModelRuntime(device="cpu")
            tokenizer, network = query_runtime["bge"].get("BAAI/bge-m3")
            return _bge_vectors(tokenizer, network, texts)

    @app.post("/rag/embed")
    def embed(data: dict):
        texts = data.get("texts", [])
        if (
            not isinstance(texts, list)
            or not 0 < len(texts) <= 32
            or any((not isinstance(t, str) or len(t) > 20000 for t in texts))
        ):
            raise _http_error(400, "Invalid embedding batch")
        if data.get("purpose") not in (None, "query", "document"):
            raise _http_error(400, "Invalid embedding purpose")
        try:
            import torch

            if (
                data.get("purpose") == "query"
                and os.getenv("RAG_QUERY_EMBED_DEVICE", "cpu") == "cpu"
            ):
                return dict(model="BAAI/bge-m3", embeddings=embed_queries(texts), device="cpu")

            def embed_documents():
                tokenizer, network = runtime.get("BAAI/bge-m3")
                encode = lambda chunk: _bge_vectors(tokenizer, network, chunk)
                return dict(model="BAAI/bge-m3", embeddings=run_batches(texts, 8, encode, torch))

            # GLiNER2 stays resident beside bge-m3; make_room frees it only when the GPU runs short.
            return _on_gpu(embed_documents)
        except Exception as error:
            raise _fail(
                error, "BGE embedding failed", "BGE embedding unavailable: ", with_message=True
            ) from error

    @app.post("/rag/rerank")
    def rerank(data: dict):
        passages = data.get("passages", [])
        query = data.get("query", "")
        pairs = data.get("pairs")
        _check_rerank_request(pairs, query, passages)

        def score():
            rows = pairs if pairs is not None else [[query, text] for text in passages]
            return dict(model="BAAI/bge-reranker-v2-m3", scores=rerank_pairs(runtime, rows))

        try:
            # GLiNER2 stays resident beside bge-m3; make_room frees it only when the GPU runs short.
            return _on_gpu(score)
        except Exception as error:
            raise _fail(
                error, "BGE reranking failed", "BGE reranker unavailable: ", with_message=True
            ) from error

    # --- OCR routes ---

    @app.post("/rag/table_cells")
    def table_cells(data: dict):
        """Bounded physical-cell OCR used before source persistence."""
        try:
            from ai.ai_extract.services.table_lines_service import recognize_physical_table

            encoded = data.get("image_base64", "")
            source_cells = data.get("source_cells", [])
            vietocr_scale = data.get("vietocr_scale", 1.0)
            _check_table_request(encoded, source_cells, vietocr_scale)
            image = _decode_image(encoded, 16000000, "Table image too large")

            def read(predictor):
                predictor.manager.begin_page()
                return recognize_physical_table(
                    image, predictor, source_cells, vietocr_scale=float(vietocr_scale)
                )

            return on_surya(read)
        except ValueError as error:
            raise _http_error(422, str(error)) from error
        except Exception as error:
            raise _fail(
                error, "Physical table OCR failed", "Table OCR unavailable: "
            ) from error

    @app.post("/rag/extract_page")
    def extract_page(data: dict):
        encoded = data.get("image_base64", "")
        if not isinstance(encoded, str) or len(encoded) > MAX_IMAGE_BASE64:
            raise _http_error(400, "Invalid image")
        try:
            image = _decode_image(encoded, 16000000, "Image too large")
            sharp = decode_visual_source(data)
            text_engine = data.get("text_engine", "surya")
            options = {} if sharp is None else dict(high_resolution_image=sharp)
            if text_engine != "surya":
                options["text_engine"] = text_engine
            return on_surya(lambda predictor: surya_page(image, predictor, **options))
        except Exception as error:
            raise _fail(
                error, "Surya page inference failed", "Page extraction unavailable: "
            ) from error

    @app.post("/rag/page_orientation")
    def page_orientation(data: dict):
        encoded = data.get("image_base64", "")
        if not isinstance(encoded, str) or not encoded or len(encoded) > MAX_IMAGE_BASE64:
            raise _http_error(400, "Invalid image")
        try:
            image = _decode_image(encoded, 16000000, "Image too large", rgb=False)
        except Exception as error:
            raise _http_error(400, f"Invalid image: {type(error).__name__}") from error
        try:
            from ai.ai_extract.services.ocr_service import infer

            return infer(image)
        except Exception as error:
            raise _fail(
                error, "Page orientation failed", "Page orientation unavailable: "
            ) from error
