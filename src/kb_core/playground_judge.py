"""Deterministic numeric coverage judge for interactive evaluations."""

import re


_NUMBER = re.compile(r"\d+(?:\.\d+)?")


def judge(ref: str, pred: str) -> tuple[bool, str]:
    """按数值覆盖判定体验场作答。"""
    ref_nums = _NUMBER.findall(ref)
    pred_nums = set(_NUMBER.findall(pred))
    if not ref_nums:
        return True, "no-number"
    covered = sum(1 for n in ref_nums if n in pred_nums)
    ratio = covered / len(ref_nums)
    if ratio == 1.0:
        return True, f"number_match({covered}/{len(ref_nums)})"
    if ratio >= 0.8:
        return True, f"key_match({covered}/{len(ref_nums)})"
    return False, f"number_match({covered}/{len(ref_nums)})"
