"""第二阶段任务 08：正常导出、手动补同步与 --watch 共用持久发布队列。"""

import threading
import time
from datetime import datetime, timedelta, timezone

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


def _as_utc(value):
    assert value is not None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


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


def test_publication_heartbeat_keeps_blocked_trace_consumer_owned(
        evaluation_store, tmp_path, monkeypatch):
    from mlflow import MlflowClient

    from app import mlflow_score_runs, submission_tracing
    from app.mlflow_score_runs import drain_publication_queue, export_traces_now, run_publication_once

    client, auth, sessions = evaluation_store
    _, _, submission_id, _ = _approved_submission(client, auth, sessions)
    tracking = MlflowClient(tracking_uri=f"sqlite:///{(tmp_path / 'lease-heartbeat.db').as_posix()}")
    with sessions() as db:
        job, = db.query(EvaluationJob).filter(
            EvaluationJob.resource_id == submission_id, EvaluationJob.kind == "client_trace").all()
        job_id = job.id

    # 先消费与租约无关的其它发布作业（review run_event 可能排在 client_trace 之后），
    # 临时把目标作业的 lease 推远，避免 B 检查租约期间处理无关积压。
    with sessions.begin() as db:
        db.get(EvaluationJob, job_id).lease_until = datetime.now(timezone.utc) + timedelta(hours=1)
    drain_publication_queue(tracking, session_factory=sessions)
    with sessions.begin() as db:
        parked = db.get(EvaluationJob, job_id)
        assert parked.status == "queued" and parked.fence == 0
        parked.lease_until = None

    # 仍远短于默认 300s，但给心跳留出足够调度余量，避免测试自身因机器负载偶发失租。
    lease_seconds = 2.0
    monkeypatch.setattr(mlflow_score_runs, "PUBLICATION_LEASE_S", lease_seconds)
    entered, release = threading.Event(), threading.Event()
    original = submission_tracing.publish_submission_traces

    def gated_publish(*args, **kwargs):
        if not entered.is_set():
            entered.set()
            assert release.wait(timeout=60), "test never released the trace consumer"
        return original(*args, **kwargs)

    monkeypatch.setattr(submission_tracing, "publish_submission_traces", gated_publish)
    outcome = {}

    def consume():
        try:
            drain_publication_queue(tracking, session_factory=sessions)
        except BaseException as error:
            outcome["error"] = error

    worker = threading.Thread(target=consume, name="lease-heartbeat-consumer")
    worker.start()
    try:
        assert entered.wait(timeout=30), "automatic consumer never reached client trace publication"
        claimed = _job_state(sessions, job_id)
        assert claimed["status"] == "running"

        # 跨过原始租期：心跳必须持续续租，且不能改变 fence。
        time.sleep(lease_seconds * 2.5)
        renewed = _job_state(sessions, job_id)
        assert renewed["status"] == "running"
        assert renewed["fence"] == claimed["fence"]
        assert _as_utc(renewed["lease_until"]) > _as_utc(claimed["lease_until"])
        assert _as_utc(renewed["lease_until"]) > datetime.now(timezone.utc)

        # 其他消费者入口不能领取仍由 A 持有的作业。
        assert run_publication_once(tracking, session_factory=sessions) is False
        assert drain_publication_queue(tracking, session_factory=sessions) == 0
        busy = export_traces_now(tracking, submission_id, session_factory=sessions)
        assert busy["status"] == "in_progress" and busy["job_id"] == job_id
        after = _job_state(sessions, job_id)
        assert after["status"] == "running"
        assert after["fence"] == claimed["fence"]
        assert _as_utc(after["lease_until"]) > datetime.now(timezone.utc)
    finally:
        release.set()
        worker.join(timeout=90)

    assert not worker.is_alive()
    assert "error" not in outcome, repr(outcome.get("error"))
    completed = _job_state(sessions, job_id)
    assert completed["status"] == "completed"
    assert completed["payload"]["export_status"] == "exported"
    assert completed["fence"] == claimed["fence"]
    experiments = [entry.experiment_id for entry in tracking.search_experiments()]
    traces = tracking.search_traces(locations=experiments)
    assert len(traces) == 2
    assert len({trace.info.trace_id for trace in traces}) == 2


