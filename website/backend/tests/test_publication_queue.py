"""第二阶段任务 08：正常导出、手动补同步与 --watch 共用持久发布队列。"""

import threading
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.evaluation_queue import PUBLICATION_JOBS
from app.evaluation_worker import run_once
from app.models import AssessmentSet, EvaluationJob, EvaluationPlan
from tests.test_evaluation_api import (
    _events, _plan, _publish, _task, _upload, evaluation_store, offline_gateway,
)

assert offline_gateway


def _rows(plan):
    return [{"task_id": task["id"], "repeat_index": 1, "execution_attempt": 1, "status": "completed",
             "output": {"answer": "answer-" + task["id"].split("-")[-1]}} for task in plan["tasks"]]


def _approved_submission(client, auth, sessions, *, track="queue", tasks=(0, 1)):
    _publish(client, auth, track, [_task(index) for index in tasks])
    dataset = f"{track}@fixture"
    plan = _plan(client, auth, dataset)
    submitted = client.post("/api/v2/submissions", headers=auth, json=_upload(client, auth, plan, _rows(plan)))
    assert submitted.status_code == 202, submitted.text
    assert run_once("score", session_factory=sessions)
    submission_id = submitted.json()["submission_id"]
    path = f"/api/v2/submissions/{submission_id}"
    result = client.get(path, headers=auth).json()
    reviewed = client.post(path + "/review", headers=auth, json={
        "decision": "verify", "reason": "fixture review", "assessment_set_id": result["assessment_set_id"],
        "review_revision": 0,
    })
    assert reviewed.status_code == 200, reviewed.text
    return dataset, plan, submission_id, path


class OfflineTracking:
    def __getattr__(self, name):
        def unavailable(*args, **kwargs):
            raise ConnectionError("tracking service offline")
        return unavailable


def _job_state(sessions, job_id):
    with sessions() as db:
        job = db.get(EvaluationJob, job_id)
        assert job is not None, job_id
        return {"status": job.status, "fence": job.fence, "lease_until": job.lease_until,
                "payload": dict(job.payload)}


def test_offline_writes_queue_and_manual_sync_drains_without_duplicates(evaluation_store, tmp_path):
    from mlflow import MlflowClient

    from app.mlflow_score_runs import publish_scores, run_publication_once, synchronize_scores

    client, auth, sessions = evaluation_store
    dataset, plan, submission_id, path = _approved_submission(client, auth, sessions)

    # 断网期间业务写入、审核和查榜均不依赖 MLflow；待导出项留在持久队列。
    assert client.get(path, headers=auth).json()["review_status"] == "verified"
    boards = client.get("/api/v2/leaderboards", params={"dataset": dataset}).json()["items"]
    assert boards and boards[0]["dataset"] == dataset

    offline = OfflineTracking()
    for _ in range(20):
        if not run_publication_once(offline, session_factory=sessions):
            break
    else:
        raise AssertionError("publication backlog did not settle")
    with sessions() as db:
        jobs = db.query(EvaluationJob).filter(
            EvaluationJob.resource_id == submission_id, EvaluationJob.kind.in_(PUBLICATION_JOBS)).all()
        assert {job.kind for job in jobs} >= {"score_export", "client_trace", "run_event"}
        assert jobs and all(job.status != "completed" for job in jobs)
        assert all(job.payload.get("export_status") == "publication_failed" for job in jobs)

    tracking = MlflowClient(tracking_uri=f"sqlite:///{(tmp_path / 'queue.db').as_posix()}")
    assert publish_scores(tracking, session_factory=sessions) == 1
    experiments = [entry for entry in tracking.search_experiments() if entry.name.startswith("kb-bench-scores-")]
    assert len(experiments) == 1
    runs = tracking.search_runs([experiments[0].experiment_id])
    assert len(runs) == 1
    traces = tracking.search_traces(locations=[experiments[0].experiment_id])
    assert len(traces) == 2
    assert all(trace.info.tags["kb_submission_id"] == submission_id for trace in traces)
    stages = {event["stage"] for stage in ("archive", "judge", "review")
              for event in _events(tracking, runs[0], stage)}
    assert stages == {"archive", "judge", "review"}

    # 重复手动补同步不产生新的 Run、Trace 或评分版本。
    with sessions() as db:
        versions = len(db.scalars(select(AssessmentSet.id)).all())
    assert publish_scores(tracking, session_factory=sessions) == 1
    assert len(tracking.search_runs([experiments[0].experiment_id])) == 1
    assert len(tracking.search_traces(locations=[experiments[0].experiment_id])) == 2
    with sessions() as db:
        assert len(db.scalars(select(AssessmentSet.id)).all()) == versions
    # --watch 的补同步入口只补齐缺失作业并消费；已完成作业不重复投递。
    assert synchronize_scores(tracking, session_factory=sessions) == 0


