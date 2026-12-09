"""统一 KB 接入层：协议定义。

约定：一切被测/引用的知识库都实现 BaseKB，分两种形态：
- 检索型（retrieval）：本地 chunks 索引，提供 search()/get()，
  由 harness 的 AgenticRAG 消费（评测线① knowledge）。
- QA 型（qa）：远程知识服务端到端问答，提供 qa() 返回 answer + 证据引用，
  由 harness 直接评测（评测线② e2e，如 WeKnora）。

harness 只面向本协议引用，不感知具体实现；实例化统一走 kb.create_kb()，
配置统一读根目录 .env。
"""

from __future__ import annotations


class BaseKB:
    """KB 适配器基类。占位方法按 KB 形态选择性实现。"""

    name: str = "base"  # 注册名 / 结果标注用
    kind: str = "unknown"  # retrieval | qa

    # ---------- 检索型接口（评测线①：AgenticRAG 检索源） ----------
    def search(self, query: str, top_k: int = 5) -> list[dict]:
        """返回 [{id, score, text, ...}]，按相关度降序。"""
        raise NotImplementedError(f"{self.name} 不支持检索（仅 QA 型 KB）")

    def get(self, chunk_id: str) -> dict | None:
        """按 id 取回知识块全文；远程 KB 无本地存取时返回 None。"""
        raise NotImplementedError(f"{self.name} 不支持按 id 取块")

    # ---------- QA 型接口（评测线②：端到端被测） ----------
    def qa(self, question: str) -> dict:
        """端到端问答：返回 {answer, chunk_ids, reference_texts, queries, steps, error}。"""
        raise NotImplementedError(f"{self.name} 不支持端到端 qa()（仅检索型 KB）")
