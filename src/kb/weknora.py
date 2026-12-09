"""WeKnora（军团知识平台）远程知识库适配器（统一 KB 层 · QA 型）。

与 local_index.KBIndex 并列的 KB 形态：端到端问答服务，评测线② e2e 被测。
链路：POST /sessions → POST /knowledge-chat/{sid}（SSE）→ 拼 answer + 收集 references，
评测后清理会话消息（上下文零污染）。

配置（根目录 .env）：WEKNORA_BASE_URL / WEKNORA_API_KEY / WEKNORA_AUTH_HEADER / WEKNORA_KB_ID
调用文档：docs/weknora.md。接口字段以上游 Tencent/WeKnora 为准，
内网冒烟（网络恢复后）如发现字段差异，只改本文件。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.request

from .base import BaseKB

try:  # 独立使用时也自动加载配置（仓库根 .env 或 docker/.env，幂等）
    from dotenv import load_dotenv

    from src.harness.paths import ENV_PATH

    load_dotenv(ENV_PATH)
except ImportError:  # pragma: no cover
    pass


KB_TAG_RE = re.compile(r"<kb\b[^>]*/>", re.IGNORECASE)


def consume_sse(lines, result: dict) -> None:
    """纯函数：SSE 帧流 → 填充 result（answer/chunk_ids/reference_texts/error）。

    帧格式（上游 docs）：`data: {"response_type": ..., "content": ..., "done": ...}`，
    references 事件携带 knowledge_references[]（content/quote/source_locators）。
    内部部署实测事件序列：agent_query → tool_call/tool_result → references → thinking → answer → complete。

    两处上游差异（2026-12-03 实测）：
    - SSE 帧以 `event:message` 行开头（仅过滤 `data:` 行的逻辑天然兼容）；
    - answer 的 content 是 Markdown 增量，内嵌 `<kb doc=... chunk_id=... />` 引用标记，
      评测打分前需剥掉。
    独立成函数便于离线单测（无需真实服务）。
    """
    ans_parts: list[str] = []
    refs: list[str] = []
    ref_ids: list[str] = []
    for raw in lines:
        line = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
        line = line.rstrip("\r\n")
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if not payload:
            continue
        try:
            ev = json.loads(payload)
        except json.JSONDecodeError:
            continue
        rt = ev.get("response_type")
        if rt == "answer":
            ans_parts.append(ev.get("content") or "")
        elif rt == "references":
            for r in ev.get("knowledge_references") or []:
                text = r.get("content") or r.get("quote") or ""
                if text:
                    refs.append(text)
                    # 原生 chunk id 优先（可被知识库内部引用）；缺失时退化为短哈希
                    rid = r.get("id") or r.get("sub_chunk_id") or ""
                    ref_ids.append(str(rid) if rid else "")
        elif rt == "error" and ev.get("done"):
            result["error"] = str(ev.get("content") or "stream error")[:160]
    result["answer"] = KB_TAG_RE.sub("", "".join(ans_parts)).strip()
    # 证据 id：优先用服务端原生 id；缺失时退化为引用原文的稳定短哈希（仍可用于去重/溯源）
    result["chunk_ids"] = [
        rid or "wk:" + hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]
        for rid, text in zip(ref_ids, refs)
    ] + ["wk:" + hashlib.sha1(t.encode("utf-8")).hexdigest()[:12] for t in refs[len(ref_ids):]]
    result["reference_texts"] = refs


class WeknoraKB(BaseKB):
    """WeKnora REST 适配器：qa() 端到端 + search() 纯检索（best-effort）。"""

    name = "weknora"
    kind = "qa"

    def __init__(
        self,
        base_url: str = "",
        api_key: str = "",
        auth_header: str = "",
        kb_id: str = "",
        timeout: int = 120,
    ):
        self.base_url = (base_url or os.getenv("WEKNORA_BASE_URL", "")).rstrip("/")
        self.api_key = api_key or os.getenv("WEKNORA_API_KEY", "")
        self.auth_header = auth_header or os.getenv("WEKNORA_AUTH_HEADER", "X-API-Key")
        self.kb_id = kb_id or os.getenv("WEKNORA_KB_ID", "") or None
        self.timeout = timeout
        if not self.base_url:
            raise ValueError("WEKNORA_BASE_URL 未配置（根目录 .env）")
        if not self.api_key:
            raise ValueError("WEKNORA_API_KEY 未配置（根目录 .env）")

    # ---------- HTTP ----------
    def _headers(self) -> dict:
        h = {"Content-Type": "application/json"}
        if self.auth_header.upper() == "AUTHORIZATION":
            h["Authorization"] = f"Bearer {self.api_key}"
        else:
            h[self.auth_header] = self.api_key
        return h

    def _request(self, method: str, path: str, body: dict | None = None, stream: bool = False):
        req = urllib.request.Request(
            self.base_url + path,
            data=json.dumps(body).encode("utf-8") if body is not None else None,
            headers=self._headers(),
            method=method,
        )
        resp = urllib.request.urlopen(req, timeout=self.timeout)
        if stream:
            return resp
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw else {}

    # ---------- QA 型接口（评测线②主链路） ----------
    def qa(self, question: str) -> dict:
        result = {
            "answer": "",
            "chunk_ids": [],
            "reference_texts": [],
            "queries": [question],
            "steps": 1,
            "error": "",
            "session_id": "",
        }
        try:
            s = self._request("POST", "/api/v1/sessions", {"title": "kb-bench-eval"})
            sid = (s.get("data") or {}).get("id") or ""
            result["session_id"] = sid
            # 内部部署实测字段名为 query（上游开源版的 content 会被拒：400/1000 Query content cannot be empty）
            body: dict = {"query": question, "stream": True}
            if self.kb_id:
                body["knowledge_base_ids"] = [self.kb_id]
            resp = self._request("POST", f"/api/v1/knowledge-chat/{sid}", body, stream=True)
            consume_sse(resp, result)
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", "replace")[:200]
            except Exception:  # noqa: BLE001
                pass
            result["error"] = f"HTTP {e.code}: {detail}"
        except Exception as e:  # noqa: BLE001
            result["error"] = f"{e}"[:160]
        finally:
            self._cleanup(result.get("session_id"))
        return result

    def _cleanup(self, sid: str) -> None:
        """清空会话消息（上下文隔离）；失败不影响评测主流程。"""
        if not sid:
            return
        try:
            self._request("DELETE", f"/api/v1/sessions/{sid}/messages")
        except Exception:  # noqa: BLE001
            pass

    # ---------- 检索接口（可选口径：WeKnora 检索 × 本地 LLM Agent 对照实验用） ----------
    def search(self, query: str, top_k: int = 5) -> list[dict]:
        body: dict = {"query": query}
        if self.kb_id:
            body["knowledge_base_ids"] = [self.kb_id]
        data = self._request("POST", "/api/v1/knowledge-search", body)
        items = data.get("data") or []
        out = []
        for i, r in enumerate(items[:top_k] if isinstance(items, list) else []):
            text = r.get("content") or r.get("quote") or ""
            out.append(
                {
                    "id": r.get("id") or f"wk:{i}",
                    "score": r.get("score", 0.0),
                    "text": text,
                    "source_locators": r.get("source_locators"),
                }
            )
        return out

    def get(self, chunk_id: str) -> dict | None:
        return None  # 远程 KB 无本地块存取；证据原文见 reference_texts