def test_revoked_review_and_hidden_plan_never_export_client_traces(evaluation_store, tmp_path):
    from mlflow import MlflowClient

    from app.mlflow_score_runs import drain_publication_queue
    from app.submission_tracing import publish_approved_client_traces

    client, auth, sessions = evaluation_store
    _, plan, submission_id, path = _approved_submission(client, auth, sessions, track="revoked")
    tracking = MlflowClient(tracking_uri=f"sqlite:///{(tmp_path / 'revoked.db').as_posix()}")

    # 审核通过时排队了 rev1 的 client_trace，但在消费者执行前撤销审核。
    result = client.get(path, headers=auth).json()
    rejected = client.post(path + "/review", headers=auth, json={
        "decision": "reject", "reason": "withdrawn", "assessment_set_id": result["assessment_set_id"],
        "review_revision": 1,
    })
    assert rejected.status_code == 200, rejected.text
    drain_publication_queue(tracking, session_factory=sessions)
    experiments = [entry for entry in tracking.search_experiments() if entry.name.startswith("kb-bench-scores-")]
    assert tracking.search_traces(locations=[entry.experiment_id for entry in experiments]) == []
    assert publish_approved_client_traces(tracking, session_factory=sessions) == 0

    # 重新审核通过后、消费者执行前，把计划改为隐藏：待发 Trace 也不得导出。
    approved = client.post(path + "/review", headers=auth, json={
        "decision": "verify", "reason": "approved again", "assessment_set_id": result["assessment_set_id"],
        "review_revision": 2,
    })
    assert approved.status_code == 200, approved.text
    with sessions.begin() as db:
        row = db.get(EvaluationPlan, plan["plan_id"])
        row.snapshot = {**row.snapshot, "visibility": "hidden"}
    drain_publication_queue(tracking, session_factory=sessions)
    assert tracking.search_traces(locations=[entry.experiment_id for entry in experiments]) == []


def test_manual_score_sync_does_not_preempt_running_score_export(evaluation_store, tmp_path, monkeypatch):
    from mlflow import MlflowClient

    from app import mlflow_score_runs
    from app.mlflow_score_runs import drain_publication_queue, publish_scores

    client, auth, sessions = evaluation_store
    _, _, submission_id, _ = _approved_submission(client, auth, sessions)
    tracking = MlflowClient(tracking_uri=f"sqlite:///{(tmp_path / 'running-score.db').as_posix()}")
    with sessions() as db:
        job, = db.query(EvaluationJob).filter(
            EvaluationJob.resource_id == submission_id, EvaluationJob.kind == "score_export").all()
        job_id = job.id

    entered, release = threading.Event(), threading.Event()
    original = mlflow_score_runs._publish

    def gated_publish(*args, **kwargs):
        if not entered.is_set():
            entered.set()
            assert release.wait(timeout=30), "test never released the score consumer"
        return original(*args, **kwargs)

    monkeypatch.setattr(mlflow_score_runs, "_publish", gated_publish)
    outcome = {}

    def consume():
        try:
            drain_publication_queue(tracking, session_factory=sessions)
        except BaseException as error:
            outcome["error"] = error

    worker = threading.Thread(target=consume, name="score-publication-consumer")
    worker.start()
    try:
        assert entered.wait(timeout=30), "automatic consumer never reached score publication"
        before = _job_state(sessions, job_id)
        assert before["status"] == "running" and before["lease_until"] is not None

        # 自动消费者仍持有未过期 lease：手动补同步不得抢占，也不能等待它完成。
        assert publish_scores(tracking, session_factory=sessions) == 0

        after = _job_state(sessions, job_id)
        assert after["status"] == "running"
        assert after["fence"] == before["fence"]
        assert after["lease_until"] == before["lease_until"]
    finally:
        release.set()
        worker.join(timeout=60)

    assert not worker.is_alive()
    assert "error" not in outcome, repr(outcome.get("error"))
    completed = _job_state(sessions, job_id)
    assert completed["status"] == "completed"
    assert completed["payload"]["export_status"] == "exported"
    assert completed["fence"] == before["fence"]
    experiments = [entry for entry in tracking.search_experiments() if entry.name.startswith("kb-bench-scores-")]
    assert len(experiments) == 1
    assert len(tracking.search_runs([experiments[0].experiment_id])) == 1


