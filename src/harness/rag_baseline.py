"""AgenticRAG 基线（最简 ReAct-lite）。

循环：SEARCH(kb_search) → 最多 max_steps 步 → ANSWER（仅依据检索上下文，
不足输出 INSUFFICIENT）。模型用 VERIFY_LM（与出题跨家族）。
"""

from __future__ import annotations

from typing import Literal

import dspy

from kb.local_index import KBIndex


class AgentDecide(dspy.Signature):
    """Agentic RAG 的步进决策器。

    你在为智算组网知识问答选择下一步动作：
    - SEARCH：当前检索结果不足以回答，给出一个更聚焦的新检索词
      （可补充产品型号/规模/协议等限定词，如「Atlas 850E 192卡 Leaf」）；
    - ANSWER：已有材料足以回答。
    新检索词不得与已用过的检索词相同。
    """

    question: str = dspy.InputField(desc="用户问题")
    used_queries: str = dspy.InputField(desc="已用过的检索词列表")
    observations: str = dspy.InputField(desc="历次检索命中（章节/片段）")
    action: Literal["SEARCH", "ANSWER"] = dspy.OutputField()
    query: str = dspy.OutputField(desc="action=SEARCH 时的下一个检索词；否则留空")


class AgentAnswer(dspy.Signature):
    """仅依据检索上下文回答问题。

    铁律：答案中的每个数值/型号必须来自上下文原文；上下文不足时
    answer 输出 INSUFFICIENT，禁止推测。
    """

    question: str = dspy.InputField()
    context: str = dspy.InputField(desc="检索到的知识块原文（唯一知识来源）")
    answer: str = dspy.OutputField(desc="含一句推理与最终值；上下文不足输出 INSUFFICIENT")


class AgenticRAG(dspy.Module):
    """最小 Agentic RAG：决策循环 + 证据约束作答。"""

    def __init__(self, index: KBIndex, top_k: int = 3, max_steps: int = 3, max_ctx_chars: int = 6000):
        self.index = index
        self.top_k = top_k
        self.max_steps = max_steps
        self.max_ctx_chars = max_ctx_chars
        self.decide = dspy.Predict(AgentDecide)
        self.answer = dspy.Predict(AgentAnswer)

    def forward(self, question: str) -> dspy.Prediction:
        used: list[str] = []
        obs_texts: list[str] = []
        chunk_ids: list[str] = []
        queries: list[str] = []
        error = ""
        query = question
        for _ in range(self.max_steps):
            queries.append(query)
            hits = self.index.search(query, self.top_k)
            for h in hits:
                if h["id"] not in chunk_ids:
                    chunk_ids.append(h["id"])
                obs_texts.append(f"§{h['section'] or '-'} {h['text'][:400]}")
            used.append(" | ".join(f"{h['id']}({h['score']})" for h in hits) or "NONE")
            try:
                d = self.decide(
                    question=question,
                    used_queries=" ; ".join(queries),
                    observations="\n".join(obs_texts)[:2500],
                )
                action = (d.action or "ANSWER").strip().upper()
                if action != "SEARCH" or not (d.query or "").strip():
                    break
                nxt = d.query.strip()
                if nxt in queries:
                    break
                query = nxt
            except Exception as e:  # noqa: BLE001
                error = f"decide: {e}"[:160]
                break
        ctx_parts, total = [], 0
        for cid in chunk_ids:
            c = self.index.get(cid)
            if c is None:
                continue
            text = c["text"][:1200]
            if total + len(text) > self.max_ctx_chars:
                break
            ctx_parts.append(f"[{cid} §{c.get('section') or '-'}]\n{text}")
            total += len(text)
        context = "\n\n".join(ctx_parts) or "（检索无命中）"
        try:
            pred = self.answer(question=question, context=context)
            ans = pred.answer
        except Exception as e:  # noqa: BLE001
            ans, error = "", f"answer: {e}"[:160]
        return dspy.Prediction(
            answer=ans,
            steps=len(queries),
            queries=queries,
            chunk_ids=chunk_ids,
            error=error,
        )

