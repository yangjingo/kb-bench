"""统一 KB 接入层（src/kb）。

一切被测/引用的知识库都是 KB，harness 只 import 本包：
- create_kb("local",  kb_root=...)   → 本地文件知识库（检索型，评测线①基线检索源）
- create_kb("weknora")               → WeKnora 远程知识库（QA 型，评测线②被测）

新增 KB：继承 base.BaseKB，实现对应形态接口，并在 _KB_REGISTRY 注册。
"""

from .base import BaseKB
from .local_index import KBIndex, LocalKB
from .weknora import WeknoraKB

_KB_REGISTRY: dict[str, type[BaseKB]] = {
    "local": KBIndex,
    "weknora": WeknoraKB,
}


def create_kb(kind: str, **kwargs) -> BaseKB:
    """按注册名实例化 KB；配置细节（.env）由各适配器自行读取。"""
    cls = _KB_REGISTRY.get(kind)
    if cls is None:
        raise KeyError(f"未知 KB 类型: {kind}（可选: {sorted(_KB_REGISTRY)}）")
    return cls(**kwargs)
