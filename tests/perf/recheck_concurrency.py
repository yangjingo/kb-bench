"""第三阶段 00。用同一脚本在本地代码树与可选基线树间按轮交错，每版每轮独立进程。

python tests/perf/recheck_concurrency.py --compare-tree ../base --scale 1000 --out /tmp/read.json
导出工作区可用 --revision 与 --baseline-revision 额外标明远端提交。仍记录本地 HEAD 和树。
SQL 与响应在计时外探测。alloc_peak_bytes 是独立重放期间整轮 Python 进程分配峰值，
包含线程池、客户端和服务端，不能解释为单请求峰值或 RSS。原始 CSV 仅提供历史参照。
"""

import argparse
import csv
import gc
import hashlib
import json
import os
import platform
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import version
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
TARGETS = {"review": 60, "tasks": 60, "groups": 40, "entries": 40}


def timed(request):
    started = time.perf_counter()
    response = request()
    latency = (time.perf_counter() - started) * 1000
    assert response.status_code == 200, response.text[:200]
    return latency


def measure(request, concurrency, samples, clear):
    def batch():
        if concurrency == 1:
            return [timed(request) for _ in range(samples)]
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            return list(pool.map(lambda _: timed(request), range(samples)))

    for _ in range(5):
        timed(request)
    clear()
    gc.collect()
    started = time.perf_counter()
    latencies = batch()
    elapsed = time.perf_counter() - started
    clear()
    gc.collect()
    tracemalloc.start()
    try:
        batch()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return {
        "p50_ms": statistics.median(latencies), "p95_ms": sorted(latencies)[round(0.95 * samples) - 1],
        "mean_ms": statistics.fmean(latencies), "throughput_rps": samples / elapsed,
        "alloc_peak_bytes": peak, "latencies_ms": latencies,
    }


def one_round(scale, samples, levels):
    import read_paths_bench as bench
    from read_probes import probe
    from sqlalchemy import create_engine

    reviewer = {"tenant": "tenant-0", "actor": "perf", "scopes": ["submission:review", "eval:read", "trace:read"]}
    os.environ["KB_EVAL_TOKENS"] = json.dumps({
        bench.REVIEWER_TOKEN: reviewer, "perf-tenant-reader": {**reviewer, "scopes": ["dataset:read"]},
    })
    url = "sqlite:///fixed.db"
    engine = create_engine(url)
    try:
        bench.seed(engine, scale, 1, False)
        requests = bench.make_requests(bench.build_client(engine))
        paths = {str(n): {name: measure(request, n, samples, bench._cache.clear)
                          for name, request in requests.items()} for n in levels}
    finally:
        engine.dispose()
    return {"paths": paths, "fixed": probe(url, scale), "mixed": probe("sqlite:///mixed.db", 4, mixed=True)}


def identity(root, revision):
    def git(*args):
        return subprocess.check_output(["git", "-C", root, *args], text=True).strip()

    if not (root / "website/backend/app/main.py").is_file():
        raise ValueError(f"Expected a KB-Bench worktree at {root}")
    return {"head": git("rev-parse", "HEAD"), "tree": git("rev-parse", "HEAD^{tree}"),
            "remote_revision": revision, "dirty": bool(git("status", "--porcelain"))}


def aggregate(rounds):
    result = {"fixed": rounds[0]["fixed"], "mixed": rounds[0]["mixed"], "paths": {}}
    for level, metrics in rounds[0]["paths"].items():
        result["paths"][level] = {}
        for name in metrics:
            rows = [sample["paths"][level][name] for sample in rounds]
            summary = {k: statistics.median(row[k] for row in rows) for k in rows[0] if k != "latencies_ms"}
            result["paths"][level][name] = {**summary, "rounds": rows}
    return result


def baseline_reference(scale, name):
    source = Path(__file__).resolve().parent / "fixtures/read-8k-base.csv"
    with source.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            if row["path"] == name and int(row["pending"]) == scale and int(row["tasks"]) == 10 * scale:
                return {"p95_ms_old": float(row["p95_ms_old"]), "p95_ms_new": float(row["p95_ms_new"])}
    return {}


