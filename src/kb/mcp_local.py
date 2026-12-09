"""本地 KB MCP 服务端：把 `knowledge/kb/<kb>/chunks.jsonl` 封装成**与 WeKnora 同构**的 MCP 工具。

对标 `mcp_server.py`（WeKnora）而做，工具定义与返回契约共用 `mcp_core.py`，因此
客户端在「本地 KB」与「远程 WeKnora」之间切换时**无需改调用代码**，差异只在数据来源：

| 概念 | 本地 KB | WeKnora |
|---|---|---|
| 库（kb） | `knowledge/kb/` 下的一个目录 | 空间内知识库 |
| 文档 / 章节 | 白皮书章节（manifest.json） | 入库文件（含 parse_status） |
| 检索 | bigram 确定性打分 | 关键词 + 向量 + rerank |
| 问答 | 检索片段 → LLM 作答（INSUFFICIENT 诚实拒答） | 服务端 Agent 端到端 SSE |

工具名前缀 `local`：`local_list_knowledge_bases / local_search / local_chat /
local_list_documents / local_get_chunk / local_health`。

运行：
    uv run python -m kb.mcp_local                       # stdio
    uv run python -m kb.mcp_local --list-kbs            # 列出可用本地库
    uv run python -m kb.mcp_local --transport streamable-http --port 8766

环境变量：KB_MCP_ROOT（默认 <项目>/knowledge/kb）、KB_MCP_KB（默认库名）、
KB_MCP_TOP_K（检索默认条数）。本地 KB 的 chat 需要 VERIFY_LM_*（.env）。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .local_index import KBIndex
from .mcp_core import build_server, citations, tool_names_for

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover
    pass

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ROOT = Path(os.getenv("KB_MCP_ROOT", str(PROJECT_ROOT / "knowledge" / "kb")))
TOOL_NAMES = tool_names_for("local")

INSTRUCTIONS = """本地知识库工具（仓库内 `knowledge/kb/` 下的文档块索引）。

- 与 WeKnora 工具同构：list_knowledge_bases / search / chat / list_documents / get_chunk / health。
- search 为确定性 bigram 打分，适合「库里有没有这条事实」的快速判定；
  chat 会基于检索片段调用 LLM 作答，证据不足时返回 INSUFFICIENT，此时不要编造。
- 回答须保留 citations 里的章节定位作为出处。
"""


class LocalBackend:
    """把 KBIndex（检索型 + 可选 QA 型）适配成 MCP 后端契约。"""

    backend = "local"

    def __init__(self, root: str | Path = DEFAULT_ROOT, default_kb: str | None = None,
                 default_top_k: int | None = None):
        self.root = Path(root)
        self.default_kb = default_kb or os.getenv("KB_MCP_KB") or None
        self.default_top_k = default_top_k or int(os.getenv("KB_MCP_TOP_K", "5"))
        self._cache: dict[str, KBIndex] = {}

    # ---------- 库解析 ----------
    def available(self) -> list[str]:
        if not self.root.exists():
            return []
        return sorted(p.parent.name for p in self.root.glob("*/chunks.jsonl"))

    @property
    def kb_id(self) -> str | None:
        if self.default_kb:
            return self.default_kb
        names = self.available()
        return names[0] if names else None

    def _index(self, kb_id: str | None = None) -> KBIndex:
        name = kb_id or self.kb_id
        if not name:
            raise FileNotFoundError(f"本地 KB 目录为空：{self.root}")
        if name not in self._cache:
            root = self.root / name
            if not (root / "chunks.jsonl").exists():
                raise FileNotFoundError(
                    f"本地 KB 不存在：{root / 'chunks.jsonl'}（可用：{self.available()}）")
            self._cache[name] = KBIndex(root)
        return self._cache[name]

    # ---------- 后端契约 ----------
    def list_kbs(self) -> list[dict]:
        out = []
        for name in self.available():
            idx = self._index(name)
            out.append({"id": name, "name": idx.doc_title, "type": "local",
                        "knowledge_count": len(idx.chunks), "chapters": len(idx.chapters())})
        return out

    def search_rows(self, query: str, limit: int, kb_id: str | None) -> dict:
        idx = self._index(kb_id)
        hits = idx.search(query, top_k=limit)
        return {
            "query": query,
            "kb_id": idx.kb_id,
            "requested": limit,
            "server_returned": len(hits),
            "count": len(hits),
            "hits": [
                {
                    "id": h["id"],
                    "score": h["score"],
                    "match_type": "bigram",
                    "title": idx.doc_title,
                    "content": h["text"],
                    "citations": citations({"citations": idx.citations(h["id"])}, "local"),
                }
                for h in hits
            ],
        }

    def qa(self, question: str, kb_id: str | None) -> dict:
        return self._index(kb_id).qa(question, top_k=self.default_top_k)

    def list_documents(self, limit: int, kb_id: str | None) -> dict:
        idx = self._index(kb_id)
        chapters = idx.chapters()
        return {
            "kb_id": idx.kb_id,
            "total": len(chapters),
            "documents": [
                {"id": c.get("no"), "title": c.get("title"), "parse_status": "completed",
                 "chunk_count": c.get("chunk_count")}
                for c in chapters[:limit]
            ],
        }

    def get_chunk(self, chunk_id: str, kb_id: str | None) -> dict:
        idx = self._index(kb_id)
        c = idx.get(chunk_id)
        if not c:
            return {"found": False, "http_status": None,
                    "detail": f"本地 KB {idx.kb_id} 中没有块 {chunk_id}",
                    "hint": "用 local_search 结果里的 id；块名形如 ch3-021。"}
        return {"found": True, "chunk_id": chunk_id, "title": idx.doc_title,
                "content": c.get("text", ""), "chars": c.get("chars"),
                "citations": citations({"citations": idx.citations(chunk_id)}, "local")}

    def health(self) -> dict:
        names = self.available()
        idx = self._index() if names else None
        lm_ready = bool(idx and idx._lm_client() is not None) if idx else False
        return {
            "backend": self.backend,
            "root": str(self.root),
            "kb_count": len(names),
            "default_kb_id": self.kb_id,
            "chunks": len(idx.chunks) if idx else 0,
            "search": "ok" if idx else "no_kb",
            "qa_lm_ready": lm_ready,
            "note": "qa_lm_ready=false 时 local_chat 会显式报错；配置 VERIFY_LM_* 后可用。",
        }


server = build_server(
    LocalBackend(),
    name="local-kb",
    title="本地知识库",
    tool_prefix="local",
    instructions=INSTRUCTIONS,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m kb.mcp_local",
                                     description="本地 KB MCP 服务端（与 WeKnora 同构）")
    parser.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    parser.add_argument("--host", default=os.getenv("KB_MCP_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("KB_MCP_PORT", "8766")))
    parser.add_argument("--list-kbs", action="store_true", help="列出可用本地 KB 后退出")
    parser.add_argument("--list-tools", action="store_true", help="打印工具名后退出")
    args = parser.parse_args(argv)

    if args.list_kbs:
        print(json.dumps(LocalBackend().available(), ensure_ascii=False))
        return 0
    if args.list_tools:
        print(json.dumps(list(TOOL_NAMES), ensure_ascii=False))
        return 0

    if not LocalBackend().available():
        print(f"[local-mcp] 未找到本地 KB：{DEFAULT_ROOT}/*/chunks.jsonl", file=sys.stderr)
        return 2

    if args.transport == "stdio":
        server.run("stdio")
    else:
        server.run("streamable-http", host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
