import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from anyio import to_thread

from .api import router
from .db import Base, engine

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
    return resp

app.include_router(router)


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}


@app.on_event("startup")
def _create_tables() -> None:
    Base.metadata.create_all(engine)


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
        fp = os.path.normpath(os.path.join(DIST, full_path))
        if fp.startswith(os.path.abspath(DIST)) and os.path.isfile(fp):
            return FileResponse(fp)
        return FileResponse(os.path.join(DIST, "index.html"), headers={"Cache-Control": "no-store"})
