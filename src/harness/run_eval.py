"""评测运行器：AgenticRAG 基线 × 评测集 → results.jsonl + 维度化 report.md

用法:
  uv run python src/harness/run_eval.py                     # 全量（candidates ACCEPTED 47 条）
  uv run python src/harness/run_eval.py --limit 3           # 冒烟
  uv run python src/harness/run_eval.py --max-steps 1       # 退化为单轮 RAG（对照）
  uv run python src/harness/run_eval.py --evalset <path>    # 指定评测集
  uv run python src/harness/run_eval.py --sut weknora       # 评测线②：WeKnora 远程知识库端到端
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

import dspy  # noqa: E402

from kb import create_kb  # noqa: E402  统一 KB 接入层
from kb.local_index import KBIndex  # noqa: E402
from metrics import evaluate_item  # noqa: E402
from harness.config import mlflow_artifact_root, mlflow_experiment, mlflow_tracking_uri, project_root, verify_lm  # noqa: E402
from harness.textutil import net_retry  # noqa: E402
from rag_baseline import AgenticRAG  # noqa: E402
from report import write_report  # noqa: E402

ROOT = project_root()
KB_ROOT = os.path.join(ROOT, "knowledge", "kb", "zhisuan-wp-atlas850e-v5")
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
    ap = argparse.ArgumentParser(description="AgenticRAG 基线评测")
    ap.add_argument("--evalset", default=DEFAULT_EVALSET)
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 条（0=全量）")
    ap.add_argument("--top-k", type=int, default=3)
    ap.add_argument("--max-steps", type=int, default=3)
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--suffix", default="", help="结果/报告文件名后缀（如 -v011，避免覆盖历史报告）")
    ap.add_argument("--no-resume", action="store_true")
    ap.add_argument("--accepted-only", dest="accepted_only", action="store_true", default=True)
    ap.add_argument(
        "--sut",
        choices=["agentic-rag", "weknora"],
        default="agentic-rag",
        help="被测系统：agentic-rag（本地KB基线，评测线①）/ weknora（远程知识库，评测线②）",
    )
    args = ap.parse_args()

    if args.sut != "agentic-rag" and not args.suffix:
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

    dspy.configure(lm=dspy.LM(**verify_lm().as_dspy()))
    try:
        import mlflow

        uri = mlflow_tracking_uri()
        mlflow.set_tracking_uri(uri)
        try:
            mlflow.create_experiment(mlflow_experiment() + "-harness", artifact_location=mlflow_artifact_root())
        except Exception:
            pass
        mlflow.set_experiment(mlflow_experiment() + "-harness")
        mlflow.dspy.autolog(log_traces=True)
        print("[mlflow] tracing enabled", flush=True)
    except Exception as e:  # noqa: BLE001
        print("[mlflow] disabled: " + str(e)[:120], flush=True)

    index = None
    if args.sut == "weknora":
        sut = create_kb("weknora")
        print(f"[sut] weknora @ {sut.base_url} kb_id={sut.kb_id or '(server default)'}", flush=True)
    else:
        index = KBIndex(KB_ROOT)
        sut = AgenticRAG(index, top_k=args.top_k, max_steps=args.max_steps)
    results = list(done.values())
    for i, item in enumerate(todo, 1):
        t0 = time.time()
        try:
            if args.sut == "weknora":
                out = net_retry(lambda: sut.qa(item["question"]))
                ans = out["answer"]
                steps = out.get("steps", 1)
                queries = out.get("queries", [item["question"]])
                chunk_ids, err = out["chunk_ids"], out.get("error", "")
                evidences = [{"text": t} for t in out.get("reference_texts", [])]
            else:
                pred = net_retry(lambda: sut(question=item["question"]))
                ans = pred.answer
                steps, queries, chunk_ids, err = pred.steps, pred.queries, pred.chunk_ids, pred.error
                evidences = [index.get(c) or {"text": ""} for c in chunk_ids]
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
        "top_k": args.top_k,
        "max_steps": args.max_steps,
        "sut": args.sut,
    }
    report_path = write_report(out_dir, report_rows, meta, suffix=args.suffix)
    print(f"[report] {report_path}", flush=True)


if __name__ == "__main__":
    main()
