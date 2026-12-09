"""WeKnora MCP 服务端：把 WeKnora REST/SSE 接口封装成 MCP 工具（stdio / streamable-http）。

背景：本部署 WeKnora **不提供原生 MCP 端点**（2026-12-03 实测 `/mcp` 带 key → 404），
因此由本仓库做「REST → MCP」薄封装。工具定义与返回契约放在 `mcp_core.py`（KB 无关），
本文件只负责**把 WeKnora 后端接进去**；本地 KB 的同构封装见 `mcp_local.py`。

工具（客户端侧形如 `mcp__weknora__<tool>`）：
  weknora_list_knowledge_bases / weknora_search / weknora_chat /
  weknora_list_documents / weknora_get_chunk / weknora_health

运行：
    uv run python -m kb.mcp_server                      # stdio
    uv run python -m kb.mcp_server --transport streamable-http --port 8765
    uv run python -m kb.mcp_server --list-tools         # 只打印工具名
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
from typing import Any

from .mcp_core import build_server, citations, tool_names_for
from .weknora import WeknoraKB

try:  # 独立运行时也加载配置（仓库根 .env 或 docker/.env，幂等）
    from dotenv import load_dotenv

    from src.harness.paths import ENV_PATH

    load_dotenv(ENV_PATH)
except ImportError:  # pragma: no cover
    pass

DEFAULT_KB_ID = os.getenv("WEKNORA_KB_ID") or None
DEFAULT_TOP_K = int(os.getenv("WEKNORA_MCP_TOP_K", "5"))
TOOL_NAMES = tool_names_for("weknora")

INSTRUCTIONS = """WeKnora（军团知识平台）在线知识库工具。

- 这是一个**中文技术文档**知识库（华为智算集群/Atlas 系列硬件、组网、推理调优）。
- 回答事实性问题时：先用 weknora_search 或直接 weknora_chat 取证据，
  回答中必须保留 references 里的标题与出处（citations）作为依据。
