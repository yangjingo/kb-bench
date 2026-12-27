"""Inspect local dataset snapshots and order frozen versions."""

import json
import re
from collections import Counter
from pathlib import Path

_VER_RE = re.compile(r"^v(\d+)(?:\.(\d+))?(?:\.(\d+))?$")


def _ver_key(v: str) -> tuple[int, int, int]:
    """v0.1.1 → (0, 1, 1)；非 semver 形态排在最后。"""
    m = _VER_RE.match(v)
    if not m:
        return (-1, -1, -1)
    return (int(m.group(1)), int(m.group(2) or 0), int(m.group(3) or 0))


def collect_info(path):
    snapshot = Path(path).resolve(strict=True)
    with snapshot.open(encoding="utf-8") as source:
        rows = [json.loads(line) for line in source if line.strip()]
    if any(not isinstance(row, dict) for row in rows):
        raise ValueError("评测集各行必须为 JSON 对象")
    accepted = [row for row in rows if row.get("status") in (None, "ACCEPTED")]
    return {
        "path": str(snapshot),
        "stats": {
            "total": len(rows),
            "accepted": len(accepted),
            **{f"by_{name}": dict(Counter(row.get(name) or "-" for row in accepted))
               for name in ("difficulty", "strategy", "question_type")},
        },
    }
