"""WeKnora 远程知识库端到端评测。

用法：uv run python src/harness/run_eval.py --sut weknora --evalset <path>
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, ".."))  # src/ → 统一 KB 接入层（kb）+ 合成管线（synth）

from kb import create_kb  # noqa: E402  统一 KB 接入层
from metrics import evaluate_item  # noqa: E402
from harness.config import project_root  # noqa: E402
from harness.textutil import net_retry  # noqa: E402
from report import write_report  # noqa: E402

ROOT = project_root()
# 默认评测集 = 当前冻结版本（版本推进时更新此处）
DEFAULT_EVALSET = os.path.join(ROOT, "benchmark", "knowledge", "versions", "v0.1.1", "evalset.jsonl")


def load_evalset(path: str, accepted_only: bool = True) -> list[dict]:
    rows = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            r = json.loads(line)
            if accepted_only and r.get("status") not in (None, "ACCEPTED"):
                continue
            rows.append(r)
    for i, r in enumerate(rows, 1):
        r.setdefault("id", r.get("id") or f"eval-{i:03d}")
    return rows


def main() -> None:
    ap = argparse.ArgumentParser(description="WeKnora 端到端评测")
    ap.add_argument("--evalset", default=DEFAULT_EVALSET)
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 条（0=全量）")
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--suffix", default="", help="结果/报告文件名后缀（如 -v011，避免覆盖历史报告）")
    ap.add_argument("--no-resume", action="store_true")
    ap.add_argument("--accepted-only", dest="accepted_only", action="store_true", default=True)
    ap.add_argument("--sut", choices=["weknora"], required=True)
    args = ap.parse_args()

    if not args.suffix:
        args.suffix = f"-{args.sut}"  # 避免 SUT 结果互相覆盖

    work_ver = os.path.basename(os.path.dirname(DEFAULT_EVALSET))
    out_dir = args.out_dir or os.path.join(ROOT, "benchmark", "knowledge", "versions", work_ver, "reports")
    os.makedirs(out_dir, exist_ok=True)
    results_path = os.path.join(out_dir, f"baseline_results{args.suffix}.jsonl")

    rows_in = load_evalset(args.evalset, args.accepted_only)
    if args.limit:
        rows_in = rows_in[: args.limit]
    done = {}
    if os.path.exists(results_path) and not args.no_resume:
        with open(results_path, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    r = json.loads(line)
                    done[r["id"]] = r
    todo = [r for r in rows_in if r["id"] not in done]
    print(f"[eval] total={len(rows_in)} done={len(done)} todo={len(todo)}", flush=True)

    sut = create_kb(args.sut)
    print(f"[sut] weknora @ {sut.base_url} kb_id={sut.kb_id or '(server default)'}", flush=True)
    results = list(done.values())
    for i, item in enumerate(todo, 1):
        t0 = time.time()
        try:
            out = net_retry(lambda: sut.qa(item["question"]))
            ans = out["answer"]
            steps = out.get("steps", 1)
            queries = out.get("queries", [item["question"]])
            chunk_ids, err = out["chunk_ids"], out.get("error", "")
            evidences = [{"text": t} for t in out.get("reference_texts", [])]
        except Exception as e:  # noqa: BLE001
            ans, steps, queries, chunk_ids, err, evidences = "", 0, [], [], str(e)[:160], []
        row = {
            "id": item["id"],
            "strategy": item.get("strategy"),
            "difficulty": item.get("difficulty"),
            "question_type": item.get("question_type"),
            "domain": item.get("domain"),
            "sub_domain": item.get("sub_domain"),
            "question": item["question"],
            "ref_answer": item.get("answer"),
            "pred_answer": ans,
            "steps": steps,
            "queries": queries,
            "chunk_ids": chunk_ids,
            "latency_s": round(time.time() - t0, 2),
            "error": err,
            "metrics": evaluate_item(ans, item, evidences),
        }
        results.append(row)
        # 全量重写（并发进程可能删除目录/截断文件，重写可自愈且保持完整）
        os.makedirs(out_dir, exist_ok=True)
        with open(results_path, "w", encoding="utf-8", newline="\n") as f:
            for r in results:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        flag = "PASS" if row["metrics"]["pass"] else "FAIL"
        print(f"[{i}/{len(todo)}] {row['id']} {flag} steps={steps} {row['latency_s']}s", flush=True)

    # 报告口径 = 当前评测集（历史批次结果保留在 results.jsonl，不参与本次统计）
    eval_ids = {r["id"] for r in rows_in}
    report_rows = []
    for r in results:
        if r["id"] not in eval_ids:
            continue
        if not r.get("strategy"):
            r["strategy"] = r["id"].split("-")[0].upper()  # c1-l1-011 -> C1
        if r["metrics"].get("insufficient"):
            r["metrics"]["injected_values"] = []
        report_rows.append(r)
    meta = {
        "evalset": args.evalset,
        "accepted_only": args.accepted_only,
        "sut": args.sut,
    }
    report_path = write_report(out_dir, report_rows, meta, suffix=args.suffix)
    print(f"[report] {report_path}", flush=True)


if __name__ == "__main__":
    main()
