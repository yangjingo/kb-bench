import os
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from anyio import to_thread

from .api import router
from .auth import router as auth_router
from .dataset_import import router as dataset_import_router
from .dataset_service import register_demo_dataset
from .db import Base, SessionLocal, engine
from .evaluation_admission import queue_limits
from .datasets_api import router as datasets_router
from .evaluation_api import router as evaluation_router
from .operations_api import router as operations_router
from .runs_api import router as runs_router
from .submissions_api import router as submissions_router
from .verify_lm_api import router as verify_lm_router

app = FastAPI(title="KB-Bench API", version="0.1.0")

# dev：vite(5173) 跨域访问；prod：同源托管，不需要
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# JSON 响应压缩（榜单 payload ~8KB → ~2KB）
app.add_middleware(GZipMiddleware, minimum_size=1024)


@app.middleware("http")
async def _cache_headers(request, call_next):
    """哈希命名的构建产物 → 一年强缓存；SPA 入口 → 协商缓存，保证发版即见。"""
    resp = await call_next(request)
    if request.url.path.startswith("/assets/"):
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    elif request.url.path.startswith(("/api/auth/", "/api/v1/admin/", "/api/v1/mlflow/", "/api/v2/submissions")):
        resp.headers["Cache-Control"] = "private, no-store"
    return resp

app.include_router(router)
app.include_router(auth_router)
app.include_router(dataset_import_router)
app.include_router(verify_lm_router)
app.include_router(evaluation_router)
app.include_router(datasets_router)
app.include_router(runs_router)
app.include_router(submissions_router)
app.include_router(operations_router)


def _api_error(status, code, message, details=None, headers=None):
    request_id = "req_" + uuid4().hex
    return JSONResponse(
        {"error": {"code": code, "message": message, "retryable": status in {429, 502, 503, 504},
                   "details": details or {}}, "request_id": request_id},
        status_code=status, headers={**(headers or {}), "X-Request-ID": request_id},
    )


@app.exception_handler(StarletteHTTPException)
async def _evaluation_http_error(request: Request, exc: StarletteHTTPException):
    if not request.url.path.startswith(("/api/v2/", "/api/auth/")):
        return await http_exception_handler(request, exc)
    if isinstance(exc.detail, dict):
        return _api_error(exc.status_code, exc.detail["code"], exc.detail["message"], headers=exc.headers)
    return _api_error(exc.status_code, "HTTP_ERROR", str(exc.detail), headers=exc.headers)


@app.exception_handler(RequestValidationError)
async def _evaluation_validation_error(request: Request, exc: RequestValidationError):
    if not request.url.path.startswith(("/api/v2/", "/api/auth/")):
        return await request_validation_exception_handler(request, exc)
    fields = [{"location": item["loc"], "code": item["type"]} for item in exc.errors()]
    return _api_error(422, "INVALID_REQUEST", "请求字段未通过校验", {"fields": fields})


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}


@app.on_event("startup")
def _create_tables() -> None:
    queue_limits()
    Base.metadata.create_all(engine)
    # 任务 03 已建过 mlflow_run_claims 的旧库需要补列；create_all 不会改已有表。
    with engine.begin() as connection:
        columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(mlflow_run_claims)")}
        if columns and "owner" not in columns:
            connection.exec_driver_sql("ALTER TABLE mlflow_run_claims ADD COLUMN owner VARCHAR(64)")
        if columns and "pending_since" not in columns:
            connection.exec_driver_sql("ALTER TABLE mlflow_run_claims ADD COLUMN pending_since FLOAT")
    with SessionLocal() as db:
        register_demo_dataset(db)


@app.on_event("startup")
async def _enlarge_threadpool() -> None:
    # 被弃置的 SSE 流会占住线程直至上游超时；扩容线程池避免拖垮其他请求
    to_thread.current_default_thread_limiter().total_tokens = 100


# prod：托管前端构建产物（web/frontend/dist），单进程单端口上线
DIST = os.path.join(os.path.dirname(__file__), "..", "..", "frontend", "dist")
if os.path.isdir(DIST):
    app.mount("/assets", StaticFiles(directory=os.path.join(DIST, "assets")), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str) -> FileResponse:
        """SPA 兜底：静态文件存在则返回，否则回 index.html（前端路由接管）。"""
        if full_path == "api" or full_path.startswith("api/"):
            raise StarletteHTTPException(status_code=404)
        fp = os.path.normpath(os.path.join(DIST, full_path))
        if fp.startswith(os.path.abspath(DIST) + os.sep) and os.path.isfile(fp):
            return FileResponse(fp)
        if full_path.endswith(".md") or full_path == "downloads" or full_path.startswith("downloads/"):
            raise StarletteHTTPException(status_code=404)
        return FileResponse(os.path.join(DIST, "index.html"), headers={"Cache-Control": "no-store"})
