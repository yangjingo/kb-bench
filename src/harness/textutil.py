"""共享文本工具：归一化 / bigram / 关键值 token / 数值提取 / 网络重试。

全仓唯一实现（synthesis 闸门、harness 指标、kb 检索共用）。
"""

from __future__ import annotations

import re
import time


def norm(s: str) -> str:
    """归一化：剥离 <think> 思考块；去空白；全角括号/逗号转半角。"""
    s = re.sub(r"<think>[\s\S]*?</think>", "", s or "")
    return re.sub(r"\s+", "", s).replace("，", ",").replace("（", "(").replace("）", ")")


def bigrams(s: str) -> set[str]:
    """中文 bigram 集合（检索重叠评分的基础单元）。"""
    s = re.sub(r"\s+", "", s or "")
    return {s[i : i + 2] for i in range(len(s) - 1)} or {s}


def key_tokens(s: str) -> set[str]:
    """关键值 token：数字 + 拉丁字母型号词（CE8865-4C / OFFE01403726 等）。"""
    s = norm(s)
    return set(re.findall(r"\d+(?:\.\d+)?", s)) | set(re.findall(r"[A-Za-z][A-Za-z0-9-]{1,}", s))


def numbers(s: str) -> set[float]:
    """数值提取（评测口径：容千分位逗号与负号）。"""
    s = norm(s)
    return {float(m.replace(",", "")) for m in re.findall(r"-?\d+(?:\.\d+)?", s)}


LOCATED_RE = re.compile(
    r"第\s*[0-9一二三四五六七八九十]+\s*章"  # 第X章
    r"|\d+\.\d+\s*节"                        # X.X 节
    r"|《[^》]{2,}》"                         # 《材料名》
    r"|[图表]\s*[0-9]+\s*[-–—]\s*[0-9]+"     # 图X-X / 表X-X
    r"|选型表|来源溯源|对照评分|BOM表"        # 表名指引
)

CONTEXT_RE = re.compile(
    r"850E|Atlas|950|SuperPoD|1825|智算|Scale Out"    # 产品/领域词
    r"|点配方案|超平面|参数面|样本面|业务面|带外管理"  # 组网平面/方案词
    r"|灵衢|RoCE|Leaf|Spine|存储|散热"                # 设备/技术词
)


def net_retry(fn, *args, tries: int = 3, pause: float = 6, **kwargs):
    """网络/传输异常重试助手：全部 LLM 调用统一走这里。"""
    last = None
    for t in range(tries):
        try:
            return fn(*args, **kwargs)
        except Exception as e:  # noqa: BLE001
            last = e
            print(f"[net-retry] trial{t + 1} :: {str(e)[:90]}", flush=True)
            time.sleep(pause)
    raise last
