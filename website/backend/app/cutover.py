"""External cutover inventory. Also runs on old images via python - < cutover.py."""

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

EXECUTION_JOBS = ("execute_bound", "execute", "execute_retrieval")
CERTIFIED_JOBS = ("execute_certified", "certified_retrieval")
EXPORT_JOBS = ("export", "feedback")
PUBLICATION_JOBS = ("score_export", "client_trace", "run_event")
CUTOVER_BLOCKERS = ("execution_queue", "certified_queue", "cancelling_runs", "v1_pending_reviews")


def inventory(execute):
    """Share the SELECTs between SQLite's read-only CLI and the startup session."""
    jobs = dict(execute("""
        SELECT kind, count(*) FROM evaluation_jobs
        WHERE status IN ('queued', 'running') GROUP BY kind
    """).fetchall())
    plans = dict(execute("""
        SELECT json_extract(snapshot, '$.execution_mode'), count(*) FROM evaluation_plans
        WHERE julianday(json_extract(snapshot, '$.expires_at')) > julianday('now') GROUP BY 1
    """).fetchall())
    empty, staged = execute("""
        SELECT count(*) - count(u.archive), count(u.archive) FROM evidence_uploads u
        WHERE (u.assessment IS NULL OR u.assessment = 'null')
          AND NOT EXISTS (SELECT 1 FROM evaluation_submissions s WHERE s.upload_id = u.id)
    """).fetchone()
    v1 = execute("""
        SELECT count(*) FROM submissions s WHERE status = 'pending'
        AND NOT EXISTS (SELECT 1 FROM evaluation_submissions e WHERE e.id = s.id)
    """).fetchone()[0]
    return {
        "execution_queue": sum(jobs.get(k, 0) for k in EXECUTION_JOBS),
        "certified_queue": sum(jobs.get(k, 0) for k in CERTIFIED_JOBS),
        "cancelling_runs": execute("SELECT count(*) FROM evaluations WHERE status = 'cancel_requested'").fetchone()[0],
        "v1_pending_reviews": v1,
        "v2_pending_reviews": execute("SELECT count(*) FROM evaluation_submissions WHERE review_status = 'pending'").fetchone()[0],
        "active_local_plans": plans.get("local", 0),
        "active_managed_plans": plans.get("managed", 0),
        "unfinished_uploads": empty,
        "uploaded_unsubmitted": staged,
        "export_backlog": sum(jobs.get(k, 0) for k in EXPORT_JOBS + PUBLICATION_JOBS),
    }


if __name__ == "__main__":
    path = Path(os.environ.get("KB_DB") or "/app/data/kb.db").resolve(strict=True)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only = ON")
        db.execute("BEGIN")
        report = inventory(db.execute)
    print(json.dumps(report, indent=2))
    raise SystemExit(2 if any(report[k] for k in CUTOVER_BLOCKERS) else 0)
