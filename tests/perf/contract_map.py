"""第二阶段任务 04：旧版 67 操作清单到当前契约的映射。

对照历史 837 次请求基线（http-contract-base.csv，取自 9d6eea2 审计）与当前
OpenAPI 导出，逐项标记 kept / retired-approved / added。已批准退役与语义变化
以 RFC 0002 与重构日志为准；kept 操作的响应契约由 CI 的 oasdiff 把关。
运行：uv run --no-sync python tests/perf/contract_map.py [--out 结果目录]
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "website/backend"
BASE_CSV = Path(__file__).resolve().parent / "fixtures/http-contract-base.csv"

# RFC 0002 D3-A：已批准退役的 v1 写入口。
RETIRED_APPROVED = {
    "DELETE /api/v1/submissions/{submission_id}", "POST /api/v1/submissions",
    "GET /api/v1/playground/votes", "POST /api/v1/playground/votes",
    "POST /api/v1/admin/submissions/{submission_id}/reject",
    "POST /api/v1/admin/submissions/{submission_id}/verify",
    "POST /api/v1/playground/answer", "POST /api/v1/playground/arena",
    "POST /api/v1/playground/sample", "POST /api/v1/questions/bulk",
}
SEMANTIC_NOTES = {
    "POST /api/v2/evaluations/plan": "仅接受 external；旧模式返回 422 EXTERNAL_ONLY",
    "GET /api/v1/leaderboard": "只读历史 v1 榜单，不再接收写入",
    "GET /api/v2/submissions": "先鉴权筛选再分页；审核列表读最新评分",
}


def current_operations() -> dict[str, int]:
    sys.path.insert(0, str(BACKEND))
    from app.main import app  # 需要后端环境；全量契约含 v1 只读与认证操作

    operations = {}
    for path, methods in app.openapi()["paths"].items():
        for method, spec in methods.items():
            if method == "parameters" or not isinstance(spec, dict):
                continue
            operations[f"{method.upper()} {path}"] = 0
    return operations


def baseline_rows() -> dict[str, int]:
    rows = {}
    with BASE_CSV.open(encoding="utf-8-sig", newline="") as source:
        for row in csv.DictReader(source):
            requests = sum(int(part.split("=")[1]) for part in row["baseline"].split())
            rows[row["operation"]] = requests
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parent / "results")
    options = parser.parse_args()
    options.out.mkdir(parents=True, exist_ok=True)

    baseline = baseline_rows()
    current = current_operations()
    gaps = []
    mapping = []
    for operation, requests in sorted(baseline.items()):
        if operation in current:
            status = "kept"
        elif operation in RETIRED_APPROVED:
            status = "retired-approved"
        else:
            status = "retired-unplanned"
            gaps.append(operation)
        mapping.append({"operation": operation, "baseline_requests": requests, "status": status,
                        "note": SEMANTIC_NOTES.get(operation, "")})
    for operation in sorted(set(current) - set(baseline)):
        mapping.append({"operation": operation, "baseline_requests": 0, "status": "added", "note": ""})

    target = options.out / "contract-map.csv"
    with target.open("w", encoding="utf-8", newline="") as sink:
        writer = csv.DictWriter(sink, fieldnames=("operation", "baseline_requests", "status", "note"))
        writer.writeheader()
        writer.writerows(mapping)
    summary = {
        "baseline_operations": len(baseline), "baseline_requests": sum(baseline.values()),
        "kept": sum(1 for row in mapping if row["status"] == "kept"),
        "retired_approved": sum(1 for row in mapping if row["status"] == "retired-approved"),
        "retired_unplanned": len(gaps), "added": sum(1 for row in mapping if row["status"] == "added"),
        "gaps": gaps,
    }
    (options.out / "contract-map.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 1 if gaps else 0


if __name__ == "__main__":
    raise SystemExit(main())
