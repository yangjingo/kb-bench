"""确定性评测指标（零 LLM）：数值匹配 / 关键值匹配 / 检索命中 / 幻觉注入检测。"""

from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from harness.textutil import norm as normalize  # noqa: E402

NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")  # 评测口径：容负号
MODEL_RE = re.compile(r"[A-Za-z][A-Za-z0-9-]{1,}")


def numbers(s: str) -> set[float]:
    return {float(m.replace(",", "")) for m in NUM_RE.findall(normalize(s))}


def key_tokens(s: str) -> set[str]:
    s = normalize(s)
    return set(NUM_RE.findall(s)) | set(MODEL_RE.findall(s))


def number_match(pred: str, ref: str) -> tuple[bool, list[str]]:
    """参考答案中的数值是否都被基线答案覆盖。返回 (ok, missing)。"""
    rn, pn = numbers(ref), numbers(pred)
    missing = sorted(str(v).rstrip("0").rstrip(".") if "." in str(v) else str(int(v)) for v in rn - pn)
    return (not missing), missing


def key_match(pred: str, ref: str, question: str = "", evidence: str = "") -> tuple[bool, list[str]]:
    """关键值 token（数字/型号词）交集非空即命中。返回 (ok, hits)。"""
    hits = sorted(key_tokens(pred) & (key_tokens(ref) | key_tokens(question) | key_tokens(evidence)))
    return bool(hits), hits


_NEGATORS = frozenset("不非未")  # 判定词否定前缀（集合成员判定，避免 "" in str 恒真陷阱）


def _asserted_verdict(s: str) -> list[str]:
    """判定 s 断言的判定词（去否定前缀 不/非/未）。无断言或同时断言两词 → 空列表。"""
    assertions: set[str] = set()
    for m in re.finditer(r"正确", s):
        prev = s[m.start() - 1] if m.start() else ""
        if prev in _NEGATORS:
            assertions.add("错误")
        else:
            assertions.add("正确")
    for m in re.finditer(r"错误", s):
        prev = s[m.start() - 1] if m.start() else ""
        if prev in _NEGATORS:
            assertions.add("正确")
        else:
            assertions.add("错误")
    return sorted(assertions) if len(assertions) == 1 else []


def judge_match(pred: str, ref: str) -> tuple[bool, str]:
    """判断题：ref 为「正确/错误」裸判定词（number/key 匹配对其必然失败）。

    命中条件：pred 断言的判定词恰为 ref（否定式「不正确」按断言「错误」计）。
    同时出现正、负断言（自相矛盾）或无断言 → 不命中。
    注意：「正确率」类词面会触发误判，属确定性匹配的已知边界。
    返回 (ok, ref判定词)；ref 非判定词时恒 (False, "")。
    """
    r = (ref or "").strip()
    if r not in ("正确", "错误"):
        return False, ""
    return _asserted_verdict(normalize(pred)) == [r], r


def injected_values(pred: str, ref: str, question: str = "", evidence: str = "") -> list[str]:
    """反注入检测：基线答案引入了 参考∪题目∪证据 之外的关键值 → 疑似幻觉。"""
    known = key_tokens(ref) | key_tokens(question) | key_tokens(evidence)
    extra = key_tokens(pred) - known
    return sorted(t for t in extra if not (t.replace(".", "", 1).isdigit() and len(t) <= 2))


def retrieval_hit(hits: list[dict], evidence_verbatims: list[str]) -> bool:
    """top-k 检索块是否包含任一 evidence verbatim（归一化子串判定）。"""
    targets = [normalize(v) for v in evidence_verbatims if v]
    for h in hits:
        text = normalize(h["text"])
        if any(t and t in text for t in targets):
            return True
    return False


def evaluate_item(pred: str, item: dict, hits: list[dict]) -> dict:
    """单题确定性评测。

    pass 口径：
      - metric==judge_match（判断题，ref 为裸判定词）→ judge_match 命中且未 INSUFFICIENT
      - 其余（C5 数值 / 关键值）→ 数值全覆盖 或 关键值命中（与合成闸门同口径）
    """
    ref = item.get("answer", "")
    evid = " ".join(e.get("verbatim", "") for e in item.get("evidence", []))
    q = item.get("question", "")
    nm, missing = number_match(pred, ref)
    km, hits_tokens = key_match(pred, ref, q, evid)
    jm, verdict = judge_match(pred, ref)
    insufficient = "INSUFFICIENT" in (pred or "").upper()
    is_judge = item.get("metric") == "judge_match"
    m = {
        "retrieval_hit": retrieval_hit(hits, [e.get("verbatim", "") for e in item.get("evidence", [])]),
        "number_match": nm,
        "key_match": km,
        "judge_match": jm,
        "judge_verdict": verdict,
        "missing_numbers": missing,
        "injected_values": [] if insufficient else injected_values(pred, ref, q, evid),
        "insufficient": insufficient,
        "pass": bool((jm and not insufficient) if is_judge else (nm or km)),
    }
    return m