def test_manual_trace_export_does_not_preempt_running_client_trace(evaluation_store, tmp_path, monkeypatch):
    from mlflow import MlflowClient

    from app import submission_tracing
    from app.mlflow_score_runs import drain_publication_queue, export_traces_now

    client, auth, sessions = evaluation_store
    _, _, submission_id, _ = _approved_submission(client, auth, sessions)
    tracking = MlflowClient(tracking_uri=f"sqlite:///{(tmp_path / 'running-trace.db').as_posix()}")
    with sessions() as db:
        job, = db.query(EvaluationJob).filter(
            EvaluationJob.resource_id == submission_id, EvaluationJob.kind == "client_trace").all()
        job_id = job.id

    entered, release = threading.Event(), threading.Event()
    original = submission_tracing.publish_submission_traces

    def gated_publish(*args, **kwargs):
        if not entered.is_set():
            entered.set()
            assert release.wait(timeout=30), "test never released the trace consumer"
        return original(*args, **kwargs)

    monkeypatch.setattr(submission_tracing, "publish_submission_traces", gated_publish)
    outcome = {}

    def consume():
        try:
            drain_publication_queue(tracking, session_factory=sessions)
        except BaseException as error:
            outcome["error"] = error

    worker = threading.Thread(target=consume, name="trace-publication-consumer")
    worker.start()
    try:
        assert entered.wait(timeout=30), "automatic consumer never reached client trace publication"
        before = _job_state(sessions, job_id)
        assert before["status"] == "running" and before["lease_until"] is not None

        # 目标作业正被活跃消费者执行：立即报告 in_progress，不抢占也不抛错。
        result = export_traces_now(tracking, submission_id, session_factory=sessions)
        assert result["submission_id"] == submission_id
        assert result["status"] == "in_progress"
        assert result["job_id"] == job_id

        after = _job_state(sessions, job_id)
        assert after["status"] == "running"
        assert after["fence"] == before["fence"]
        assert after["lease_until"] == before["lease_until"]
    finally:
        release.set()
        worker.join(timeout=60)

    assert not worker.is_alive()
    assert "error" not in outcome, repr(outcome.get("error"))
    completed = _job_state(sessions, job_id)
    assert completed["status"] == "completed"
    assert completed["payload"]["export_status"] == "exported"
    assert completed["payload"]["exported_traces"] == 2
    assert completed["fence"] == before["fence"]
    experiments = [entry.experiment_id for entry in tracking.search_experiments()]
    traces = tracking.search_traces(locations=experiments)
    assert len(traces) == 2
    assert len({trace.info.trace_id for trace in traces}) == 2
    assert all(trace.info.tags["kb_submission_id"] == submission_id for trace in traces)

    # 原消费者完成后补导出回到正常 exported 返回，且不会新增 Trace。
    again = export_traces_now(tracking, submission_id, session_factory=sessions)
    assert again.get("status") != "in_progress"
    assert again["submission_id"] == submission_id
    assert len(tracking.search_traces(locations=experiments)) == 2


