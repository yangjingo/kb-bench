"""第二阶段任务 14：本地 SQLite 副本恢复的最小演练（不能替代 Docker/真实网关）。

把现有开发库用 SQLite 在线备份 API 复制到临时目录，检查完整性、逐表计数一致，
再以该副本启动 FastAPI TestClient 验证健康检查与公开只读入口。
真实容器、真实网关和生产一致性快照不在本脚本范围，需在获准环境另行验收。
运行（后端环境）：uv run --no-sync python ../../tests/perf/restore_drill_local.py
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "website/backend"
TABLES = ("dataset_versions", "evaluation_plans", "evaluation_submissions", "assessment_sets",
          "evaluation_jobs", "submission_artifacts")


def counts(connection):
    return {table: connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in TABLES}


def digest(connection):
    values = []
    for table in TABLES:
        rows = connection.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
        values.append([table, [hashlib.sha256(repr(row).encode()).hexdigest() for row in rows]])
    return hashlib.sha256(repr(values).encode()).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=BACKEND / "kb.db")
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parent / "results/restore-drill.json")
    options = parser.parse_args()
    if not options.db.exists():
        print(f"missing {options.db}", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as work:
        restored = Path(work) / "restored.db"
        with sqlite3.connect(options.db) as source, sqlite3.connect(restored) as target:
            source.backup(target)
        with sqlite3.connect(restored) as connection:
            integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
            original = sqlite3.connect(options.db)
            original_counts, restored_counts = counts(original), counts(connection)
            original_digest, restored_digest = digest(original), digest(connection)
            original.close()
        os.environ["KB_DB"] = str(restored)
        os.environ.setdefault("KB_ARTIFACT_ROOT", str(Path(work) / "artifacts"))
        sys.path.insert(0, str(REPO))
        sys.path.insert(0, str(BACKEND))
        from fastapi.testclient import TestClient

        from app.main import app

        with TestClient(app) as client:
            health = client.get("/healthz")
            board = client.get("/api/v1/leaderboard")
            session = client.get("/api/auth/session")
        from app.db import engine
        engine.dispose()
        report = {
            "source": str(options.db), "integrity_check": integrity,
            "counts_match": original_counts == restored_counts, "digest_match": original_digest == restored_digest,
            "counts": restored_counts, "healthz": health.status_code,
            "leaderboard": board.status_code, "session": session.status_code,
            "docker": "unavailable", "real_gateway": "not_configured", "production_copy": "not_available",
        }
        options.out.parent.mkdir(parents=True, exist_ok=True)
        import json
        options.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False, indent=2))
        ok = (integrity == "ok" and report["counts_match"] and report["digest_match"]
              and health.status_code == 200 and board.status_code in (200, 404)
              and session.status_code == 200)
        return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
