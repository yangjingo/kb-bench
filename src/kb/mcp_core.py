"""KB 无关的 MCP 服务端封装：一份工具定义，同时服务 WeKnora（远程 QA 型）与本地 KB（检索型）。

背景：WeKnora 本部署**没有原生 MCP 端点**（2026-12-03 实测 `/mcp` 带 key → 404），
且本仓库同时持有本地知识库（`knowledge/kb/<kb>/chunks.jsonl`），因此把「KB 能力 → MCP 工具」
抽成一层与后端无关的薄封装，由 `mcp_server.py`（WeKnora）与 `mcp_local.py`（本地 KB）各自注入后端。

工具语义在两后端之间**刻意保持同构**（名字/入参/出参契约一致），差异仅在数据来源：
- 本地 KB 的「库」= `knowledge/kb/` 下的一个目录；「文档」= 白皮书章节；
- WeKnora 的「库」= 空间内知识库；「文档」= 入库文件。

返回契约：成功 `{"ok": true, ...}`；失败 `{"ok": false, "error": {"http_status", "detail", "hint"}}`，
失败必带可操作 hint，**永不返回假成功**。
"""

from __future__ import annotations

import time
import urllib.error
from typing import Any, Protocol

from mcp.server.mcpserver import MCPServer

TOOL_NAMES = (
    "kb_list_knowledge_bases",
    "kb_search",
    "kb_chat",
    "kb_list_documents",
    "kb_get_chunk",
    "kb_health",
)


class KBBackend(Protocol):
    """MCP 层所需的最小后端契约（WeKnora 与本地 KB 均已实现）。"""

    backend: str
    kb_id: str | None

    def list_kbs(self) -> list[dict]: ...
    def search_rows(self, query: str, limit: int, kb_id: str | None) -> dict: ...
    def qa(self, question: str, kb_id: str | None) -> dict: ...
    def list_documents(self, limit: int, kb_id: str | None) -> dict: ...
    def get_chunk(self, chunk_id: str, kb_id: str | None) -> dict: ...
    def health(self) -> dict: ...


# ---------------------------------------------------------------- 错误与返回

def error_info(exc: Exception) -> dict[str, Any]:
    """把异常映射成可操作的结构（对应 docs/weknora.md §7.2 速查表）。"""
    if isinstance(exc, urllib.error.HTTPError):
        try:
            raw = exc.read().decode("utf-8", "replace")[:400]
        except Exception:  # noqa: BLE001
            raw = ""
        hint = {
            401: "鉴权失败：确认 X-API-Key 有效；本部署不支持 Bearer。",
            403: "无权限：key 缺少 chat/retrieve capability，或该库不在 key 的作用域内。",
            404: "路径不存在：检查 BASE_URL 与接口路径；WeKnora 无原生 /mcp 端点。",
            400: "参数错误：knowledge-chat 字段名是 query，不是 content。",
        }.get(exc.code, "见 docs/weknora.md §7.2 错误速查表。")
        return {"http_status": exc.code, "detail": raw, "hint": hint}
    text = f"{type(exc).__name__}: {exc}"
    lowered = text.lower()
    hint = "见 docs/weknora.md §7.2。"
    if "timed out" in lowered or "timeout" in lowered:
        hint = "超时：内网链路慢或走了代理，确认 NO_PROXY 覆盖目标域名。"
    elif "certificate" in lowered or "ssl" in lowered:
        hint = "TLS/证书问题：本机证书链或 Windows Schannel。"
    elif "getaddrinfo" in lowered or "name or service" in lowered:
        hint = "DNS 解析失败：确认 VPN / 内网 DNS。"
    elif "filenotfound" in lowered.replace(" ", "") or "no such file" in lowered:
        hint = "本地 KB 路径不存在：检查 KB_MCP_ROOT 与 knowledge/kb/<kb>/chunks.jsonl。"
    elif "insufficient_lm" in lowered or "verify_lm" in lowered:
        hint = "本地 KB 的 qa() 需要 VERIFY_LM_* 配置（.env）。"
    return {"http_status": None, "detail": text[:400], "hint": hint}


def ok(**payload: Any) -> dict[str, Any]:
    return {"ok": True, **payload}


def fail(exc: Exception) -> dict[str, Any]:
    return {"ok": False, "error": error_info(exc)}


def citations(row: dict[str, Any], backend: str) -> list[dict[str, Any]]:
    """把后端定位信息压平成统一出处结构（pdf 页 / sheet 行列 / md 章节）。"""
    if backend == "local":
        locs = row.get("citations") or []
    else:
        locs = row.get("source_locators") or []
    out: list[dict[str, Any]] = []
    for loc in locs:
        if not isinstance(loc, dict):
            continue
        kind = loc.get("type")
        item: dict[str, Any] = {"type": kind}
        if kind == "pdf":
            item.update(page=loc.get("page"), bbox=loc.get("bbox"))
        elif kind == "sheet":
            item.update(sheet=loc.get("sheet"), row_start=loc.get("row_start"),
                        row_end=loc.get("row_end"))
        elif kind == "md":
            item.update(chapter=loc.get("chapter"), chapter_title=loc.get("chapter_title"),
                        section=loc.get("section"))
        else:
            item.update(start=loc.get("start_offset") or loc.get("start_at"),
                        end=loc.get("end_offset") or loc.get("end_at"))
        if loc.get("quote"):
            item["quote"] = loc["quote"]
        out.append(item)
    return out


