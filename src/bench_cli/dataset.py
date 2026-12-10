"""Local dataset inspection and structural checks for metrics files."""

import json
from collections import Counter
from pathlib import Path

from .evalsets import resolve_dataset


def _rows(path):
    rows = []
    with Path(path).open(encoding="utf-8") as source:
        for line_no, line in enumerate(source, 1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except ValueError:
                value = None
            rows.append((line_no, value))
    return rows


def _accepted(rows):
    return [row for _, row in rows if row.get("status") in (None, "ACCEPTED")]


def _dataset_rows(path):
    rows = _rows(path)
    if any(not isinstance(row, dict) for _, row in rows):
        raise ValueError("评测集各行必须为 JSON 对象")
    return rows


def collect_info(path):
    snapshot = Path(path).resolve(strict=True)
    rows = _dataset_rows(snapshot)
    accepted = _accepted(rows)
    return {
        "path": str(snapshot),
        "stats": {
            "total": len(rows),
            "accepted": len(accepted),
            **{f"by_{name}": dict(Counter(row.get(name) or "-" for row in accepted))
               for name in ("difficulty", "strategy", "question_type")},
        },
    }


def validate_results(results_path, spec=""):
    rows = _rows(results_path)
    expected = None
    if spec:
        expected = {row.get("id") for row in _accepted(_dataset_rows(resolve_dataset(spec)["path"]))}
    issues = []
    seen = set()
    totals = Counter()
    for number, row in rows:
        if not isinstance(row, dict):
            issues.append({"line": number, "code": "INVALID_JSON_OBJECT"})
            continue
        task_id = row.get("id")
        if not isinstance(task_id, str) or not task_id.strip():
            issues.append({"line": number, "code": "INVALID_TASK_ID"})
            continue
        if task_id in seen:
            issues.append({"line": number, "code": "DUPLICATE_TASK_ID"})
            continue
        seen.add(task_id)
        if expected is not None and task_id not in expected:
            issues.append({"line": number, "code": "UNKNOWN_TASK_ID"})
            continue
        metrics = row["metrics"] if isinstance(row.get("metrics"), dict) else {}
        passed = row.get("pass", row.get("pass_", metrics.get("pass")))
        retrieved = row.get("retrieval_hit", metrics.get("retrieval_hit"))
        if not isinstance(passed, bool) or (retrieved is not None and not isinstance(retrieved, bool)):
            issues.append({"line": number, "code": "INVALID_METRIC"})
            continue
        totals["checked"] += 1
        totals["passed"] += int(passed)
    if not rows:
        issues.append({"code": "EMPTY_RESULTS"})
    return {"file": str(results_path), "rows": len(rows), "valid": not issues,
            "checked": totals["checked"], "passed": totals["passed"], "issues": issues}
