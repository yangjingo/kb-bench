"""第二阶段任务 04：可复跑的服务端读路径性能基线。

方法沿用 9d6eea2 审计（fixtures/read-8k-base.csv）：进程内 FastAPI + 隔离 SQLite，
固定 ORM 合成夹具（N 已审核 + N 待审已评分提交、10N 道公开单选、每提交一条评分集）。
测量待审、榜单分组、榜单明细、题目列表与概览五条路径的 SQL 数、P50/P95、串行吞吐、
单请求分配峰值与响应摘要哈希。夹具另含混合状态与多租户变体。

运行（后端环境）：uv run --no-sync python tests/perf/read_paths_bench.py [--quick]
输出写入 tests/perf/results/。SQL 数超过 3 条即失败（RFC 硬门槛）。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import statistics
import sys
import tempfile
import time
import tracemalloc
from datetime import datetime, timedelta, timezone
from pathlib import Path

from recheck_concurrency import baseline_reference

REPO = Path(os.environ.get("KB_PERF_TREE", Path(__file__).resolve().parents[2]))
BACKEND = REPO / "website/backend"
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, event  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.api import _cache  # noqa: E402
from app.db import Base, get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import (AssessmentSet, DatasetTask, DatasetVersion,  # noqa: E402
                        EvaluationPlan, EvaluationSubmission)

REVIEWER_TOKEN = "perf-review-token"
DATASET = "synthetic@one"
DIGEST = "c" * 64


def build_client(engine):
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)

    def override():
        with sessions() as session:
            yield session

    app.dependency_overrides[get_db] = override
    _cache.clear()
    return TestClient(app)


def seed(engine, scale, tenants, mixed, *, edge_cases=False):
    """固定合成夹具：N 已审核 + N 待审（均已评分，各一条评分集）+ 10N 道公开题。"""
    Base.metadata.create_all(engine)
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    dataset = {
        "id": DATASET, "track": "synthetic", "version": "one", "tenant": "local",
        "visibility": "public", "source_revision": "perf", "status": "frozen",
        "manifest": {"task_count": 10 * scale, "manifest_digest": "b" * 64}, "profile_config": {},
    }
    tasks = [{
        "dataset_id": DATASET, "task_id": f"t-{index}", "position": index,
        "public": {"id": f"t-{index}", "status": "ACCEPTED", "question": f"Q{index}", "difficulty": "L1",
                   "question_type": "fact", "format": "single",
                   "options": [{"label": "A", "text": "甲"}, {"label": "B", "text": "乙"}]},
        "golden": {"answer": ["A"]}, "rules": {"kind": "exact_match"},
    } for index in range(10 * scale)]
    plans, submissions, sets = [], [], []
    for tenant_index in range(tenants):
        tenant = f"tenant-{tenant_index}"
        for index in range(scale):
            plan_id = f"plan_{tenant_index}_{index}"
            plans.append({
                "id": plan_id, "request_digest": str(index % 10) * 64,
                "snapshot": {
                    "dataset": DATASET, "profile": "full", "profile_version": "knowledge/1",
                    "dataset_digest": "a" * 64, "task_list_digest": "b" * 64,
                    "repeat_count": 1, "budget": None, "environment_protocol": "external",
                    "verifier_digest": DIGEST, "verifier_version": "dspy-judge/1",
                    "visibility": "public", "execution_mode": "external",
                    "agent_config_id": f"cfg_{tenant_index}_{index}",
                    "agent_config": {"model": {"name": f"model-{tenant_index}-{index}", "snapshot": "snap"},
                                     "harness": {"name": "Pi", "revision": "1.0"}},
                },
            })
            states = [("verified", now - timedelta(minutes=scale - index))]
            if mixed and index % 10 == 0:
                states.append(("rejected", now - timedelta(minutes=scale - index)))
            states.append(("pending", now + timedelta(minutes=index)))
            for review_status, created_at in states:
                submission_id = f"sub_{review_status}_{tenant_index}_{index}"
                submissions.append({
                    "id": submission_id, "plan_id": plan_id, "tenant": tenant, "actor": "perf",
                    "source": "external", "trust_level": "server_verified", "created_at": created_at,
                    "scoring_status": "scored", "review_status": review_status,
                    "reviewed_set_id": f"asmt_{submission_id}" if review_status == "verified" else None,
                })
                sets.append({
                    "id": f"asmt_{submission_id}", "submission_id": submission_id,
                    "verifier_digest": DIGEST, "rules_digest": DIGEST,
                    "summary": {"overall": 100.0, "passed": 30, "total": 30, "complete": True,
                                "coverage": {"submitted": 30, "expected": 30, "rate": 1.0}},
                    "created_at": created_at,
                })
                if edge_cases and review_status == "verified":
                    if index in (0, 1):  # 旧记录未绑定可回退，已绑定记录仍用审核时评分
                        if index == 0:
                            submissions[-1]["reviewed_set_id"] = None
                        sets.append({**sets[-1], "id": f"new_{submission_id}", "created_at": now})
                    elif index == 2:
                        plans[-1]["snapshot"].update(visibility="hidden", profile="certified", repeat_seeds=[42],
                                                     scoring_rules_digest=DIGEST)
                        submissions[-1]["trust_level"] = "certified"
                    elif index == 3:
                        submissions[-1]["review_status"] = "rejected"
    with engine.begin() as connection:
        connection.execute(DatasetVersion.__table__.insert().values(dataset))
        connection.execute(DatasetTask.__table__.insert(), tasks)
        connection.execute(EvaluationPlan.__table__.insert(), plans)
        connection.execute(EvaluationSubmission.__table__.insert(), submissions)
        connection.execute(AssessmentSet.__table__.insert(), sets)


def make_requests(client):
    auth = {"X-Api-Token": REVIEWER_TOKEN}
    board = {"board_id": None}

    def review():
        return client.get("/api/v2/submissions", params={"status": "pending", "limit": 20}, headers=auth)

    def groups():
        response = client.get("/api/v2/leaderboards", params={"dataset": DATASET, "profile": "full"})
        items = response.json().get("items") or []
        board["board_id"] = items[0]["board_id"] if items else None
        return response

    def entries():
        if not board["board_id"]:
            groups()
        return client.get(f"/api/v2/leaderboards/{board['board_id']}/entries",
                          params={"verified_only": "true", "limit": 20})

    def tasks():
        return client.get(f"/api/v2/datasets/{DATASET}/tasks", params={"limit": 20})

    def overview():
        return client.get(f"/api/v2/datasets/{DATASET}/overview")

    return {"review": review, "groups": groups, "entries": entries, "tasks": tasks, "overview": overview}


def measure(engine, name, request, rounds, samples):
    statements = []

    def count(*_args):
        statements.append(1)

    event.listen(engine, "before_cursor_execute", count)
    try:
        response = request()
        assert response.status_code == 200, f"{name} 返回 {response.status_code}: {response.text[:200]}"
        digest = hashlib.sha256(
            json.dumps(response.json(), sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        latencies, sql_counts, alloc_peak = [], [], 0.0
        for _ in range(rounds):
            for _ in range(samples):
                _cache.clear()
                del statements[:]
                started = time.perf_counter()
                response = request()
                elapsed_ms = (time.perf_counter() - started) * 1000
                assert response.status_code == 200, f"{name} 返回 {response.status_code}"
                latencies.append(elapsed_ms)
                sql_counts.append(len(statements))
            # 另跑分配测量，计时批次不启用 tracemalloc。
            for _ in range(samples):
                _cache.clear()
                statements.clear()
                tracemalloc.start()
                try:
                    assert request().status_code == 200
                    alloc_peak = max(alloc_peak, tracemalloc.get_traced_memory()[1] / 1024)
                finally:
                    tracemalloc.stop()
        return {
            "sql_median": statistics.median(sql_counts), "p50_ms": round(statistics.median(latencies), 3),
            "p95_ms": round(sorted(latencies)[max(0, int(round(0.95 * len(latencies))) - 1)], 3),
            "mean_ms": round(statistics.fmean(latencies), 3),
            "throughput_rps": round(1000 * len(latencies) / sum(latencies), 1),
            "alloc_peak_kb": round(alloc_peak, 1), "sha256": digest,
        }
    finally:
        event.remove(engine, "before_cursor_execute", count)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scales", default="20,200,1000")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--samples", type=int, default=100)
    parser.add_argument("--quick", action="store_true", help="仅小档冒烟（1 轮 × 20 次）")
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parent / "results")
    options = parser.parse_args()
    scales = [int(value) for value in options.scales.split(",")]
    if options.quick:
        scales, options.rounds, options.samples = [20], 1, 20
    os.environ.setdefault("KB_EVAL_TOKENS", json.dumps({REVIEWER_TOKEN: {
        "tenant": "tenant-0", "actor": "perf",
        "scopes": ["submission:review", "eval:read", "trace:read"]}}))
    options.out.mkdir(parents=True, exist_ok=True)

    rows, failures = [], []
    variants = [("base", 1, False), ("mixed", 1, True), ("multi-tenant", 2, False)]
    for scale in scales:
        for label, tenants, mixed in variants:
            if label != "base" and scale != scales[0]:
                continue  # 变体只跑最小档，保持总时长可控
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as work:
                engine = create_engine(f"sqlite:///{Path(work).as_posix()}/perf.db")
                started = time.perf_counter()
                seed(engine, scale, tenants, mixed)
                requests = make_requests(build_client(engine))
                seed_seconds = round(time.perf_counter() - started, 1)
                for name in ("review", "groups", "entries", "tasks", "overview"):
                    metrics = measure(engine, name, requests[name], options.rounds, options.samples)
                    metrics.update({"path": name, "fixture": label, "pending": scale, "tasks": 10 * scale,
                                    "tenants": tenants, "seed_seconds": seed_seconds})
                    metrics["sql_over_limit"] = metrics["sql_median"] > 3
                    metrics["reference"] = baseline_reference(scale, name) if label == "base" else {}
                    rows.append(metrics)
                    if metrics["sql_over_limit"]:
                        failures.append(f"{label}/scale={scale}/{name}: {metrics['sql_median']} 条 SQL")
                print(f"{label} pending={scale} tenants={tenants} 完成（夹具 {seed_seconds}s）")
                engine.dispose()

    target = options.out / "read-paths.csv"
    fields = ("path", "fixture", "pending", "tasks", "tenants", "sql_median", "sql_over_limit", "p50_ms", "p95_ms",
              "mean_ms", "throughput_rps", "alloc_peak_kb", "sha256", "reference")
    for row in rows:
        row["reference"] = json.dumps(row["reference"], ensure_ascii=False)
    with target.open("w", encoding="utf-8", newline="") as sink:
        writer = csv.DictWriter(sink, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    (options.out / "read-paths.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2),
                                                 encoding="utf-8")
    print(f"共 {len(rows)} 项测量 → {target}")
    for failure in failures:
        print("SQL 超限:", failure)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