# ---------------------------------------------------------------- 服务构建

def build_server(backend: KBBackend, *, name: str, title: str, tool_prefix: str,
                 instructions: str, version: str = "0.2.0") -> MCPServer:
    """按后端构建一个 MCP 服务；工具名统一 `<tool_prefix>_<verb>`。"""
    server = MCPServer(name=name, title=title, version=version, instructions=instructions)

    def t(verb: str) -> str:
        return f"{tool_prefix}_{verb}"

    @server.tool(name=t("list_knowledge_bases"),
                 description="列出可见知识库（id/名称/条目数）。本调用同时充当连通性探针。")
    def list_knowledge_bases() -> dict[str, Any]:
        try:
            rows = backend.list_kbs()
            return ok(backend=backend.backend, count=len(rows), knowledge_bases=rows)
        except Exception as exc:  # noqa: BLE001
            return fail(exc)

    @server.tool(name=t("search"),
                 description="纯检索（不生成回答）：返回命中片段与可核验出处。"
                             "适合先判断「库里有没有这条事实」，或做检索命中率评测。")
    def search(query: str, max_results: int = 5, kb_id: str | None = None) -> dict[str, Any]:
        if not query or not query.strip():
            return {"ok": False, "error": {"http_status": None, "detail": "query 不能为空",
                                           "hint": "传入检索问题。"}}
        try:
            data = backend.search_rows(query, max(1, int(max_results)), kb_id)
            data["backend"] = backend.backend
            return ok(**data)
        except Exception as exc:  # noqa: BLE001
            return fail(exc)

    @server.tool(name=t("chat"),
                 description="端到端问答：返回 answer 与 evidence references。"
                             "本地 KB 为「检索 + LLM 基于片段作答」，证据不足会返回 INSUFFICIENT。")
    def chat(question: str, kb_id: str | None = None,
             max_references: int = 10) -> dict[str, Any]:
        if not question or not question.strip():
            return {"ok": False, "error": {"http_status": None, "detail": "question 不能为空",
                                           "hint": "传入要问的问题。"}}
        started = time.perf_counter()
        out = backend.qa(question, kb_id)
        elapsed = round(time.perf_counter() - started, 2)
        if out.get("error"):
            raw = str(out["error"])
            status = None
            if raw.startswith("HTTP "):
                try:
                    status = int(raw.split()[1].rstrip(":"))
                except (IndexError, ValueError):
                    status = None
            return {"ok": False, "elapsed_s": elapsed,
                    "error": {"http_status": status, "detail": raw,
                              "hint": "见 docs/weknora.md §7.2 错误速查表。"}}
        refs = out.get("reference_texts") or []
        ids = out.get("chunk_ids") or []
        answer = out.get("answer", "")
        return ok(backend=backend.backend, question=question, kb_id=kb_id or backend.kb_id,
                  answer=answer, answer_chars=len(answer),
                  insufficient="INSUFFICIENT" in answer.upper(),
                  reference_count=len(refs),
                  references=[{"id": i, "text": r[:800]} for i, r in zip(ids, refs)][:max_references],
                  elapsed_s=elapsed)

    @server.tool(name=t("list_documents"),
                 description="列出知识库中的文档/章节。本地 KB 为白皮书章节；"
                             "远程 KB 为入库文件（含 parse_status，failed/cancelled 不参与检索）。")
    def list_documents(kb_id: str | None = None, limit: int = 20,
                       status_filter: str | None = None) -> dict[str, Any]:
        try:
            data = backend.list_documents(max(1, int(limit)), kb_id)
            docs = data.get("documents") or []
            if status_filter:
                docs = [d for d in docs if d.get("parse_status") == status_filter]
            data["documents"] = docs
            data["returned"] = len(docs)
            data["backend"] = backend.backend
            return ok(**data)
        except Exception as exc:  # noqa: BLE001
            return fail(exc)

    @server.tool(name=t("get_chunk"),
                 description="按 chunk id 取回片段原文，用于把回答引用溯源到原文。")
    def get_chunk(chunk_id: str, kb_id: str | None = None) -> dict[str, Any]:
        if not chunk_id:
            return {"ok": False, "error": {"http_status": None, "detail": "chunk_id 不能为空",
                                           "hint": "从 search/chat 的结果里取 id。"}}
        try:
            data = backend.get_chunk(chunk_id, kb_id)
            data["backend"] = backend.backend
            return ok(**data) if data.get("found") else {
                "ok": False, "backend": backend.backend,
                "error": {"http_status": data.get("http_status"), "detail": data["detail"],
                          "hint": data.get("hint", "见 docs/weknora.md。")}}
        except Exception as exc:  # noqa: BLE001
            return fail(exc)

    @server.tool(name=t("health"),
                 description="连通性 / 依赖自检：远程验证 BASE_URL 与 API Key；"
                             "本地验证 chunks.jsonl 与 qa() 所需模型是否就绪。")
    def health() -> dict[str, Any]:
        started = time.perf_counter()
        try:
            data = backend.health()
            return ok(**data, elapsed_s=round(time.perf_counter() - started, 2))
        except Exception as exc:  # noqa: BLE001
            return fail(exc)

    return server


def tool_names_for(prefix: str) -> tuple[str, ...]:
    """`kb_search` + prefix="weknora" → `weknora_search`；供产线脚本/文档核对。"""
    return tuple(n.replace("kb_", f"{prefix}_", 1) for n in TOOL_NAMES)