def test_lost_publication_lease_stops_stale_trace_consumer_after_takeover(
        evaluation_store, tmp_path, monkeypatch):
    from mlflow import MlflowClient

    from app import submission_tracing
    from app.mlflow_score_runs import drain_publication_queue, run_publication_once

    client, auth, sessions = evaluation_store
    _, _, submission_id, _ = _approved_submission(client, auth, sessions)
    tracking = MlflowClient(tracking_uri=f"sqlite:///{(tmp_path / 'lease-lost.db').as_posix()}")
    with sessions() as db:
        job, = db.query(EvaluationJob).filter(
            EvaluationJob.resource_id == submission_id, EvaluationJob.kind == "client_trace").all()
        job_id = job.id

    entered, release = threading.Event(), threading.Event()
    original = submission_tracing._write_trace
    calls = []

    def gated_write_trace(*args, **kwargs):
        call = len(calls)
        calls.append(call)
        written = original(*args, **kwargs)
        if call == 0:
            entered.set()
            assert release.wait(timeout=60), "test never released the stale trace consumer"
        return written

    monkeypatch.setattr(submission_tracing, "_write_trace", gated_write_trace)
    outcome = {}

    def consume():
        try:
            drain_publication_queue(tracking, session_factory=sessions)
        except BaseException as error:
            outcome["error"] = error

    worker = threading.Thread(target=consume, name="lease-lost-consumer")
    worker.start()
    try:
        assert entered.wait(timeout=30), "automatic consumer never wrote the first trace"
        stale = _job_state(sessions, job_id)
        assert stale["status"] == "running"
        experiments = [entry.experiment_id for entry in tracking.search_experiments()]
        assert len(tracking.search_traces(locations=experiments)) == 1

        # 仅让被阻塞的 A 过期。B 使用正常租期，避免慢机器上意外发生第三次接管。
        with sessions.begin() as db:
            db.get(EvaluationJob, job_id).lease_until = datetime.now(timezone.utc) - timedelta(seconds=5)
        expired = _job_state(sessions, job_id)
        assert expired["status"] == "running"
        assert _as_utc(expired["lease_until"]) < datetime.now(timezone.utc)

        # B 在 A 仍被阻塞时接管；原 fence 的续租与写入均失效。
        assert run_publication_once(tracking, session_factory=sessions) is True
        taken_over = _job_state(sessions, job_id)
        assert taken_over["status"] == "completed"
        assert taken_over["fence"] == stale["fence"] + 1
        assert taken_over["payload"]["export_status"] == "exported"
        assert taken_over["payload"]["exported_traces"] == 1
        calls_after_takeover = len(calls)
    finally:
        release.set()
        worker.join(timeout=90)

    assert not worker.is_alive()
    assert "error" not in outcome, repr(outcome.get("error"))
    # A 被放行后在第二条 Trace 前的 lease_guard 失租抛错，没有继续写入或覆盖终态。
    assert len(calls) == calls_after_takeover
    final = _job_state(sessions, job_id)
    assert final["status"] == "completed"
    assert final["fence"] == taken_over["fence"]
    assert final["payload"] == taken_over["payload"]
    traces = tracking.search_traces(locations=experiments)
    assert len(traces) == 2
    assert len({trace.info.trace_id for trace in traces}) == 2