- 未指定知识库时使用默认库（WEKNORA_KB_ID）；可用 weknora_list_knowledge_bases 查看全部库。
- 若检索命中为 0 或分数很低，应如实说明「知识库中未找到依据」，不要编造。
"""


class WeknoraBackend:
    """MCP 层所需的后端契约实现（见 mcp_core.KBBackend）。"""

    backend = "weknora"

    def __init__(self, default_kb_id: str | None = None, default_top_k: int = DEFAULT_TOP_K):
        self.default_kb_id = default_kb_id
        self.default_top_k = default_top_k

    # 每次调用按最新 kb_id 构造适配器，避免多库场景串库
    def _kb(self, kb_id: str | None = None) -> WeknoraKB:
        return WeknoraKB(kb_id=kb_id or self.default_kb_id or "")

    @property
    def kb_id(self) -> str | None:
        return self.default_kb_id

    def list_kbs(self) -> list[dict]:
        data = self._kb()._request("GET", "/api/v1/knowledge-bases?page=1&page_size=100")
        return [
            {
                "id": r.get("id"),
                "name": r.get("name"),
                "type": r.get("type"),
                "knowledge_count": r.get("knowledge_count"),
                "capabilities": r.get("capabilities"),
            }
            for r in (data.get("data") or [])
        ]

    def search_rows(self, query: str, limit: int, kb_id: str | None) -> dict:
        kb = self._kb(kb_id)
        body: dict[str, Any] = {"query": query}
        if kb.kb_id:
            body["knowledge_base_ids"] = [kb.kb_id]
        # 实测：knowledge-search 不认 page_size（固定返 9 条，由 rerank 决定），故客户端截断
        data = kb._request("POST", "/api/v1/knowledge-search", body)
        rows = data.get("data") or []
        hits = [
            {
                "id": r.get("id"),
                "score": r.get("score"),
                "match_type": r.get("match_type"),
                "title": r.get("knowledge_title") or r.get("knowledge_filename"),
                "content": r.get("content") or "",
                "matched_content": r.get("matched_content") or "",
                "citations": citations(r, "weknora"),
            }
            for r in rows[:limit]
        ]
        rerank = (data.get("meta") or {}).get("rerank") or {}
        return {
            "query": query,
            "kb_id": kb.kb_id,
            "requested": limit,
            "server_returned": len(rows),
            "count": len(hits),
            "hits": hits,
            "note": None if len(rows) <= limit else
            f"服务端固定返回 {len(rows)} 条（该接口不支持 page_size），已截断为 {len(hits)} 条。",
            "rerank": {k: rerank.get(k) for k in
                       ("applied", "outcome", "top_score", "candidate_count", "result_count")},
        }

    def qa(self, question: str, kb_id: str | None) -> dict:
        return self._kb(kb_id).qa(question)

    def list_documents(self, limit: int, kb_id: str | None) -> dict:
        kb = self._kb(kb_id)
        if not kb.kb_id:
            raise ValueError("缺少 kb_id（先用 weknora_list_knowledge_bases 取 id）")
        data = kb._request(
            "GET", f"/api/v1/knowledge-bases/{kb.kb_id}/knowledge?page=1&page_size={limit}"
        )
        return {
            "kb_id": kb.kb_id,
            "total": data.get("total"),
            "documents": [
                {"id": r.get("id"), "title": r.get("title") or r.get("file_name"),
                 "parse_status": r.get("parse_status")}
                for r in (data.get("data") or [])[:limit]
            ],
        }

    def get_chunk(self, chunk_id: str, kb_id: str | None) -> dict:
        kb = self._kb(kb_id)
        paths = [f"/api/v1/chunks/{chunk_id}", f"/api/v1/knowledge-chunks/{chunk_id}"]
        if kb.kb_id:
            paths = [f"/api/v1/knowledge-bases/{kb.kb_id}/chunks/{chunk_id}"] + paths
        last: Exception | None = None
        for path in paths:
            try:
                row = kb._request("GET", path).get("data") or {}
                return {"found": True, "chunk_id": chunk_id, "endpoint": path,
                        "title": row.get("knowledge_title") or row.get("title"),
                        "content": row.get("content") or row.get("matched_content") or "",
                        "citations": citations(row, "weknora")}
            except urllib.error.HTTPError as exc:
                last = exc
                if exc.code not in (404, 405):
                    raise
        return {"found": False, "http_status": getattr(last, "code", None),
                "detail": "该部署未暴露单块读取接口（已试 " + ", ".join(paths) + "）",
                "hint": "改用 kb_search 的 content，或 kb_chat 返回的 references。"}

    def health(self) -> dict:
        kb = self._kb()
        kb._request("GET", "/api/v1/knowledge-bases?page=1&page_size=1")
        return {"backend": self.backend, "base_url": kb.base_url, "auth_header": kb.auth_header,
                "auth": "ok", "default_kb_id": kb.kb_id,
                "note": "本部署无 /health；此调用成功即代表 REST 链路与鉴权均正常。"}


server = build_server(
    WeknoraBackend(),
    name="weknora",
    title="WeKnora 知识库",
    tool_prefix="weknora",
    instructions=INSTRUCTIONS,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m kb.mcp_server",
                                     description="WeKnora MCP 服务端（REST → MCP 薄封装）")
    parser.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    parser.add_argument("--host", default=os.getenv("WEKNORA_MCP_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("WEKNORA_MCP_PORT", "8765")))
    parser.add_argument("--list-tools", action="store_true", help="打印工具名后退出（不启动服务）")
    args = parser.parse_args(argv)

    if args.list_tools:
        print(json.dumps(list(TOOL_NAMES), ensure_ascii=False))
        return 0

    if not os.getenv("WEKNORA_BASE_URL") or not os.getenv("WEKNORA_API_KEY"):
        print("[weknora-mcp] 缺少 WEKNORA_BASE_URL / WEKNORA_API_KEY（见 .env）", file=sys.stderr)
        return 2

    if args.transport == "stdio":
        server.run("stdio")
    else:
        server.run("streamable-http", host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
