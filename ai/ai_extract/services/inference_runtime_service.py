"""Offline text-model cache shared by embedding and reranking HTTP routes."""

import atexit
import json
import logging
import os
import struct
import subprocess
import sys
import time
import weakref
from contextlib import contextmanager
from pathlib import Path
from threading import Event, Lock, RLock, Thread, Timer

from django.conf import settings

GPU_LOCK = RLock()
_idle_lock = Lock()
_idle_timer = None
_idle_generation = 0
_idle_cleanup = None
_idle_seconds = 120.0


# ========================================================================================
# TỰ DỌN: giải phóng mô hình khi không ai dùng
# ========================================================================================


# Được gọi bởi: inference_views.register_contract_rag
def configure_idle_model_cleanup(callback, seconds=120):
    """Cài đặt tự giải phóng mô hình sau một lúc không dùng.

    Release gateway-owned models after a period without GPU work."""
    global _idle_cleanup, _idle_seconds
    if seconds <= 0:
        raise ValueError("Idle cleanup timeout must be positive")
    with _idle_lock:
        _idle_cleanup, _idle_seconds = callback, float(seconds)


# Được gọi bởi: gpu_stage
def _invalidate_idle_timer():
    """Huỷ hẹn giờ dọn mô hình vì vừa có yêu cầu mới."""
    global _idle_generation, _idle_timer
    with _idle_lock:
        _idle_generation += 1
        if _idle_timer is not None:
            _idle_timer.cancel()
            _idle_timer = None


# Được gọi bởi: gpu_stage
def _schedule_idle_cleanup():
    """Hẹn giờ giải phóng mô hình khi không còn ai dùng."""
    global _idle_timer, _idle_generation
    with _idle_lock:
        if _idle_cleanup is None:
            return
        if _idle_timer is not None:
            _idle_timer.cancel()
        _idle_generation += 1
        generation = _idle_generation

        def cleanup():
            with GPU_LOCK:
                with _idle_lock:
                    if generation != _idle_generation:
                        return
                    callback = _idle_cleanup
                try:
                    callback()
                except Exception:
                    logging.getLogger(__name__).exception("Idle model cleanup failed")

        timer = Timer(_idle_seconds, cleanup)
        timer.daemon = True
        _idle_timer = timer
        timer.start()


# ========================================================================================
# NHẬT KÝ: chuyển log của máy GPU vào Docker
# ========================================================================================


