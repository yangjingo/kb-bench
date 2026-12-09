"""评测报告生成：AgenticRAG 基线成绩 → Markdown（难度/策略/题型矩阵）。"""

from __future__ import annotations

import os
from collections import defaultdict
from datetime import datetime


def group_rate(rows: list[dict], key: str) -> dict:
    """按维度聚合通过率：{k: {pass, n, rate}}。"""
    g: dict = defaultdict(lambda: [0, 0])
    for r in rows:
        k = r.get(key) or "-"
        g[k][1] += 1
        if r["metrics"]["pass"]:
            g[k][0] += 1
    return {k: {"pass": v[0], "n": v[1], "rate": round(v[0] / v[1], 3)} for k, v in sorted(g.items())}


def _md_table(headers: list[str], body: list[list]) -> list[str]:
    out = ["| " + " | ".join(headers) + " |", "|---|" + "---|" * len(headers)]
    out += ["| " + " | ".join(str(c) for c in row) + " |" for row in body]
    return out


def write_report(out_dir: str, rows: list[dict], meta: dict, suffix: str = "") -> str:
    """生成评测报告（固定交付物名 baseline_report.md；SUT 无关，meta 提供标题/口径）。"""
    n = max(len(rows), 1)
    m = lambda k: sum(1 for r in rows if r["metrics"][k])  # noqa: E731
    rate = lambda v: f"{v}/{len(rows)} = {round(v / n, 3)}"  # noqa: E731
    overview = [
        ("pass（数值全覆盖 或 关键值命中）", f"**{rate(m('pass'))}**"),
        ("retrieval_hit（证据块被检索命中）", rate(m("retrieval_hit"))),
        ("number_match", f"{m('number_match')}/{len(rows)}"),
        ("key_match", f"{m('key_match')}/{len(rows)}"),
        ("幻觉注入（关键值越界）", f"{m('injected_values')}/{len(rows)}"),
        ("INSUFFICIENT（诚实拒答）", f"{m('insufficient')}/{len(rows)}"),
        ("调用错误", f"{sum(1 for r in rows if r.get('error'))}/{len(rows)}"),
        ("平均检索步数", round(sum(r.get("steps", 0) for r in rows) / n, 2)),
    ]
    title = meta.get("title", "AgenticRAG 基线评测报告")
    baseline = meta.get("baseline") or (
        f"AgenticRAG（top_k={meta.get('top_k', '-')}, max_steps={meta.get('max_steps', '-')}, LM=VERIFY_LM）"
    )
    accepted = meta.get("accepted_only")
    accepted_desc = f"（ACCEPTED 过滤={accepted}）" if accepted is not None else ""
    lines = [
        f"# {title}",
        "",
        f"- 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 评测集: `{meta.get('evalset', '-')}`{accepted_desc}",
        f"- 被测: {baseline}",
        f"- 样本量: {len(rows)}",
        "",
        "## 总体",
        "",
        *_md_table(["指标", "值"], overview),
    ]
    for title, key in (("按难度", "difficulty"), ("按策略", "strategy"), ("按题型", "question_type")):
        lines += ["", f"## {title}", ""]
        lines += _md_table(
            [key, "pass", "n", "rate"],
            [[k, v["pass"], v["n"], v["rate"]] for k, v in group_rate(rows, key).items()],
        )
    fails = [r for r in rows if not r["metrics"]["pass"]][:10]
    if fails:
        lines += ["", "## 失败样例（前 10）", ""]
        for r in fails:
            lines += [
                f"### {r['id']} [{r.get('difficulty')}/{r.get('strategy')}]",
                f"- Q: {r['question'][:120]}",
                f"- 参考: {r['ref_answer'][:100]}",
                f"- 基线: {(r['pred_answer'] or '(空)')[:100]}",
                f"- 缺失数值: {r['metrics']['missing_numbers'] or '-'} · 注入: {r['metrics']['injected_values'] or '-'} · 检索命中: {r['metrics']['retrieval_hit']}",
                "",
            ]
    path = os.path.join(out_dir, f"baseline_report{suffix}.md")  # 固定交付物命名（可带版本后缀）
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    return path
