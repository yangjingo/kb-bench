"""第二阶段任务 13：集成后 1/8/32 并发读路径复测。

复用 04 的固定夹具与请求，每档并发预热后跑 3 轮 × 100 次请求；
输出每轮 P50/P95 与吞吐，供与 04 代码同脚本对比（中位数）。
运行（后端环境）：uv run --no-sync python ../../tests/perf/recheck_concurrency.py
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "website/backend"
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import read_paths_bench as bench  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402

PATHS = ("review", "groups", "entries", "tasks", "overview")


def timed(request):
    started = time.perf_counter()
    response = request()
    latency = (time.perf_counter() - started) * 1000
    assert response.status_code == 200, response.text[:200]
    return latency


def measure(requests, concurrency, rounds, samples):
    out = {}
    for name in PATHS:
        request = requests[name]
        for _ in range(5):
            assert request().status_code == 200
        results = []
        for _ in range(rounds):
            bench._cache.clear()
            started = time.perf_counter()
            if concurrency == 1:
                latencies = [timed(request) for _ in range(samples)]
            else:
                with ThreadPoolExecutor(max_workers=concurrency) as pool:
                    latencies = list(pool.map(lambda _: timed(request), range(samples)))
            elapsed = time.perf_counter() - started
            ordered = sorted(latencies)
            results.append({
                "p50_ms": round(statistics.median(latencies), 3),
                "p95_ms": round(ordered[max(0, int(round(0.95 * len(ordered))) - 1)], 3),
                "mean_ms": round(statistics.fmean(latencies), 3),
                "throughput_rps": round(samples / elapsed, 1),
            })
        out[name] = {
            "p50_ms": round(statistics.median(row["p50_ms"] for row in results), 3),
            "p95_ms": round(statistics.median(row["p95_ms"] for row in results), 3),
            "mean_ms": round(statistics.median(row["mean_ms"] for row in results), 3),
            "throughput_rps": round(statistics.median(row["throughput_rps"] for row in results), 1),
            "rounds": results,
        }
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scale", type=int, default=200)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--samples", type=int, default=100)
    parser.add_argument("--concurrency", default="1,8,32")
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parent / "results/recheck-concurrency.json")
    options = parser.parse_args()
    os.environ.setdefault("KB_EVAL_TOKENS", json.dumps({bench.REVIEWER_TOKEN: {
        "tenant": "tenant-0", "actor": "perf",
        "scopes": ["submission:review", "eval:read", "trace:read"]}}))
    os.environ.setdefault("PYTHONPATH", str(REPO))
    report = {"scale": options.scale, "rounds": options.rounds, "samples": options.samples,
              "paths": {}, "fixture": {"pending": options.scale, "tasks": 10 * options.scale, "tenants": 1}}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as work:
        engine = create_engine(f"sqlite:///{Path(work).as_posix()}/perf.db")
        started = time.perf_counter()
        bench.seed(engine, options.scale, 1, False)
        report["seed_seconds"] = round(time.perf_counter() - started, 1)
        requests = bench.make_requests(bench.build_client(engine))
        for concurrency in (int(value) for value in options.concurrency.split(",")):
            report["paths"][str(concurrency)] = measure(requests, concurrency, options.rounds, options.samples)
            print(json.dumps({"concurrency": concurrency, "measured": True}, ensure_ascii=False))
        engine.dispose()
    options.out.parent.mkdir(parents=True, exist_ok=True)
    options.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: {name: {"p95_ms": row["p95_ms"], "throughput_rps": row["throughput_rps"]}
                              for name, row in metrics.items()}
                       for key, metrics in report["paths"].items()}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