# Được gọi bởi: configure_gateway_logging
class DockerLogStream:
    """Chuyển log của máy GPU vào một container Docker để xem chung một chỗ.

    Send the host GPU gateway's console to an existing Docker container."""

    def __init__(self, container, fallback):
        """Tạo luồng ghi log vào container Docker, có nơi dự phòng."""
        self.container, self.fallback = container, fallback
        self.process = None
        self.lock = RLock()

    # Được gọi bởi: Python, mỗi khi máy GPU in ra màn hình (thay cho sys.stdout)
    def write(self, text):
        """Ghi log vào container; không được thì ghi ra nơi dự phòng."""
        if not text:
            return 0
        with self.lock:
            try:
                if self.process is None or self.process.poll() is not None:
                    self.process = subprocess.Popen(
                        ["docker", "exec", "-i", self.container, "sh", "-c", "cat > /proc/1/fd/1"],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        text=True,
                        encoding="utf-8",
                        bufsize=1,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                self.process.stdin.write(text)
                self.process.stdin.flush()
            except (OSError, ValueError):
                self.close()
                self.fallback.write(text)
                self.fallback.flush()
        return len(text)

    # Được gọi bởi: DockerLogStream.write, Python (thay cho sys.stdout)
    def flush(self):
        """Đẩy log còn trong bộ đệm."""
        with self.lock:
            try:
                if self.process is not None:
                    self.process.stdin.flush()
            except (OSError, ValueError):
                self.close()
            self.fallback.flush()

    # Được gọi bởi: DockerLogStream.write, DockerLogStream.flush, lúc thoát chương trình
    def close(self):
        """Đóng tiến trình ghi log."""
        with self.lock:
            process, self.process = self.process, None
            if process is not None:
                try:
                    process.stdin.close()
                except (OSError, ValueError):
                    pass

    # Được gọi bởi: Python và thư viện khi dùng sys.stdout
    def isatty(self):
        """Báo rằng đây không phải màn hình terminal."""
        return False

    def __getattr__(self, name):
        """Thuộc tính khác thì lấy từ luồng dự phòng."""
        return getattr(self.fallback, name)


# Được gọi bởi: file inference_app
def configure_gateway_logging():
    """Chuyển log của máy GPU vào Docker.

    Keep inference on the host GPU while Docker owns its operational console."""
    container = os.getenv("A3_DOCKER_LOG_CONTAINER", "")
    if not container or isinstance(sys.stderr, DockerLogStream):
        return
    stream = DockerLogStream(container, sys.stderr)
    sys.stdout = sys.stderr = stream
    for name in ("", "uvicorn", "uvicorn.error", "uvicorn.access", "ai_extract.pipeline"):
        for handler in logging.getLogger(name).handlers:
            if isinstance(handler, logging.StreamHandler) and not isinstance(
                handler, logging.FileHandler
            ):
                handler.setStream(stream)
    atexit.register(stream.close)


# ========================================================================================
# BỘ NHỚ GPU: xếp hàng, nạp và giữ mô hình
# ========================================================================================


# A GPU request waits its turn instead of being refused after 5 s and retried after 2, 4, 8 … s:
# the backoff left the GPU idle between a finished page and the next retry. The wait stays below the
# clients' 120 s read timeout; a request still waiting then is refused and its client retries.
GPU_QUEUE_SECONDS = float(os.getenv("GPU_QUEUE_SECONDS", "100"))


# Được gọi bởi: rerank_pairs, inference_views._on_gpu, inference_views.register_contract_rag
@contextmanager
def gpu_stage(timeout=None):
    """Xếp hàng dùng GPU; chờ quá lâu thì từ chối.

    Queue GPU work for a bounded time; refuse a request that waited longer than its client would."""
    if not GPU_LOCK.acquire(timeout=GPU_QUEUE_SECONDS if timeout is None else timeout):
        raise TimeoutError("GPU stage busy; retry after the current page")
    _invalidate_idle_timer()
    try:
        yield
    finally:
        try:
            _schedule_idle_cleanup()
        finally:
            GPU_LOCK.release()


# fp16 weights of bge-m3, its reranker and both GLiNER checkpoints are each at most about 1.1 GB.
MODEL_BYTES = int(1.2e9)
# Room left for one request's activations (embedding and rerank batches, GLiNER2 windows).
ACTIVATION_BYTES = int(1e9)
_cuda_runtimes = weakref.WeakSet()


# Được gọi bởi: TextModelRuntime.get, gliner_entity_service.run_with_gliner25
def make_room(name=None, weights=0):
    """Giải phóng bộ nhớ GPU khi cần chỗ cho mô hình mới.

    Free CUDA for `weights` more bytes plus activations, and only when the GPU lacks it.

    A rerun alternates bge-m3, the reranker and GLiNER2 hundreds of times; evicting the others on every switch
    reloaded bge-m3 17 and the reranker 27 times for one law (evidence/perf). They now stay resident together
    and are evicted only when free memory runs short (or OCR calls TextModelRuntime.park())."""
    import torch

    if not torch.cuda.is_available():
        return
    torch.cuda.empty_cache()
    if torch.cuda.mem_get_info()[0] >= weights + ACTIVATION_BYTES:
        return
    if name != "gliner2":
        from .gliner_identity_classifier import release_classifier

        release_classifier()
    for text_runtime in list(_cuda_runtimes):
        text_runtime._park_text(except_name=name)


# Được gọi bởi: TextModelRuntime.get
def stream_checkpoint(factory, location, options, device, torch):
    """Nạp mô hình từng phần nhỏ khi Windows không đủ bộ nhớ.

    Load existing tensors in small reads when Windows cannot map the checkpoint.

    No conversion file, download or CPU inference: FP16 weights go straight
    into the allocated CUDA model, without mapping the entire FP32 file.
    """
    from transformers import AutoConfig
    from transformers.utils.hub import cached_file

    checkpoint = Path(location) / "model.safetensors"
    if not checkpoint.is_file():
        checkpoint = Path(cached_file(location, "model.safetensors", **options))
    config = AutoConfig.from_pretrained(location, **options)
    # Meta construction avoids even a temporary FP32 CPU embedding allocation.
    with torch.device("meta"):
        network = factory.from_config(config)
    network.half() if device == "cuda" else network.float()
    network.to_empty(device=device)
    targets = network.state_dict()
    dtypes = {
        "F32": torch.float32,
        "F16": torch.float16,
        "BF16": torch.bfloat16,
        "I64": torch.int64,
        "I32": torch.int32,
        "I16": torch.int16,
        "I8": torch.int8,
        "U8": torch.uint8,
        "BOOL": torch.bool,
    }
    with checkpoint.open("rb") as handle, torch.no_grad():
        header_size = struct.unpack("<Q", handle.read(8))[0]
        if not 0 < header_size <= 64 * 1024 * 1024:
            raise ValueError("Invalid safetensors header size")
        header = json.loads(handle.read(header_size))
        data_start = 8 + header_size
        missing = set(targets) - set(header)
        if missing:
            raise ValueError("Checkpoint missing weights: " + ", ".join(sorted(missing)[:5]))
        loaded_bytes = 0
        for name, target in targets.items():
            info = header[name]
            start, end = info["data_offsets"]
            shape = info["shape"]
            if list(target.shape) != shape or info["dtype"] not in dtypes:
                raise ValueError("Checkpoint tensor mismatch: " + name)
            dtype = dtypes[info["dtype"]]
            item_size = torch.empty((), dtype=dtype).element_size()
            if (
                end - start != target.numel() * item_size
                or start < 0
                or data_start + end > checkpoint.stat().st_size
            ):
                raise ValueError("Invalid checkpoint offsets: " + name)
            handle.seek(data_start + start)
            flat = target.view(-1)
            offset = 0
            while offset < flat.numel():
                count = min(flat.numel() - offset, 8 * 1024 * 1024 // item_size)
                payload = bytearray(handle.read(count * item_size))
                if len(payload) != count * item_size:
                    raise ValueError("Truncated checkpoint tensor: " + name)
                source = torch.frombuffer(payload, dtype=dtype)
                flat[offset : offset + count].copy_(source)
                offset += count
                loaded_bytes += len(payload)
                del source, payload
        for name, value in network.named_buffers():
            if name in targets:
                continue
            if name.endswith("position_ids"):
                value.copy_(
                    torch.arange(value.numel(), device=device, dtype=value.dtype).reshape(
                        value.shape
                    )
                )
            elif name.endswith("token_type_ids"):
                value.zero_()
            else:
                raise ValueError("Unsupported non-checkpoint buffer: " + name)
    print(
        json.dumps(
            dict(
                event="text_model_load",
                backend="streamed_checkpoint",
                device=device,
                checkpoint_bytes=loaded_bytes,
                tensors=len(targets),
            )
        ),
        flush=True,
    )
    return network


# Được gọi bởi: inference_views._add_text_routes, inference_views.register_contract_rag
class TextModelRuntime:
    """Giữ các mô hình văn bản đã nạp và nhường GPU khi thiếu bộ nhớ hoặc khi cần đọc chữ.

    Cache checkpoints; text models stay on CUDA until memory runs short or OCR needs the GPU."""

    def __init__(self, device=None):
        """Nơi giữ các mô hình văn bản (BGE-M3, reranker) đã nạp."""
        self.models = {}
        self.loads = {}
        # A fixed device, such as 'cpu' for short query embeddings, overrides RAG_TEXT_DEVICE.
        self.device = device
        if device != "cpu":
            _cuda_runtimes.add(self)

    # Được gọi bởi: TextModelRuntime.get
    def _device(self, torch):
        """Chọn chạy trên GPU hay CPU."""
        requested = (self.device or os.getenv("RAG_TEXT_DEVICE", "cuda")).lower()
        if requested not in {"auto", "cpu", "cuda"}:
            raise ValueError("RAG_TEXT_DEVICE must be auto, cpu or cuda")
        if requested == "cpu":
            return "cpu"
        if not torch.cuda.is_available():
            if requested == "cuda":
                raise RuntimeError("CUDA requested but unavailable")
            return "cpu"
        return "cuda"

    # Được gọi bởi: rerank_pairs, inference_views.register_contract_rag
    def get(self, name, classification=False):
        """Lấy mô hình; chưa nạp thì giải phóng chỗ trên GPU rồi nạp."""
        import torch

        if self._device(torch) == "cuda":
            make_room(name, 0 if name in self.models else MODEL_BYTES)
        if name in self.models:
            network = self.models[name][1]
            device = self._device(torch)
            if str(network.device).split(":")[0] != device:
                network.to(device)
            return self.models[name]
        import torch
        from transformers import AutoTokenizer, AutoModel, AutoModelForSequenceClassification

        device = self._device(torch)
        factory = AutoModelForSequenceClassification if classification else AutoModel
        location = (os.getenv("BGE_MODEL_PATH", "") if not classification else "") or name
        options = dict(local_files_only=True, token=False)
        cache = os.getenv("BGE_LOCAL_CACHE", "")
        if cache:
            options["cache_dir"] = cache
        started = time.perf_counter()
        tokenizer = AutoTokenizer.from_pretrained(location, **options)
        paging_failure = os.getenv("RAG_STREAM_CHECKPOINTS", "0") == "1"
        if not paging_failure:
            try:
                network = factory.from_pretrained(
                    location,
                    use_safetensors=True,
                    torch_dtype=torch.float16 if device == "cuda" else torch.float32,
                    device_map={"": device},
                    **options,
                )
            except OSError as error:
                if "1455" not in str(error) and "paging file" not in str(error).lower():
                    raise
                paging_failure = True
        if paging_failure:
            import gc

            gc.collect()
            torch.cuda.empty_cache()
            print(
                json.dumps(
                    dict(event="text_model_load", model=name, status="retry_streamed_checkpoint")
                ),
                flush=True,
            )
            network = stream_checkpoint(factory, location, options, device, torch)
        network = network.eval().to(device)
        self.models[name] = (tokenizer, network)
        previous = self.loads.get(name, {})
        self.loads[name] = dict(
            count=previous.get("count", 0) + 1,
            load_ms=round((time.perf_counter() - started) * 1000),
            device=device,
        )
        return self.models[name]

    # Được gọi bởi: inference_views.register_contract_rag
    def park(self, except_name=None):
        """Nhường GPU cho bước đọc chữ.

        Free the GPU for OCR: text models and the kept GLiNER2 model."""
        from .gliner_identity_classifier import release_classifier

        release_classifier()
        self._park_text(except_name)

    # Được gọi bởi: make_room, TextModelRuntime.park
    def _park_text(self, except_name=None):
        """Chuyển mô hình văn bản sang RAM hoặc bỏ để nhường GPU.

        Keep weights in host memory during OCR/Docling; inference stays on CUDA."""
        if os.getenv("RAG_STREAM_CHECKPOINTS", "0") == "1":
            # Avoid copying inactive CUDA weights back into the exhausted Windows
            # paging pool. The next stage reloads existing weights in small reads.
            removed = False
            for name in list(self.models):
                if name != except_name:
                    del self.models[name]
                    removed = True
            if removed:
                import gc, torch

                gc.collect()
                torch.cuda.empty_cache()
            return
        moved = False
        for name, (_, network) in self.models.items():
            if name == except_name:
                continue
            if str(network.device).startswith("cuda"):
                network.to("cpu")
                moved = True
        if moved:
            import torch

            torch.cuda.empty_cache()

    # Được gọi bởi: inference_views.register_contract_rag
    def unload_all(self):
        """Gỡ mọi mô hình văn bản khỏi bộ nhớ."""
        from .gliner_identity_classifier import release_classifier

        release_classifier()
        if not self.models:
            return
        self.models.clear()
        import gc, torch

        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()

    # Được gọi bởi: inference_views.register_contract_rag
    def health(self):
        """Tình trạng các mô hình đã nạp, cho trang kiểm tra."""
        return dict(
            device_policy=os.getenv("RAG_TEXT_DEVICE", "cuda"),
            residency_policy="resident_until_memory_short"
            if os.getenv("RAG_STREAM_CHECKPOINTS", "0") == "1"
            else "resident_until_memory_short_then_weights_in_ram",
            loaded={name: str(model.device) for name, (_, model) in self.models.copy().items()},
            loads=dict(self.loads),
        )


# ========================================================================================
# CHẠY MÔ HÌNH theo lô và chấm điểm liên quan
# ========================================================================================


# Được gọi bởi: rerank_pairs, inference_views._bge_vectors
def model_inputs(batch, network):
    """Đưa dữ liệu vào cùng thiết bị với mô hình.

    Tokenizer tensors and weights must use the same device."""
    return {key: tensor.to(network.device) for key, tensor in batch.items()}


# Được gọi bởi: rerank_pairs, inference_views._add_text_routes
def run_batches(items, batch_size, operation, torch):
    """Chạy theo lô; hết bộ nhớ GPU thì chia lô nhỏ hơn.

    Retry CUDA OOM with smaller batches, preserving every item and its order."""
    result, offset = [], 0
    while offset < len(items):
        chunk = items[offset : offset + batch_size]
        try:
            values = operation(chunk)
        except torch.cuda.OutOfMemoryError:
            if batch_size == 1:
                raise
            batch_size = max(1, batch_size // 2)
            torch.cuda.empty_cache()
            continue
        result.extend(values)
        offset += len(chunk)
    return result


# Được gọi bởi: inference_views._add_text_routes
def rerank_pairs(runtime, pairs):
    """Chấm điểm nhiều cặp câu hỏi - đoạn văn.

    Mixed questions share a bounded GPU batch with OOM backoff."""
    import torch

    with gpu_stage(), torch.inference_mode():
        tokenizer, network = runtime.get("BAAI/bge-reranker-v2-m3", True)

        def score(chunk):
            inputs = tokenizer(
                chunk, padding=True, truncation=True, max_length=1024, return_tensors="pt"
            )
            return network(**model_inputs(inputs, network)).logits.view(-1).cpu().float().tolist()

        return run_batches(pairs, 4, score, torch)


# ========================================================================================
# TIẾN ĐỘ TRÍCH XUẤT cho thanh phần trăm trên giao diện
# ========================================================================================


logger = logging.getLogger("ai_extract.pipeline")

if not logger.handlers:
    try:
        stream = (
            open("/proc/1/fd/1", "a", encoding="utf-8", buffering=1)
            if Path("/.dockerenv").is_file() and os.getenv("A3_DOCKER_LOG_CONTAINER")
            else None
        )
    except OSError:
        stream = None
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)

logger.setLevel(logging.INFO)

logger.propagate = False

# Stages after the pages are read, in pipeline order; the progress bar spreads its last part over them.
LATER_STAGES = (
    "whole_document_entities",
    "pregraph_identity",
    "contract_clauses",
    "heading_hierarchy",
    "document_references",
    "related_passages",
    "dense_index",
    "neo4j_final",
    "neo4j_entities",
    "cross_document_links",
    "retrieval_index",
)
PAGE_SHARE = 70


# Được gọi bởi: save_progress, read_progress
def progress_path(run_id):
    """Đường dẫn tệp tiến độ của một lần trích xuất."""
    folder = Path(settings.MEDIA_ROOT) / "progress"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"run_{int(run_id)}.json"


# Được gọi bởi: PipelineProgress.emit
def save_progress(run_id, stage, event, fields):
    """Lưu bước hiện tại để hiện thanh tiến độ.

    The last stage of a run, for the progress bar; a failure to write never stops the extraction."""
    if not isinstance(run_id, int):
        return
    try:
        path = progress_path(run_id)
        state = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        state.update(stage=stage, event=event, updated_at=time.time())
        for key in ("page", "total_pages"):
            if isinstance(fields.get(key), int):
                state[key] = fields[key]
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(state), encoding="utf-8")
        os.replace(temporary, path)
    except Exception:
        # Also outside Django (the inference runtime logs progress too), where there is no media folder.
        pass


# Được gọi bởi: layout_service.get_extraction_status
def read_progress(run_id, status):
    """Đọc bước và phần trăm đã xong.

    {stage, percent} of a run: pages read take the first 70%, the stages after them the rest."""
    if status == "COMPLETED":
        return dict(stage="completed", percent=100)
    try:
        path = progress_path(run_id)
        state = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError, TypeError):
        state = {}
    stage = state.get("stage", "queued")
    if stage in LATER_STAGES:
        percent = PAGE_SHARE + (100 - PAGE_SHARE - 1) * LATER_STAGES.index(stage) / len(
            LATER_STAGES
        )
    elif state.get("total_pages"):
        percent = (
            PAGE_SHARE * min(state.get("page", 0), state["total_pages"]) / state["total_pages"]
        )
    else:
        percent = 0
    return dict(
        stage=stage,
        page=state.get("page"),
        total_pages=state.get("total_pages"),
        percent=round(percent),
    )


