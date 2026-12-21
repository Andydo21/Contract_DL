"""Chương trình FastAPI của máy GPU (cổng 8010). Bật bằng startup/start-a3-inference.ps1."""

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import JSONResponse

# Đọc .env trước khi nạp các mô-đun mô hình, vì chúng đọc cấu hình từ biến môi trường.
load_dotenv(Path(__file__).resolve().parents[2] / ".env")
if os.getenv("BGE_HOST_CACHE"):
    os.environ.setdefault("BGE_LOCAL_CACHE", os.environ["BGE_HOST_CACHE"])

from ai.ai_extract.services import inference_service  # noqa: E402
from ai.ai_extract.services.inference_runtime_service import (  # noqa: E402
    configure_gateway_logging,
    configure_idle_model_cleanup,
)
from ai.ai_extract.views import inference_views  # noqa: E402

logger = logging.getLogger("uvicorn.error")


@asynccontextmanager
async def lifespan(app):
    """Chạy một lần khi bật chương trình: cài ghi log và hẹn giờ dọn mô hình không dùng."""
    configure_gateway_logging()
    seconds = float(os.getenv("RAG_IDLE_UNLOAD_SECONDS", "120"))
    configure_idle_model_cleanup(inference_service.release_idle_models, seconds)
    yield


app = FastAPI(title="Contract Guard AI - máy GPU", lifespan=lifespan)
app.include_router(inference_views.router)


@app.exception_handler(ValueError)
def invalid_request(request, error):
    """Dữ liệu gửi lên không dùng được."""
    logger.warning("%s: %s", request.url.path, error, exc_info=error)
    return JSONResponse({"detail": str(error)}, status_code=422)


@app.exception_handler(TimeoutError)
def gpu_busy(request, error):
    """GPU đang bận; bên gọi chờ rồi gửi lại."""
    logger.warning("%s: %s", request.url.path, error, exc_info=error)
    return JSONResponse({"detail": str(error)}, status_code=503, headers={"Retry-After": "30"})


@app.exception_handler(Exception)
def model_failed(request, error):
    """Mô hình lỗi; uvicorn tự ghi chi tiết lỗi vào log."""
    return JSONResponse({"detail": f"{type(error).__name__}: {error}"}, status_code=503)