def test_manual_score_sync_skips_completed_run_events_and_retries_failed_backoff(evaluation_store, tmp_path):
    from mlflow import MlflowClient

    from app.mlflow_score_runs import publish_scores, run_publication_once

    client, auth, sessions = evaluation_store
    _, _, submission_id, _ = _approved_submission(client, auth, sessions)

    offline = OfflineTracking()
    for _ in range(20):
        if not run_publication_once(offline, session_factory=sessions):
            break
    else:
        raise AssertionError("publication backlog did not settle")

    now = datetime.now(timezone.utc)
    with sessions() as db:
        jobs = db.query(EvaluationJob).filter(
            EvaluationJob.resource_id == submission_id, EvaluationJob.kind.in_(PUBLICATION_JOBS)).all()
        assert {job.kind for job in jobs} >= {"score_export", "client_trace", "run_event"}
        for job in jobs:
            # 失败退避是 queued + 未来 lease，不是仍被消费者持有的 running。
            assert job.status == "queued", (job.kind, job.status)
            assert job.payload.get("export_status") == "publication_failed"
            lease = job.lease_until
            assert lease is not None
            assert (lease if lease.tzinfo else lease.replace(tzinfo=timezone.utc)) > now

    tracking = MlflowClient(tracking_uri=f"sqlite:///{(tmp_path / 'backoff-retry.db').as_posix()}")
    # 退避 lease 尚未到期，但手动补同步应当立即重试，不能干等退避结束。
    assert publish_scores(tracking, session_factory=sessions) == 1

    with sessions() as db:
        run_event_fences = {job.id: job.fence for job in db.query(EvaluationJob).filter(
            EvaluationJob.resource_id == submission_id, EvaluationJob.kind == "run_event",
            EvaluationJob.status == "completed").all()}
        assert len(run_event_fences) >= 3
    experiments = [entry for entry in tracking.search_experiments() if entry.name.startswith("kb-bench-scores-")]
    assert len(experiments) == 1
    assert len(tracking.search_runs([experiments[0].experiment_id])) == 1
    assert len(tracking.search_traces(locations=[experiments[0].experiment_id])) == 2

    # 再次手动补同步只重放评分导出；批量唤醒不得重放已完成的 run_event 作业。
    assert publish_scores(tracking, session_factory=sessions) == 1
    with sessions() as db:
        for job_id, fence in run_event_fences.items():
            job = db.get(EvaluationJob, job_id)
            assert job.status == "completed"
            assert job.fence == fence
            assert job.payload.get("export_status") == "exported"
    assert len(tracking.search_runs([experiments[0].experiment_id])) == 1
    assert len(tracking.search_traces(locations=[experiments[0].experiment_id])) == 2

def test_manual_trace_command_uses_queue_and_requires_current_approval(evaluation_store, tmp_path):
    from mlflow import MlflowClient

    from app.mlflow_score_runs import export_traces_now
    from app.submission_tracing import publish_approved_client_traces

    client, auth, sessions = evaluation_store
    _publish(client, auth, "manual-trace", [_task(1), _task(2)])
    plan = _plan(client, auth, "manual-trace@fixture")
    submitted = client.post("/api/v2/submissions", headers=auth, json=_upload(client, auth, plan, _rows(plan)))
    assert submitted.status_code == 202
    assert run_once("score", session_factory=sessions)
    submission_id = submitted.json()["submission_id"]
    path = f"/api/v2/submissions/{submission_id}"
    tracking = MlflowClient(tracking_uri=f"sqlite:///{(tmp_path / 'manual.db').as_posix()}")
    with pytest.raises(ValueError, match="approved"):
        export_traces_now(tracking, submission_id, session_factory=sessions)

    result = client.get(path, headers=auth).json()
    review = {"decision": "verify", "reason": "fixture", "assessment_set_id": result["assessment_set_id"],
              "review_revision": 0}
    assert client.post(path + "/review", headers=auth, json=review).status_code == 200
    exported = export_traces_now(tracking, submission_id, session_factory=sessions)
    assert exported["exported_traces"] == 2
    with sessions() as db:
        jobs = db.query(EvaluationJob).filter(
            EvaluationJob.resource_id == submission_id, EvaluationJob.kind == "client_trace",
            EvaluationJob.status == "completed").all()
        assert len(jobs) == 1 and jobs[0].payload["export_status"] == "exported"
    # 再次补导出命中同一持久作业与同一批 Trace，不新增版本。
    again = export_traces_now(tracking, submission_id, session_factory=sessions)
    assert again["exported_traces"] == 0
    experiments = [entry.experiment_id for entry in tracking.search_experiments()]
    assert len(tracking.search_traces(locations=experiments)) == 2

    # 撤销后指定 Trace 的补导出与自动入口一样被拒绝。
    assert client.post(path + "/review", headers=auth, json={**review, "decision": "reject",
                                                             "review_revision": 1}).status_code == 200
    with pytest.raises(ValueError, match="approved"):
        export_traces_now(tracking, submission_id, session_factory=sessions)
    assert publish_approved_client_traces(tracking, session_factory=sessions) == 0
