"""评测集发现与加载。

约定：评测集是 evalset.jsonl（题目-答案-证据 jsonl），冻结版本放在
benchmark/<track>/versions/<ver>/evalset.jsonl；工作目录评测集可以直接
放在 track 目录下。本模块按该约定自动发现，供 CLI list/run 使用。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
BENCH_ROOT = REPO_ROOT / "benchmark"

_VER_RE = re.compile(r"^v(\d+)(?:\.(\d+))?(?:\.(\d+))?$")


def _ver_key(v: str) -> tuple[int, int, int]:
    """v0.1.1 → (0, 1, 1)；非 semver 形态排在最后。"""
    m = _VER_RE.match(v)
    if not m:
        return (-1, -1, -1)
    return (int(m.group(1)), int(m.group(2) or 0), int(m.group(3) or 0))


def discover_evalsets() -> list[dict]:
    """发现 benchmark/ 下全部 evalset.jsonl。

    返回 [{track, version, path}]，按 track 分组、version 降序排列。
    """
    out: list[dict] = []
    if not BENCH_ROOT.is_dir():
        return out
    for p in BENCH_ROOT.rglob("evalset.jsonl"):
        rel = p.relative_to(BENCH_ROOT)
        parts = rel.parts  # e.g. ("knowledge", "versions", "v0.1.1", "evalset.jsonl")
        track = parts[0]
        version = parts[2] if len(parts) >= 3 and parts[1] == "versions" else "(工作目录)"
        out.append({"track": track, "version": version, "path": str(p)})
    out.sort(key=lambda e: (e["track"], tuple(-x for x in _ver_key(e["version"]))))
    return out


def default_evalset() -> str:
    """默认评测集 = knowledge 线最新冻结版本。"""
    cands = [e for e in discover_evalsets() if e["track"] == "knowledge"]
    if not cands:
        raise FileNotFoundError("benchmark/ 下未发现任何 evalset.jsonl")
    cands.sort(key=lambda e: _ver_key(e["version"]), reverse=True)
    return cands[0]["path"]


def resolve_dataset(spec: str = "") -> dict:
    """解析数据集寻址（harbor 的 dataset@version 语义）。

    支持：
      - ""                    → knowledge 线最新冻结版本
      - "knowledge@v0.1.1"    → track@version
      - "basic@v1.0"          → track@version（version 省略 = 该 track 最新）
      - "<path/to/evalset>"   → 直接路径
    返回 {"path", "track", "version"}。
    """
    spec = (spec or "").strip()
    if not spec:
        path = default_evalset()
        return {"path": path, "track": "knowledge", "version": Path(path).parent.name}
    if "@" in spec:
        track, _, version = spec.partition("@")
        hits = [e for e in discover_evalsets() if e["track"] == track]
        if version:
            hits = [e for e in hits if e["version"] == version]
        if not hits:
            raise FileNotFoundError(
                f"未找到评测集 {spec}（可用: benchmark/<track>/versions/<ver>/evalset.jsonl）"
            )
        hits.sort(key=lambda e: _ver_key(e["version"]), reverse=True)
        e = hits[0]
        return {"path": e["path"], "track": e["track"], "version": e["version"]}
    p = Path(spec)
    if p.is_file():
        return {"path": str(p.resolve()), "track": p.parent.parent.name, "version": p.parent.name}
    raise FileNotFoundError(f"评测集不存在: {spec}")


def load_evalset(path: str | Path, accepted_only: bool = True) -> list[dict]:
    """加载评测集；默认只取 ACCEPTED（或未标注状态）条目，补齐缺省 id。"""
    rows: list[dict] = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            r = json.loads(line)
            if accepted_only and r.get("status") not in (None, "ACCEPTED"):
                continue
            rows.append(r)
    for i, r in enumerate(rows, 1):
        r.setdefault("id", f"eval-{i:03d}")
    return rows