def test_partial_trace_export_retry_only_sends_missing_trace(evaluation_store, tmp_path, monkeypatch):
    from mlflow import MlflowClient

    from app import submission_tracing
    from app.mlflow_score_runs import drain_publication_queue, export_traces_now

    client, auth, sessions = evaluation_store
    _, _, submission_id, _ = _approved_submission(client, auth, sessions)
    tracking = MlflowClient(tracking_uri=f"sqlite:///{(tmp_path / 'partial-trace.db').as_posix()}")
    with sessions() as db:
        job, = db.query(EvaluationJob).filter(
            EvaluationJob.resource_id == submission_id, EvaluationJob.kind == "client_trace").all()
        job_id = job.id

    original = submission_tracing._write_trace
    calls = []

    def lost_confirmation(*args, **kwargs):
        calls.append(1)
        written = original(*args, **kwargs)
        if len(calls) == 1:
            raise RuntimeError("confirmation lost after writing the first trace")
        return written

    monkeypatch.setattr(submission_tracing, "_write_trace", lost_confirmation)
    drain_publication_queue(tracking, session_factory=sessions)

    failed = _job_state(sessions, job_id)
    assert failed["status"] == "queued"
    assert failed["payload"]["export_status"] == "publication_failed"
    assert len(calls) == 1
    experiments = [entry.experiment_id for entry in tracking.search_experiments()]
    assert len(tracking.search_traces(locations=experiments)) == 1

    # 手动补同步立即重试同一持久作业：已写入的首条 Trace 不重复发送，只补缺失的一条。
    exported = export_traces_now(tracking, submission_id, session_factory=sessions)
    assert exported["exported_traces"] == 1
    assert len(calls) == 3
    completed = _job_state(sessions, job_id)
    assert completed["status"] == "completed"
    assert completed["payload"]["export_status"] == "exported"
    assert completed["fence"] == failed["fence"] + 1
    traces = tracking.search_traces(locations=experiments)
    assert len(traces) == 2
    assert len({trace.info.trace_id for trace in traces}) == 2


def test_takeover_during_trace_lookup_cannot_publish_stale_result(evaluation_store, tmp_path, monkeypatch):
    """A 查重返回前失租，B 接管并发布，A 不得用过期的空结果再次写入。"""
    from mlflow import MlflowClient

    from app import mlflow_score_runs as publications

    client, auth, sessions = evaluation_store
    _, _, submission_id, _ = _approved_submission(client, auth, sessions, tasks=(0,))
    tracking = MlflowClient(tracking_uri=f"sqlite:///{(tmp_path / 'takeover.db').as_posix()}")
    with sessions.begin() as db:
        job = db.query(EvaluationJob).filter_by(resource_id=submission_id, kind="client_trace").one()
        job_id = job.id
        job.lease_until = datetime.now(timezone.utc) + timedelta(hours=1)
    publications.drain_publication_queue(tracking, session_factory=sessions)
    with sessions.begin() as db:
        db.get(EvaluationJob, job_id).lease_until = None

    lookup = publications.existing_trace
    takeover = {}

    def delayed_lookup(client, run, export_id):
        result = lookup(client, run, export_id)
        if not takeover:
            assert result is None
            takeover["export_id"] = export_id
            with sessions.begin() as db:
                db.get(EvaluationJob, job_id).lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)
            assert publications.run_publication_once(tracking, session_factory=sessions)
            takeover["state"] = _job_state(sessions, job_id)
            takeover["trace_id"] = lookup(client, run, export_id)
        return result

    monkeypatch.setattr(publications, "existing_trace", delayed_lookup)
    assert publications.run_publication_once(tracking, session_factory=sessions)
    final = _job_state(sessions, job_id)
    assert final == takeover["state"]
    assert final["status"] == "completed" and final["fence"] == 2
    locations = [entry.experiment_id for entry in tracking.search_experiments()]
    traces = tracking.search_traces(locations=locations)
    assert len(traces) == 1
    assert traces[0].info.trace_id == takeover["trace_id"]
    assert traces[0].info.tags["kb_export_id"] == takeover["export_id"]