# Được gọi bởi: bulk_service._run_job,
#   contract_pipeline_service.LayoutExtractionService._extract_version,
#   contract_pipeline_service.LayoutExtractionService.index_dense,
#   layout_extractor._read_page_logged, layout_extractor.document_records,
#   layout_service.PageExtractionSession.__init__, layout_service.enrich_entity_graph
class PipelineProgress:
    """Ghi tiến độ của một lần trích xuất ra log và tệp."""

    def __init__(self, run_id):
        """Theo dõi tiến độ của một lần trích xuất."""
        value = str(run_id).removeprefix("contract_run_")
        self.run_id = int(value) if value.isdigit() else value

    # Được gọi bởi: PipelineProgress.stage,
    #   contract_pipeline_service.LayoutExtractionService._extract_version,
    #   contract_pipeline_service.LayoutExtractionService._resume_graph_publication,
    #   layout_service.PageExtractionSession._close_failed,
    #   layout_service.PageExtractionSession.fail_page,
    #   layout_service.PageExtractionSession.finalize_graph,
    #   layout_service.PageExtractionSession.process_page,
    #   layout_service.PageExtractionSession.start_page_image
    def emit(self, stage, event, **fields):
        """Ghi một sự kiện tiến độ ra log và tệp."""
        record = dict(run=self.run_id, stage=stage, event=event, **fields)
        level = (
            logging.ERROR if event == "failed" or fields.get("status") == "FAILED" else logging.INFO
        )
        if event == "completed_with_index_errors":
            level = logging.WARNING
        if (
            fields.get("status") in {"partial", "unavailable"}
            or event == "completed_with_source_warnings"
        ):
            level = logging.WARNING
        logger.log(level, "AI Extract %s", json.dumps(record, ensure_ascii=False))
        save_progress(self.run_id, stage, event, fields)

    # Được gọi bởi: contract_pipeline_service.LayoutExtractionService.index_dense,
    #   contract_pipeline_service._embed, layout_extractor._read_page_logged,
    #   layout_extractor.document_records, layout_service.PageExtractionSession._cleanup_and_link,
    #   layout_service.PageExtractionSession.process_page, layout_service._finalize_graph_stage,
    #   layout_service._index_dense_stage, layout_service._stage_document_references,
    #   layout_service._stage_entities, layout_service._stage_headings,
    #   layout_service._stage_identity, layout_service._stage_layout_references,
    #   layout_service._stage_reading, layout_service.build_related_passages,
    #   layout_service.enrich_entity_graph, layout_service.extract_clauses_stage,
    #   layout_service.extract_page_tables, layout_service.link_other_documents
    @contextmanager
    def stage(self, name, *, heartbeat_seconds=15, **fields):
        """Bao quanh một bước: báo bắt đầu, báo đang chạy định kỳ, báo xong kèm thời gian."""
        started = time.perf_counter()
        stopped = Event()
        result = dict(fields)
        self.emit(name, "started", **fields)

        def heartbeat():
            while not stopped.wait(heartbeat_seconds):
                self.emit(
                    name, "waiting", elapsed_s=round(time.perf_counter() - started, 1), **fields
                )

        worker = Thread(target=heartbeat, daemon=True, name="a3-progress")
        worker.start()
        try:
            yield result
        except BaseException as error:
            stopped.set()
            worker.join()
            self.emit(
                name,
                "failed",
                elapsed_s=round(time.perf_counter() - started, 2),
                error_type=type(error).__name__,
                **result,
            )
            raise
        else:
            stopped.set()
            worker.join()
            self.emit(
                name, "completed", elapsed_s=round(time.perf_counter() - started, 2), **result
            )
