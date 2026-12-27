"""第二阶段任务 02：切换前只读清单、迁移演练与回滚防护。"""

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import Base
from app.evaluation_queue import check_external_cutover, external_cutover_report
from app.models import (Evaluation, EvaluationJob, EvaluationPlan, EvidenceUpload, EvaluationSubmission,
                        Submission)

FUTURE = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
PAST = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()


@pytest.fixture
def store(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'cutover.db').as_posix()}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    with sessions.begin() as db:
        db.add(EvaluationPlan(id="plan_base", request_digest="d" * 64, snapshot={"execution_mode": "external"}))
    return engine, sessions


def _fingerprint(engine):
    """逐表内容指纹：证明清单与检查全程只读。"""
    state = {}
    with engine.connect() as connection:
        tables = [row[0] for row in connection.exec_driver_sql(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        for table in tables:
            rows = connection.exec_driver_sql(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
            state[table] = hash(repr(rows))
    return state


def _backlog(store, *, execution=False, cancelling=False, v1=False, v2=False,
             local_plan=None, upload=False, exports=0):
    engine, sessions = store
    with sessions.begin() as db:
        if execution:
            db.add(EvaluationJob(id="execute_x", resource_id="eval_x", kind="execute", status="queued"))
            db.add(EvaluationJob(id="execute_certified_x", resource_id="eval_c", kind="execute_certified",
                                 status="running", lease_until=datetime.now(timezone.utc) + timedelta(minutes=5)))
        if cancelling:
            db.add(Evaluation(id="eval_c", plan_id="plan_base", tenant="local", actor="a",
                              status="cancel_requested"))
        if v1:
            db.add(Submission(id="legacy_1", model="m", harness="h", status="pending"))
        if v2:
            db.add(EvaluationSubmission(id="sub_v2", plan_id="plan_base", tenant="local", actor="a",
                                        source="external", trust_level="server_verified",
                                        scoring_status="scored", review_status="pending"))
        if local_plan:
            db.add(EvaluationPlan(id="plan_old", request_digest="e" * 64, snapshot={
                "execution_mode": "local", "expires_at": FUTURE if local_plan == "valid" else PAST}))
        if upload:
            db.add(EvidenceUpload(id="upload_open", capability="c", request_data={}, archive=None))
        for index in range(exports):
            db.add(EvaluationJob(id=f"score_export_{index}", resource_id="sub_v2", kind="score_export",
                                 status="queued"))


def test_report_classifies_blockers_and_stays_read_only(store):
    _backlog(store, execution=True, cancelling=True, v1=True, v2=True,
             local_plan="valid", upload=True, exports=3)
    engine, sessions = store
    before = _fingerprint(engine)
    with sessions() as db:
        report = external_cutover_report(db)
    assert report == {
        "execution_queue": 1, "certified_queue": 1, "cancelling_runs": 1,
        "v1_pending_reviews": 1, "v2_pending_reviews": 1, "active_local_plans": 1,
        "active_managed_plans": 0, "unfinished_uploads": 1, "uploaded_unsubmitted": 0, "export_backlog": 3,
    }
    assert _fingerprint(engine) == before, "只读清单不得改动数据库"
    with sessions() as db, pytest.raises(RuntimeError, match="执行作业"):
        check_external_cutover(db)
    assert _fingerprint(engine) == before, "切换检查同样不得改动数据库"


def test_v1_pending_alone_blocks_with_inventory(store, capsys):
    _backlog(store, v1=True)
    engine, sessions = store
    with sessions() as db, pytest.raises(RuntimeError, match="v1 待审直报"):
        check_external_cutover(db)
    inventory = capsys.readouterr().out
    assert "v1_pending_reviews" in inventory and "执行作业" not in inventory.split("切换受阻")[1][:200]


def test_drained_database_passes_with_handover_counts(store):
    """v2 待审、导出积压、有效旧计划与未完成上传只移交，不阻塞。"""
    _backlog(store, v2=True, local_plan="valid", upload=True, exports=2)
    engine, sessions = store
    with sessions() as db:
        check_external_cutover(db)  # 不抛错
        report = external_cutover_report(db)
    assert report["execution_queue"] == 0 and report["certified_queue"] == 0
    assert report["v1_pending_reviews"] == 0
    assert report["v2_pending_reviews"] == 1 and report["export_backlog"] == 2
    assert report["active_local_plans"] == 1 and report["unfinished_uploads"] == 1


def test_expired_local_plans_are_not_active(store):
    _backlog(store, local_plan="expired")
    engine, sessions = store
    with sessions() as db:
        assert external_cutover_report(db)["active_local_plans"] == 0


def test_v1_pending_after_rollback_blocks_recutover(store):
    """演练：排空通过 → 回滚旧版产生新 v1 直报 → 再次切换必须被拦。"""
    engine, sessions = store
    with sessions() as db:
        check_external_cutover(db)
    _backlog(store, v1=True)
    with sessions() as db, pytest.raises(RuntimeError, match="v1 待审直报"):
        check_external_cutover(db)


def _old_image(path):
    # No site packages or application code from the new image.
    script = Path(__file__).resolve().parents[1] / "app" / "cutover.py"
    return subprocess.run([sys.executable, "-I", "-S", "-"], input=script.read_text(encoding="utf-8"),
                          text=True, capture_output=True, env={**os.environ, "KB_DB": str(path)})


def test_only_cancellation_blocks_both_checks(store):
    _backlog(store, cancelling=True)
    engine, sessions = store
    before = _fingerprint(engine)
    with sessions() as db, pytest.raises(RuntimeError, match="取消"):
        check_external_cutover(db)
    cli = _old_image(engine.url.database)
    assert cli.returncode == 2 and json.loads(cli.stdout)["cancelling_runs"] == 1
    assert _fingerprint(engine) == before


def test_old_image_inventory_matches_handover_and_excludes_accepted_uploads(store):
    _backlog(store, upload=True, local_plan="valid")
    engine, sessions = store
    with sessions.begin() as db:
        for mode in ("external", "managed"):
            db.add(EvaluationPlan(id=mode, request_digest=mode,
                                  snapshot={"execution_mode": mode, "expires_at": FUTURE}))
        for key in ("staged", "submitted", "assessed"):
            db.add(EvidenceUpload(id=key, capability="private", request_data={}, archive=b"private",
                                  assessment={"scored": True} if key == "assessed" else None))
        db.add(EvaluationSubmission(id="sub", plan_id="external", tenant="tenant", actor="actor",
                                    source="external", trust_level="server_verified", upload_id="submitted"))
    before = _fingerprint(engine)
    with sessions() as db:
        check_external_cutover(db)
        report = external_cutover_report(db)
    assert report["active_local_plans"] == report["active_managed_plans"] == 1
    assert report["unfinished_uploads"] == report["uploaded_unsubmitted"] == 1
    cli = _old_image(engine.url.database)
    assert cli.returncode == 0 and json.loads(cli.stdout) == report
    assert _fingerprint(engine) == before


def test_old_image_does_not_initialize_missing_database(tmp_path):
    missing = tmp_path / "missing.db"
    assert _old_image(missing).returncode != 0
    assert not missing.exists()