def test_watch_retries_startup_then_only_polls_durable_jobs(evaluation_store, monkeypatch):
    from types import SimpleNamespace

    from sqlalchemy import event, insert

    from app import mlflow_score_runs as publications
    from app.models import EvaluationSubmission

    client, auth, sessions = evaluation_store
    with sessions.begin() as db:
        db.add(EvaluationPlan(id="p", snapshot={"visibility": "public"}, request_digest="d"))
        db.add(EvaluationSubmission(id="s", plan_id="p", tenant="a", actor="a",
                                    source="external", trust_level="server_verified"))
        db.execute(insert(AssessmentSet), [
            dict(id=str(i), submission_id="s", summary={}, rules_digest="r", verifier_digest="v")
            for i in range(2000)])
        db.execute(insert(EvaluationJob), [
            dict(id=f"score_export_{i}", resource_id="s", kind="score_export", status="completed")
            for i in range(2000)])

    rounds, statements = [], []

    @event.listens_for(sessions.kw["bind"], "before_cursor_execute")
    def record_sql(conn, cursor, sql, params, context, multiple):
        statements.append(sql.split()[0].upper())
        if not rounds:
            raise ConnectionError("startup unavailable")

    def tick(seconds):
        assert seconds == 30
        rounds.append(statements.copy())
        if len(rounds) == 4:
            _approved_submission(client, auth, sessions, tasks=(0,))
        if len(rounds) == 5:
            raise StopIteration
        statements.clear()

    monkeypatch.setattr(publications, "time", SimpleNamespace(sleep=tick, time=time.time, monotonic=time.monotonic))
    with pytest.raises(StopIteration):
        publications.synchronize_scores(OfflineTracking(), session_factory=sessions, watch=True)
    assert rounds[0] == ["SELECT"] and rounds[1].count("INSERT") == 2000
    assert rounds[2:4] == [["SELECT"], ["SELECT"]]
    with sessions() as db:
        fresh = db.scalars(select(EvaluationJob).where(
            EvaluationJob.resource_id != "s", EvaluationJob.kind.in_(PUBLICATION_JOBS))).all()
        assert {job.kind for job in fresh} >= {"score_export", "client_trace"}
        assert all(job.fence == 1 and job.payload["export_status"] == "publication_failed" for job in fresh)
        assert db.get(EvaluationJob, "score_export_0").fence == 0


@pytest.mark.parametrize("invalid", ["plan_tenant", "artifact_tenant", "missing", "other_score", "hidden"])
def test_trace_eligibility_is_shared_by_manual_recovery_and_delivery(evaluation_store, monkeypatch, invalid):
    from types import SimpleNamespace

    import mlflow

    from app.mlflow_score_runs import export_traces_now, run_publication_once
    from app.models import SubmissionArtifact
    from app.submission_tracing import approved_trace_candidates

    client, auth, sessions = evaluation_store
    _, plan, sid, _ = _approved_submission(client, auth, sessions, tasks=(0,))
    with sessions.begin() as db:
        for job in db.scalars(select(EvaluationJob).where(EvaluationJob.kind.in_(PUBLICATION_JOBS))):
            if job.kind == "client_trace":
                trace = job
            else:
                job.status = "completed"
        artifact = db.get(SubmissionArtifact, sid)
        if invalid == "artifact_tenant":
            artifact.tenant = "foreign"
        elif invalid == "missing":
            db.delete(artifact)
        elif invalid == "other_score":
            db.get(AssessmentSet, trace.payload["assessment_set_id"]).submission_id = "other"
        else:
            frozen = db.get(EvaluationPlan, plan["plan_id"])
            change = {"visibility": "hidden"} if invalid == "hidden" else {"tenant": "foreign"}
            frozen.snapshot = {**frozen.snapshot, **change}
    tracking = SimpleNamespace(tracking_uri="http://tracking.invalid")
    monkeypatch.setattr(mlflow, "set_tracking_uri", lambda _: None)
    with pytest.raises(ValueError, match="approved"):
        export_traces_now(tracking, sid, session_factory=sessions)
    with sessions() as db:
        assert not list(approved_trace_candidates(db))
    assert run_publication_once(tracking, session_factory=sessions)
    state = _job_state(sessions, trace.id)
    if invalid in {"hidden", "plan_tenant"}:
        assert state["status"] == "completed" and state["payload"]["export_status"] == "skipped"
    else:
        assert state["status"] == "queued" and state["payload"]["last_error"] == "ValueError"
