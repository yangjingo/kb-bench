"""第二阶段任务 11：评分提交原子性与重评一致性。"""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.auth import secret_digest
from app.evaluation_worker import run_once
from app.models import (
    AssessmentSet, EvaluationAuditEvent, EvaluationJob, EvaluationSubmission, SubmissionTokenUsage,
)
from tests.test_evaluation_api import (
    _plan, _publish, _task, _upload, evaluation_store, offline_gateway, online_store,
)
from tests.test_evidence_validation import _artifact_dataset

assert offline_gateway


def _prepare(client, auth, sessions, tmp_path, kind):
    if kind == "answer":
        _publish(client, auth, "atomic", [_task(0), _task(1)])
        plan = _plan(client, auth, "atomic@fixture")
        rows = [{"task_id": task["id"], "repeat_index": 1, "execution_attempt": 1, "status": "completed",
                 "output": {"answer": "answer-" + task["id"].split("-")[-1]}} for task in plan["tasks"]]
        reference = _upload(client, auth, plan, rows)
    else:
        dataset, task, artifact = _artifact_dataset(tmp_path, sessions)
        plan = _plan(client, auth, dataset)
        import hashlib
        from src.kb_core.bundle import ARTIFACT_PATH

        row = {"task_id": task, "repeat_index": 1, "execution_attempt": 1, "status": "completed",
               "output": {"answer": {"path": ARTIFACT_PATH,
                                     "sha256": hashlib.sha256(artifact).hexdigest()}}}
        reference = _upload(client, auth, plan, [row], artifact=artifact)
    submitted = client.post("/api/v2/submissions", headers=auth, json=reference)
    assert submitted.status_code == 202, submitted.text
    return plan, submitted.json()["submission_id"], submitted.headers["Location"], plan["verifier_version"]


@pytest.mark.parametrize("kind", ["answer", "artifact"])
def test_lease_lost_during_commit_rolls_back_score_audit_export_and_status(
        evaluation_store, tmp_path, monkeypatch, kind):
    client, auth, sessions = evaluation_store
    plan, submission_id, path, verifier_version = _prepare(client, auth, sessions, tmp_path, kind)
    quota_key = secret_digest("owner-test")
    with sessions() as db:
        assert db.get(SubmissionTokenUsage, quota_key).used == 1
        assert db.query(EvaluationJob).filter_by(kind="score_export").count() == 0

    # 模拟评分写入最后的 finish 失租：整个提交必须一起回滚。
    with monkeypatch.context() as fault:
        fault.setattr("app.evaluation_worker.finish", lambda *args, **kwargs: False)
        assert run_once("score", session_factory=sessions)
    with sessions.begin() as db:
        submission = db.get(EvaluationSubmission, submission_id)
        assert submission.scoring_status != "scored" and submission.review_status == "pending"
        assert db.query(AssessmentSet).filter_by(submission_id=submission_id).count() == 0
        assert db.query(EvaluationAuditEvent).filter_by(resource_id=submission_id,
                                                         action="submission.scored").count() == 0
        assert db.query(EvaluationJob).filter_by(kind="score_export").count() == 0
        assert db.get(SubmissionTokenUsage, quota_key).used == 1, "失租不得多扣配额"
        job = db.query(EvaluationJob).filter_by(resource_id=submission_id, kind="score_artifact").one()
        assert job.status == "running" and job.fence == 1
        job.lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)

    # 同一个作业租约过期后被重新领取：只生成一次评分版本、一次审计与一次导出作业。
    assert run_once("score", session_factory=sessions)
    with sessions() as db:
        submission = db.get(EvaluationSubmission, submission_id)
        assert submission.scoring_status == "scored"
        assert db.query(AssessmentSet).filter_by(submission_id=submission_id).count() == 1
        assert db.query(EvaluationAuditEvent).filter_by(resource_id=submission_id,
                                                         action="submission.scored").count() == 1
        assert db.query(EvaluationJob).filter_by(kind="score_export").count() == 1
        assert db.get(SubmissionTokenUsage, quota_key).used == 1, "重试不得重复扣配额"
        job = db.query(EvaluationJob).filter_by(resource_id=submission_id, kind="score_artifact").one()
        assert job.status == "completed" and job.fence == 2
    assert not run_once("score", session_factory=sessions), "已完成作业不应再次评分"

    # 显式重评生成新版本；审核前榜单仍指向已审核的旧版本。
    view = client.get(path, headers=auth).json()
    first = view["assessment_set_id"]
    review = client.post(path + "/review", headers=auth, json={
        "decision": "verify", "reason": "fixture review", "assessment_set_id": first, "review_revision": 0,
    })
    assert review.status_code == 200, review.text
    rescored = client.post(path + "/rescore", headers=auth, json={"verifier_version": verifier_version})
    assert rescored.status_code == 202, rescored.text
    assert run_once("score", session_factory=sessions)
    latest = client.get(path, headers=auth).json()
    assert latest["assessment_set_id"] != first
    assert latest["reviewed_set_id"] == first
    with sessions() as db:
        assert db.query(AssessmentSet).filter_by(submission_id=submission_id).count() == 2
        assert db.get(SubmissionTokenUsage, quota_key).used == 1
    boards = client.get("/api/v2/leaderboards", params={"dataset": plan["dataset"]}).json()["items"]
    board = next(item for item in boards if item["dataset"] == plan["dataset"])
    entries = client.get(f"/api/v2/leaderboards/{board['board_id']}/entries").json()["items"]
    entry = next(item for item in entries if item["submission_id"] == submission_id)
    assert entry["assessment_set_id"] == first, "审核前榜单必须仍指向已审核版本"