def comparisons(report):
    # 原始 CSV 无同机记录。仅列参照，避免误将跨机 P95 当成已达标。
    report["rfc_historical"] = {
        name: {**baseline_reference(report["scale"], name), "target_drop_pct": TARGETS.get(name),
               "candidate_p95_ms": row["p95_ms"], "verdict": "unverified"}
        for name, row in report["paths"].get("1", {}).items()
    }
    failures = [f"{key}: SQL > 3" for key, probe in report["fixed"].items() if probe["sql"] > 3]
    report["phase3_regression"] = []
    if "baseline" not in report:
        return failures
    for fixture in ("fixed", "mixed"):
        for name, probe in report[fixture].items():
            if probe["sha256"] != report["baseline"][fixture][name]["sha256"]:
                failures.append(f"{fixture}/{name}: response mismatch")
    formal = (report["rounds"] >= 3 and report["samples"] >= 100 and {"1", "8", "32"} <= report["paths"].keys()
              and not any(tree["dirty"] for tree in report["sources"].values()))
    for level, paths in report["paths"].items():
        for name, row in paths.items():
            before = report["baseline"]["paths"][level][name]
            delta = {key: 100 * (row[key] / before[key] - 1)
                     for key in ("p95_ms", "throughput_rps", "alloc_peak_bytes")}
            exceeded = max(delta["p95_ms"], delta["alloc_peak_bytes"], -delta["throughput_rps"]) > 5 + 1e-9
            if formal and exceeded:
                failures.append(f"{level}/{name}: regression > 5%")
            report["phase3_regression"].append({"concurrency": level, "path": name, "delta_pct": delta,
                                                "verdict": ("fail" if exceeded else "pass") if formal else "smoke"})
    return failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scale", type=int, default=200)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--samples", type=int, default=100)
    parser.add_argument("--concurrency", default="1,8,32")
    parser.add_argument("--out", type=Path, default=HERE / "results/recheck-concurrency.json")
    parser.add_argument("--compare-tree", type=Path)
    parser.add_argument("--revision")
    parser.add_argument("--baseline-revision")
    options = parser.parse_args()
    levels = [int(value) for value in options.concurrency.split(",")]
    if sys.flags.optimize or tracemalloc.is_tracing():
        parser.error("Run with assertions enabled and without an external allocation tracer")
    if min(options.scale, options.samples, options.rounds, *levels) < 1:
        parser.error("scale, samples, rounds and concurrency must be positive")
    trees = {"candidate": REPO}
    if options.compare_tree:
        trees["baseline"] = options.compare_tree.resolve()
    report = {
        "scale": options.scale, "rounds": options.rounds, "samples": options.samples,
        "fixture": {"pending": options.scale, "tasks": 10 * options.scale, "tenants": 1,
                    "mixed": {"scale": 4, "tenants": 2, "edge_cases": True}},
        "environment": {"machine": platform.node(), "platform": platform.platform(), "cpu_count": os.cpu_count(),
                        "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
                        "packages": {p: version(p) for p in ("fastapi", "starlette", "httpx", "sqlalchemy", "pydantic", "anyio")}},
        "scripts": {f: hashlib.sha256((HERE / f).read_bytes()).hexdigest()
                    for f in ("recheck_concurrency.py", "read_paths_bench.py", "read_probes.py")},
        "sources": {k: identity(root, options.revision if k == "candidate" else options.baseline_revision)
                    for k, root in trees.items()},
    }
    runs = {k: [] for k in trees}
    for i in range(options.rounds):
        for key in (reversed(trees) if i % 2 else trees):
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as work:
                env = dict(os.environ, KB_PERF_TREE=str(trees[key]), PYTHONHASHSEED="0", KB_DB="unused.db")
                args = [sys.executable, "-B", str(HERE / "recheck_concurrency.py"), "--worker",
                        json.dumps([options.scale, options.samples, levels])]
                runs[key].append(json.loads(subprocess.check_output(args, env=env, cwd=work)))
                print(f"{key}: round {i + 1}/{options.rounds}", flush=True)
    for key, rounds in runs.items():
        if key == "candidate":
            report.update(aggregate(rounds))
        else:
            report[key] = aggregate(rounds)
    report["failures"] = comparisons(report)
    for key, rounds in runs.items():
        before = report["sources"][key]
        if identity(trees[key], before["remote_revision"]) != before:
            report["failures"].append(f"{key}: checkout changed during measurement")
        if any(r[f] != rounds[0][f] for f in ("fixed", "mixed") for r in rounds[1:]):
            report["failures"].append(f"{key}: unstable probes")
    options.out.parent.mkdir(parents=True, exist_ok=True)
    options.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(options.out, report["failures"])
    return int(bool(report["failures"]))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        print(json.dumps(one_round(*json.loads(sys.argv[2]))))
    else:
        raise SystemExit(main())
