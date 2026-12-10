"""本地文件知识库（统一 KB 层 · 检索型 + 可选 QA 型）。

自 src/harness/kb_index.py 迁入：bigram 检索（零依赖、确定性），
数据源 knowledge/kb/<kb>/chunks.jsonl。评分口径与已移除的
mcp_kb_server kb_search 完全一致（文本工具唯一实现在 synth.textutil）。

形态说明（对齐 WeKnora，供 MCP 层一视同仁地封装）：
- 检索型 search()/get()：始终可用，评测线① AgenticRAG 的检索源。
- QA 型 qa()：可选。仅在配置了 VERIFY_LM_* 时启用，用 LLM 在检索片段上做
  端到端回答，并复用与 WeKnora 相同的结果契约（answer/chunk_ids/reference_texts）。
  未配置模型时显式返回 error，**不伪造答案**。
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from harness.textutil import bigrams  # noqa: E402  复用全仓唯一文本工具实现

from .base import BaseKB  # noqa: E402


def index_chunks(chunks):
    return [(chunk, bigrams(chunk["text"])) for chunk in chunks]


def search_chunks(index, query, top_k, chapter=None):
    grams = bigrams(query)
    scored = []
    for chunk, text in index:
        if chapter is not None and chunk.get("chapter") != chapter:
            continue
        overlap = len(grams & text)
        score = overlap / max(len(grams), 1) * (1 + 0.1 * min(overlap, 50) / 50)
        if score > 0:
            scored.append((score, chunk))
    scored.sort(key=lambda item: -item[0])
    return [{"id": chunk["id"], "chapter": chunk["chapter"], "section": chunk.get("section"),
             "score": round(score, 4), "text": chunk["text"]} for score, chunk in scored[:top_k]]

QA_PROMPT = """你是严谨的技术文档问答助手。只能依据下面给出的【知识库片段】回答，禁止引入片段之外的知识。

【知识库片段】
{context}

【问题】
{question}

要求：
1. 先给出结论（含具体数值/型号），再用 1-3 条要点说明依据；
2. 每个要点后标注来源，格式：〔{doc_title} §章节〕；
3. 如果片段不足以回答，只输出单词：INSUFFICIENT
"""


class KBIndex(BaseKB):
    """章节知识块索引（评测线① 基线检索源；可选 QA 型）。"""

    name = "local"
    kind = "retrieval"

    def __init__(self, kb_root: str | Path):
        self.root = Path(kb_root)
        path = self.root / "chunks.jsonl"
        self.chunks: list[dict] = [
            json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()
        ]
        self._grammed = index_chunks(self.chunks)
        self.manifest: dict = {}
        mpath = self.root / "manifest.json"
        if mpath.exists():
            try:
                self.manifest = json.loads(mpath.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                self.manifest = {}
        self._lm = None
        self._lm_error = ""

    # ---------- 书目信息（MCP 层用于列库/列出文档） ----------
    @property
    def kb_id(self) -> str:
        return self.root.name

    @property
    def doc_title(self) -> str:
        return self.manifest.get("doc_title") or self.root.name

    def chapters(self) -> list[dict]:
        """[{no, title, chunk_count}]，来自 manifest；缺失 manifest 时按 chunks 聚合。"""
        rows = self.manifest.get("chapters")
        if rows:
            return [{"no": c.get("no"), "title": c.get("title"),
                     "chunk_count": c.get("chunk_count")} for c in rows]
        agg: dict[int, int] = {}
        for c in self.chunks:
            agg[c.get("chapter")] = agg.get(c.get("chapter"), 0) + 1
        return [{"no": k, "title": None, "chunk_count": v} for k, v in sorted(agg.items())]

    def _chapter_title(self, no) -> str:
        for c in self.chapters():
            if c.get("no") == no:
                return c.get("title") or f"第 {no} 章"
        return f"第 {no} 章"

    # ---------- 检索型接口 ----------
    def search(self, query: str, top_k: int = 5, chapter: int | None = None) -> list[dict]:
        return search_chunks(self._grammed, query, top_k, chapter)

    def get(self, chunk_id: str) -> dict | None:
        return next((c for c in self.chunks if c["id"] == chunk_id), None)

    def citations(self, chunk_id: str) -> list[dict]:
        """与 WeKnora source_locators 对齐的出处结构（本地 KB 为章节级定位）。"""
        c = self.get(chunk_id)
        if not c:
            return []
        out = [{"type": "md", "chapter": c.get("chapter"),
                "chapter_title": self._chapter_title(c.get("chapter"))}]
        if c.get("section"):
            out[0]["section"] = c["section"]
        if c.get("sub_section"):
            out[0]["sub_section"] = c["sub_section"]
        return out

    # ---------- QA 型接口（可选：需 VERIFY_LM_*） ----------
    def _lm_client(self):
        """惰性构造 dspy.LM（与 harness 同一条 VERIFY_LM 通道，无额外依赖）。"""
        if self._lm is not None or self._lm_error:
            return self._lm
        try:
            import dspy

            from harness.config import verify_lm

            cfg = verify_lm()
            if not (cfg.base_url and cfg.api_key and cfg.model):
                raise ValueError("VERIFY_LM_BASE_URL/MODEL (或 SYNTH_LM_*) 未配置")
            self._lm = dspy.LM(**cfg.as_dspy())
            self._lm_guard = threading.Lock()
        except Exception as exc:  # noqa: BLE001
            self._lm_error = f"{type(exc).__name__}: {exc}"
        return self._lm

    def qa(self, question: str, top_k: int = 5) -> dict:
        """端到端问答：检索 → LLM 基于片段作答 → 与 WeKnora 同构的返回。"""
        result = {
            "answer": "",
            "chunk_ids": [],
            "reference_texts": [],
            "queries": [question],
            "steps": 1,
            "error": "",
            "session_id": "",
        }
        client = self._lm_client()
        if client is None:
            result["error"] = f"本地 KB 未启用 qa()：{self._lm_error}"
            return result

        hits = self.search(question, top_k=top_k)
        if not hits:
            result["answer"] = "INSUFFICIENT"
            result["steps"] = 1
            return result
        result["chunk_ids"] = [h["id"] for h in hits]
        result["reference_texts"] = [h["text"] for h in hits]

        ctx = "\n\n".join(
            f"〔{self.doc_title} §{self._chapter_title(h['chapter'])}｜块 {h['id']}〕\n{h['text']}"
            for h in hits
        )
        prompt = QA_PROMPT.format(context=ctx, question=question, doc_title=self.doc_title)
        try:
            out = self._lm(prompt, cache=False)  # dspy 的规范化调用：返回 [{text, ...}]
            if isinstance(out, list):
                first = out[0] if out else ""
                text = first.get("text", "") if isinstance(first, dict) else str(first)
            else:
                text = out.get("text", "") if isinstance(out, dict) else str(out)
            result["answer"] = (text or "").strip()
        except Exception as exc:  # noqa: BLE001
            result["error"] = f"LM 调用失败: {type(exc).__name__}: {exc}"[:160]
        return result


LocalKB = KBIndex  # 语义别名：统一命名下「本地知识库」即 KBIndex