def test_stale_scoring_worker_cannot_commit_after_lease_moved(evaluation_store, tmp_path, monkeypatch):
    from app.evaluation_queue import SCORING_JOBS, claim, finish

    client, auth, sessions = evaluation_store
    _, submission_id, path, verifier_version = _prepare(client, auth, sessions, tmp_path, "answer")
    assert run_once("score", session_factory=sessions)
    first = client.get(path, headers=auth).json()["assessment_set_id"]
    assert client.post(path + "/rescore", headers=auth, json={"verifier_version": verifier_version}).status_code == 202

    with sessions() as db:
        stale = claim(db, SCORING_JOBS)
        assert stale is not None
        job = db.get(EvaluationJob, stale.id)
        job.lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    assert run_once("score", session_factory=sessions), "新消费者重新领取"
    latest = client.get(path, headers=auth).json()
    with sessions() as db:
        assert db.query(AssessmentSet).filter_by(submission_id=submission_id).count() == 2

    # 迟到的旧消费者仍持有旧 fence，不能写终态或覆盖当前结果。
    with sessions.begin() as db:
        assert not finish(db, stale, "completed", payload={"stale": True})
        assert not finish(db, stale, "failed", payload={"stale": True})
    with sessions() as db:
        job = db.get(EvaluationJob, stale.id)
        assert job.status == "completed" and job.fence == stale.fence + 1
        assert "stale" not in job.payload
        assert db.query(AssessmentSet).filter_by(submission_id=submission_id).count() == 2
    assert client.get(path, headers=auth).json()["assessment_set_id"] == latest["assessment_set_id"]
    assert first != latest["assessment_set_id"]


def test_unresolved_judge_failure_keeps_no_partial_score(online_store, monkeypatch):
    from src.kb_core.llm_judge import JudgeUnavailable
    from tests.test_evaluation_api import _online_submission

    client, auth, sessions = online_store
    path, _ = _online_submission(client, auth)
    calls = []

    def failing(*_args):
        calls.append(1)
        raise JudgeUnavailable("request_failed")

    monkeypatch.setattr("app.evaluation_worker.judge", failing)
    assert run_once("score", session_factory=sessions)
    view = client.get(path, headers=auth).json()
    assert view["status"] == "retrying" and view["assessment_set_id"] is None and view["summary"] is None
    with sessions() as db:
        assert db.query(AssessmentSet).count() == 0
    # 重试仍失败时进入人工处理，同样不提前生成总分。
    with sessions.begin() as db:
        job = db.query(EvaluationJob).filter_by(kind="score_artifact", status="running").one()
        job.lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)
    assert run_once("score", session_factory=sessions)
    view = client.get(path, headers=auth).json()
    assert view["status"] == "retrying" and view["assessment_set_id"] is None and view["summary"] is None
    assert len(calls) == 2
