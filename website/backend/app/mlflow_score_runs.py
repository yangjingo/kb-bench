"""Publish public submission events and versioned scores to one MLflow run."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import logging
import os
import secrets
import threading
import time
from math import isfinite

from sqlalchemy import and_, or_, select, update

from src.kb_core.identity import digest
from src.kb_core.trace_protocol import CLIENT_TRACE_PATH

from .db import SessionLocal
from .evaluation_service import attempt_observations, comparison_conditions, summarize_resources
from .models import (
    Assessment, AssessmentSet, EvaluationJob, EvaluationPlan, EvaluationSubmission, SubmissionArtifact,
)
from .evaluation_queue import PUBLICATION_JOBS, claim, defer_publication, enqueue_publication, finish


log = logging.getLogger(__name__)
SCORE_EXPERIMENT_TAG = "mlflow.experimentKind"
SCORE_EXPERIMENT_KIND = "custom_model_development"
CLAIM_TTL_S = 60.0
WAIT_DEADLINE_S = 90.0
POLL_INTERVAL_S = 0.25
PUBLICATION_LEASE_S = 300.0


def _experiment(client, name):
    from mlflow.exceptions import MlflowException

    found = client.get_experiment_by_name(name)
    if found is None:
        try:
            return client.create_experiment(name, tags={SCORE_EXPERIMENT_TAG: SCORE_EXPERIMENT_KIND})
        except MlflowException as error:
            if error.error_code != "RESOURCE_ALREADY_EXISTS":
                raise
            found = client.get_experiment_by_name(name)
    if found.lifecycle_stage != "active":
        return None
    if found.tags.get(SCORE_EXPERIMENT_TAG) != SCORE_EXPERIMENT_KIND:
        client.set_experiment_tag(found.experiment_id, SCORE_EXPERIMENT_TAG, SCORE_EXPERIMENT_KIND)
    return found.experiment_id


def _metrics(summary, resources):
    values = {
        "pass_rate_pct": summary["overall"], "passed_trials": summary["passed"],
        "expected_trials": summary["total"], "submitted_trials": summary["coverage"]["submitted"],
        "coverage_pct": 100 * summary["coverage"]["rate"],
    }
    citation = summary.get("citation")
    if citation and citation["rate"] is not None:
        values["citation_hit_rate_pct"] = 100 * citation["rate"]
        values["citation_observed_trials"] = citation["observed"]
    if resources:
        values.update(latency_p50_ms=resources["latency_ms"]["p50"], latency_p95_ms=resources["latency_ms"]["p95"],
                      input_tokens=resources["tokens"]["input"], output_tokens=resources["tokens"]["output"],
                      execution_attempts=resources["attempts"])
        cost = resources["cost"]
        if cost["total_cost"] is not None:
            values[f'total_cost_{cost["currency"]}'] = cost["total_cost"]
    return {name: value for name, value in values.items() if value is not None and isfinite(value)}


def _identity(tenant, submission_id, snapshot, score=None):
    # Pre-Judge runs already exist under their original assessment key.
    legacy = "judge" not in snapshot
    verifier = score.verifier_digest if legacy else snapshot["verifier_digest"]
    rules = score.rules_digest if legacy else snapshot.get("scoring_rules_digest") or snapshot["dataset_digest"]
    group = digest([tenant, comparison_conditions(snapshot), snapshot.get("repeat_seeds", []), verifier, rules])[:10]
    name = f'kb-bench-scores-{snapshot["dataset"]}-{snapshot["profile"]}-{group}'
    return name, digest([tenant, score.id if legacy else submission_id])


def _lookup(client, experiment, key):
    matches = client.search_runs([experiment], filter_string=f"tags.kb_score_key = '{key}'", max_results=2)
    if len(matches) > 1:
        raise RuntimeError("Duplicate MLflow runs for one submission")
    return matches[0] if matches else None


def find_score_run(client, score, submission, snapshot):
    name, key = _identity(submission.tenant, submission.id, snapshot, score)
    experiment = client.get_experiment_by_name(name)
    if experiment and experiment.lifecycle_stage == "active":
        run = _lookup(client, experiment.experiment_id, key)
        if run and run.info.status == "FINISHED":
            return run.info


def _claim_creation(engine, key, owner):
    """本地毫秒级写：按 owner 选举唯一创建者；持锁期间不做任何 MLflow 网络调用。"""
    cutoff = time.time() - CLAIM_TTL_S
    now = time.time()
    with engine.begin() as connection:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        row = connection.exec_driver_sql(
            "SELECT claimed_at, run_id, owner, pending_since FROM mlflow_run_claims WHERE key = ?",
            (key,)).fetchone()
        if row is None:
            connection.exec_driver_sql(
                "INSERT INTO mlflow_run_claims (key, claimed_at, run_id, owner) VALUES (?, ?, NULL, ?)",
                (key, now, owner))
            return "owner", None
        claimed_at, run_id, current_owner, pending_since = row
        if run_id:
            return "recorded", run_id
        if pending_since is not None:
            # 上次创建请求可能已被远端接受，任何进程都不能仅凭租约到期再次创建。
            return "reconcile", current_owner
        if claimed_at < cutoff:
            changed = connection.exec_driver_sql(
                "UPDATE mlflow_run_claims SET claimed_at = ?, owner = ? "
                "WHERE key = ? AND claimed_at < ? AND run_id IS NULL", (now, owner, key, cutoff)).rowcount
            return ("owner", None) if changed else ("waiting", None)
        return "waiting", None


def _verify_owner(engine, key, owner):
    """创建 Run 前在同一短事务里确认 owner 未失租并续租；返回当前状态。"""
    cutoff = time.time() - CLAIM_TTL_S
    now = time.time()
    with engine.begin() as connection:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        row = connection.exec_driver_sql(
            "SELECT claimed_at, run_id, owner, pending_since FROM mlflow_run_claims WHERE key = ?",
            (key,)).fetchone()
        if row is None:
            return "missing", None
        claimed_at, run_id, current_owner, pending_since = row
        if run_id:
            return "recorded", run_id
        if pending_since is not None:
            return "reconcile", current_owner
        if current_owner != owner:
            return "lost", None
        if claimed_at < cutoff:
            return "expired", None
        connection.exec_driver_sql(
            "UPDATE mlflow_run_claims SET claimed_at = ? "
            "WHERE key = ? AND owner = ? AND run_id IS NULL", (now, key, owner))
        return "owner", None


def _record_claim(engine, key, owner, run_id):
    with engine.begin() as connection:
        return connection.exec_driver_sql(
            "UPDATE mlflow_run_claims SET run_id = ?, claimed_at = ?, pending_since = NULL "
            "WHERE key = ? AND owner = ? AND run_id IS NULL",
            (run_id, time.time(), key, owner)).rowcount == 1


def _record_found_run(engine, key, run_id):
    """按 key 查到已有 Run 时回填 claim（含 pending 对账），不依赖调用者是否仍是 owner。"""
    with engine.begin() as connection:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        row = connection.exec_driver_sql(
            "SELECT owner, run_id FROM mlflow_run_claims WHERE key = ?", (key,)).fetchone()
        if row is None or row[1] is not None or not row[0]:
            return False
        changed = connection.exec_driver_sql(
            "UPDATE mlflow_run_claims SET run_id = ?, claimed_at = ?, pending_since = NULL "
            "WHERE key = ? AND owner = ? AND run_id IS NULL",
            (run_id, time.time(), key, row[0])).rowcount
        return changed == 1


def _release_claim(engine, key, owner):
    """创建失败时归还选举权；已记录 run_id 的行保留供崩溃恢复查回。"""
    with engine.begin() as connection:
        return connection.exec_driver_sql(
            "DELETE FROM mlflow_run_claims WHERE key = ? AND owner = ? "
            "AND run_id IS NULL AND pending_since IS NULL",
            (key, owner)).rowcount == 1


def _mark_uncertain(engine, key, owner):
    """创建请求可能已发出但结果未知：保留 claim 等待按 key 对账，禁止再次创建。"""
    now = time.time()
    with engine.begin() as connection:
        return connection.exec_driver_sql(
            "UPDATE mlflow_run_claims SET pending_since = ?, claimed_at = ? "
            "WHERE key = ? AND owner = ? AND run_id IS NULL",
            (now, now, key, owner)).rowcount == 1


def _creation_outcome_unknown(error):
    # 本地参数错误不可能已经发到远端；其余异常都可能发生在远端接受之后。
    return not isinstance(error, (TypeError, ValueError, KeyError))


@contextmanager
def _renew_claim(engine, key, owner):
    """远端调用期间按 CLAIM_TTL_S/3 续租；失去 owner 后不再更新。"""
    stop = threading.Event()
    lost = threading.Event()
    interval = max(0.05, CLAIM_TTL_S / 3)

    def heartbeat():
        while not stop.wait(interval):
            try:
                with engine.begin() as connection:
                    changed = connection.exec_driver_sql(
                        "UPDATE mlflow_run_claims SET claimed_at = ? "
                        "WHERE key = ? AND owner = ? AND run_id IS NULL",
                        (time.time(), key, owner)).rowcount
                if not changed:
                    lost.set()
                    return
            except Exception as error:  # 续租失败不应杀掉业务线程；下一次 tick 会再试
                log.warning("MLflow Run claim heartbeat failed (%s)", type(error).__name__)

    thread = threading.Thread(target=heartbeat, name="mlflow-claim-heartbeat", daemon=True)
    thread.start()
    try:
        yield lost
    finally:
        stop.set()
        thread.join(timeout=5)


def submission_run(db, client, tenant, submission_id, snapshot, evaluation_id=None, score=None):
    name, key = _identity(tenant, submission_id, snapshot, score)
    experiment = _experiment(client, name)
    if experiment is None:
        return None
    engine = db.bind
    run = _lookup(client, experiment, key)
    if run:
        _record_found_run(engine, key, run.info.run_id)
        return run
    deadline = time.monotonic() + WAIT_DEADLINE_S
    while True:
        owner = secrets.token_hex(16)
        state, value = _claim_creation(engine, key, owner)
        if state == "recorded":
            return client.get_run(value)
        if state == "reconcile":
            run = _lookup(client, experiment, key)
            if run:
                _record_found_run(engine, key, run.info.run_id)
                return run
            if time.monotonic() > deadline:
                raise TimeoutError(f"MLflow Run 创建结果待对账（{key}）")
            time.sleep(POLL_INTERVAL_S)
            continue
        if state == "owner":
            with _renew_claim(engine, key, owner) as lost:
                try:
                    # 前任可能在回写前崩溃：按原键优先查回，绝不重复创建。
                    run = _lookup(client, experiment, key)
                    if run:
                        if not _record_claim(engine, key, owner, run.info.run_id):
                            _record_found_run(engine, key, run.info.run_id)
                        return run
                    if lost.is_set():
                        continue
                    verified, recorded = _verify_owner(engine, key, owner)
                    if verified == "recorded":
                        return client.get_run(recorded)
                    if verified != "owner":
                        continue
                    tags = {"kb_score_key": key, "kb_submission_id": submission_id}
                    if evaluation_id:
                        tags["kb_evaluation_id"] = evaluation_id
                    config = snapshot["agent_config"]
                    title = f'{submission_id} · {config["harness"]["name"]} × {config["model"]["name"]}'
                    try:
                        run = client.create_run(experiment, run_name=title, tags=tags)
                    except BaseException as error:
                        if _creation_outcome_unknown(error):
                            _mark_uncertain(engine, key, owner)
                        raise
                    if not _record_claim(engine, key, owner, run.info.run_id):
                        raise RuntimeError("MLflow Run 创建所有权已失效")
                    return run
                except BaseException:
                    _release_claim(engine, key, owner)
                    raise
        # 其他进程正在创建：轮询远端结果，不占用任何 SQLite 写锁。
        if time.monotonic() > deadline:
            raise TimeoutError(f"另一发布进程正在创建 MLflow Run（{key}）")
        time.sleep(POLL_INTERVAL_S)
        run = _lookup(client, experiment, key)
        if run:
            _record_found_run(engine, key, run.info.run_id)
            return run


def _versions(db, submission_id):
    return list(db.scalars(select(AssessmentSet.id).where(AssessmentSet.submission_id == submission_id)
                           .order_by(AssessmentSet.created_at, AssessmentSet.id)))


def _publish(db, client, score, submission, snapshot):
    from mlflow.entities import Metric, Param

    run = submission_run(db, client, submission.tenant, submission.id, snapshot, submission.evaluation_id, score)
    if run is None:
        return None
    run_id = run.info.run_id
    model, harness = snapshot["agent_config"]["model"], snapshot["agent_config"]["harness"]
    if run.data.tags.get("kb_submission_id") != submission.id:
        client.set_tag(run_id, "kb_submission_id", submission.id)
    if run.info.run_name == f'{harness["name"]} × {model["name"]}':
        client.update_run(run_id, name=f'{submission.id} · {run.info.run_name}')

    # Each immutable assessment gets its own metric step, even on out-of-order delivery.
    revisions = _versions(db, submission.id)
    step = revisions.index(score.id) if "judge" in snapshot else 0
    revision_key = f"assessment_set_id_{step}" if step else "assessment_set_id"
    params = {
        "dataset": snapshot["dataset"], "profile": snapshot["profile"], "dataset_digest": snapshot["dataset_digest"],
        "task_list_digest": snapshot["task_list_digest"], "environment_protocol": snapshot["environment_protocol"],
        "repeat_count": snapshot["repeat_count"], "verifier_digest": score.verifier_digest,
        "scoring_rules_digest": score.rules_digest, "model": model["name"], "model_snapshot": model["snapshot"],
        "harness": harness["name"], "harness_revision": harness["revision"], "score_source": submission.trust_level,
        "submission_id": submission.id, revision_key: score.id, "evaluation_id": submission.evaluation_id or "",
    }
    if judge := score.summary.get("judge"):
        params.update({f"judge_{key}": value for key, value in judge.items()})
    missing = [Param(k, str(v)) for k, v in params.items() if v != "" and k not in run.data.params]
    if "judge" in snapshot:
        sync_judgements(db, client, run.info, submission.id)
    if run.info.status == "FINISHED" and run.data.params.get(revision_key) == score.id:
        if missing:
            client.log_batch(run_id, params=missing)
        return run_id
    resources = None
    if submission.evaluation_id:
        observations = attempt_observations(db, [submission.evaluation_id])[submission.evaluation_id]
        resources = summarize_resources(observations, snapshot, score.summary["passed"])
    created = score.created_at
    timestamp = int((created if created.tzinfo else created.replace(tzinfo=timezone.utc)).timestamp() * 1000)
    metrics = [Metric(k, v, timestamp, step) for k, v in _metrics(score.summary, resources).items()]
    client.log_batch(run_id, metrics=metrics, params=missing)
    client.set_terminated(run_id, status="FINISHED")
    return run_id


def existing_trace(client, run, export_id):
    traces = client.search_traces(locations=[run.experiment_id], run_id=run.run_id, include_spans=False,
                                  filter_string=f"tag.kb_export_id = '{export_id}'", max_results=2)
    if not traces:
        return None
    trace, = traces
    return trace.info.trace_id


def _publish_event(db, client, submission, snapshot, job):
    # Evaluate treats every root trace as a sample. Audit records belong to the run.
    run = submission_run(db, client, submission.tenant, submission.id, snapshot, submission.evaluation_id).info
    fields = job.payload["fields"]
    stage = job.payload["stage"]
    path = f"events/{stage}/{job.id}.json"
    client.log_dict(run.run_id, {"submission_id": submission.id, "stage": stage,
                                 "timestamp_ns": job.payload["timestamp_ns"], **fields}, path)
    if fields.get("status") == "manual_review" and submission.scoring_status == "manual_review":
        client.set_terminated(run.run_id, status="FAILED")
    return {"export_status": "exported", "mlflow_run_id": run.run_id, "mlflow_artifact": path}


def sync_judgements(db, client, run, submission_id, *, trace_id=None):
    """Join completed score versions to trial traces, whichever arrived last."""
    from mlflow import log_feedback, set_tracking_uri
    from mlflow.entities import AssessmentSource

    versions = _versions(db, submission_id)
    if not versions:
        return
    set_tracking_uri(client.tracking_uri)
    page = None
    while True:
        traces = [client.get_trace(trace_id, display=False)] if trace_id else client.search_traces(
            locations=[run.experiment_id], run_id=run.run_id, include_spans=False, page_token=page)
        for trace in traces:
            tags = trace.info.tags
            if tags.get("kb_stage") not in ("managed", "client") or tags["kb_submission_id"] != submission_id:
                continue
            recorded = {a.name for a in trace.info.assessments}
            for version, set_id in enumerate(versions, 1):
                name = f"kb_judge_v{version}"
                if name in recorded:
                    continue
                item = db.get(Assessment, (set_id, tags["kb_task_id"], int(tags["kb_repeat_index"])))
                if not item or item.outcome["terminal_status"] != "completed":
                    continue
                outcome = item.outcome
                log_feedback(trace_id=trace.info.trace_id, name=name, value=outcome["pass"],
                             source=AssessmentSource(source_type="LLM_JUDGE", source_id=outcome.get("judge_model", "judge")),
                             metadata={"assessment_set_id": set_id, "attempt": str(outcome["judge_attempt"])})
        if trace_id or not traces.token:
            break
        page = traces.token


def _rearm(db, job_ids, *, now=None):
    """手动补同步立即重试同一持久作业；保留活跃消费者的租约与 fence。"""
    now = now or datetime.now(timezone.utc)
    identifiers = [identifier for identifier in job_ids if identifier]
    if identifiers:
        db.execute(update(EvaluationJob).where(
            EvaluationJob.id.in_(identifiers),
            or_(EvaluationJob.status.in_(("queued", "completed")),
                and_(EvaluationJob.status == "running",
                     or_(EvaluationJob.lease_until.is_(None), EvaluationJob.lease_until <= now))),
        )
                   .values(status="queued", lease_until=None))
    return identifiers


def _wake_backlog(db, submission_ids, *, now=None):
    """只唤醒排队/失败退避/租约过期的发布作业；不重放已完成事件，不抢占活跃消费者。"""
    now = now or datetime.now(timezone.utc)
    identifiers = sorted({identifier for identifier in submission_ids if identifier})
    if identifiers:
        db.execute(update(EvaluationJob).where(
            EvaluationJob.resource_id.in_(identifiers),
            EvaluationJob.kind.in_(PUBLICATION_JOBS),
            or_(EvaluationJob.status == "queued",
                and_(EvaluationJob.status == "running",
                     or_(EvaluationJob.lease_until.is_(None), EvaluationJob.lease_until <= now))),
        ).values(status="queued", lease_until=None))


def drain_publication_queue(client, *, session_factory=SessionLocal, limit=None):
    """按队列顺序消费持久发布作业，正常导出与手动补同步共用这一入口。"""
    processed = 0
    while limit is None or processed < limit:
        if not run_publication_once(client, session_factory=session_factory):
            break
        processed += 1
    return processed


def publish_scores(client, published=None, *, session_factory=SessionLocal):
    """补同步公开评分版本：投递到与正常导出相同的持久队列，再消费队列。"""
    published = set() if published is None else published
    targets, job_ids = [], []
    with session_factory.begin() as db:
        statement = (select(AssessmentSet.id, EvaluationSubmission.id).join(EvaluationSubmission)
                     .join(EvaluationPlan)
                     .where(EvaluationPlan.snapshot["visibility"].as_string() == "public")
                     .order_by(AssessmentSet.id))
        for assessment_id, submission_id in db.execute(statement):
            if assessment_id in published:
                continue
            targets.append((assessment_id, submission_id))
            job_ids.append(enqueue_publication(db, "score_export", submission_id, assessment_id))
        _rearm(db, job_ids)
        if targets:
            # 手动补同步是追补入口：同一提交积压的事件与 Trace 一并唤醒，按原作业顺序消费。
            _wake_backlog(db, [submission_id for _, submission_id in targets])
    if job_ids:
        drain_publication_queue(client, session_factory=session_factory)
    synchronized = 0
    with session_factory() as db:
        for assessment_id, submission_id in targets:
            job = db.get(EvaluationJob, f"score_export_{assessment_id}")
            if job and job.status == "completed" and job.payload.get("export_status") == "exported":
                published.add(assessment_id)
                synchronized += 1
    return synchronized


def recover_publication_jobs(*, session_factory=SessionLocal):
    """One startup backfill for pre-outbox data; completed jobs remain completed."""
    with session_factory.begin() as db:
        public = EvaluationPlan.snapshot["visibility"].as_string() == "public"
        scores = db.execute(select(AssessmentSet.id, EvaluationSubmission.id).select_from(AssessmentSet)
                            .join(EvaluationSubmission, AssessmentSet.submission_id == EvaluationSubmission.id)
                            .join(EvaluationPlan, EvaluationSubmission.plan_id == EvaluationPlan.id)
                            .where(public)).all()
        for assessment_id, submission_id in scores:
            enqueue_publication(db, "score_export", submission_id, assessment_id)
        approved = db.execute(
            select(EvaluationSubmission.id, EvaluationSubmission.reviewed_set_id,
                   EvaluationSubmission.review_revision, EvaluationPlan.snapshot, SubmissionArtifact.manifest)
            .join(EvaluationPlan)
            .join(SubmissionArtifact, SubmissionArtifact.submission_id == EvaluationSubmission.id)
            .where(public, EvaluationSubmission.evaluation_id.is_(None),
                   EvaluationSubmission.review_status == "verified",
                   EvaluationSubmission.trust_level == "server_verified",
                   EvaluationSubmission.reviewed_set_id.is_not(None))
        ).all()
        for submission_id, assessment_id, revision, snapshot, manifest in approved:
            # 无裁判且没有客户端 Trace 的产物提交没有可导出的 Trace，不再空转作业。
            if "judge" in snapshot or any(item["path"] == CLIENT_TRACE_PATH for item in manifest["files"]):
                enqueue_publication(db, "client_trace", submission_id, assessment_id, revision=revision)


class PublicationLeaseLost(Exception):
    pass


@contextmanager
def _publication_lease(session_factory, job, lease_seconds):
    """发布作业执行期间按 lease/3 续租；失租后拒绝后续远端写入与终态提交。"""
    stop = threading.Event()
    lost = threading.Event()
    interval = max(0.05, lease_seconds / 3)

    def renew():
        now = datetime.now(timezone.utc)
        with session_factory.begin() as db:
            changed = db.execute(update(EvaluationJob).where(
                EvaluationJob.id == job.id, EvaluationJob.fence == job.fence,
                EvaluationJob.status == "running", EvaluationJob.lease_until > now,
            ).values(lease_until=now + timedelta(seconds=lease_seconds))).rowcount
        if not changed:
            lost.set()
            return False
        return True

    def heartbeat():
        while not stop.wait(interval):
            if lost.is_set():
                return
            try:
                renew()
            except Exception as error:  # 短暂数据库错误下一 tick 再试
                log.warning("Publication lease heartbeat failed (%s)", type(error).__name__)

    def check():
        if lost.is_set():
            raise PublicationLeaseLost(job.id)
        try:
            ok = renew()
        except Exception as error:
            raise PublicationLeaseLost(job.id) from error
        if not ok:
            raise PublicationLeaseLost(job.id)

    thread = threading.Thread(target=heartbeat, name="publication-lease-heartbeat", daemon=True)
    thread.start()
    try:
        yield check
    finally:
        stop.set()
        thread.join(timeout=5)


def run_publication_once(client, *, session_factory=SessionLocal):
    """Claim one durable publication; recheck permission before exporting evidence."""
    from .submission_tracing import publish_submission_traces

    lease_seconds = PUBLICATION_LEASE_S
    with session_factory() as db:
        job = claim(db, PUBLICATION_JOBS, lease_seconds=lease_seconds)
    if job is None:
        return False
    if "export_status" in job.payload or "last_error" in job.payload:
        # 退避标记只属于等待重试的作业；领取后先清掉，避免活跃任务被运维统计成失败。
        clean_payload = {key: value for key, value in job.payload.items()
                         if key not in {"export_status", "last_error"}}
        with session_factory.begin() as db:
            db.execute(update(EvaluationJob).where(
                EvaluationJob.id == job.id, EvaluationJob.fence == job.fence,
                EvaluationJob.status == "running",
            ).values(payload=clean_payload))
    try:
        with _publication_lease(session_factory, job, lease_seconds) as lease_check:
            result = {"export_status": "skipped"}
            with session_factory.begin() as db:
                submission = db.get(EvaluationSubmission, job.resource_id)
                snapshot = db.get(EvaluationPlan, submission.plan_id).snapshot
                public = snapshot["visibility"] == "public"
                if public and job.kind == "run_event" and "judge" in snapshot:
                    lease_check()
                    result = _publish_event(db, client, submission, snapshot, job)
                if public and job.kind == "score_export":
                    score = db.get(AssessmentSet, job.payload["assessment_set_id"])
                    if score.submission_id != submission.id:
                        raise ValueError("assessment belongs to a different submission")
                    lease_check()
                    target = _publish(db, client, score, submission, snapshot)
                    if not target:
                        raise RuntimeError("MLflow score experiment unavailable")
                    result = {"export_status": "exported", "mlflow_run_id": target}
            if public and job.kind == "client_trace":
                published = publish_submission_traces(
                    client, job.resource_id, session_factory=session_factory,
                    expected_assessment_id=job.payload["assessment_set_id"],
                    expected_revision=job.payload["review_revision"],
                    lease_guard=lease_check,
                )
                if published is not None:
                    result = {"export_status": "exported", "mlflow_run_id": published["run_id"],
                              "observed_trials": published["client_trace_observed_trials"],
                              "exported_traces": published["exported_traces"], "publication": published}
            with session_factory.begin() as db:
                payload = {**job.payload, **result}
                payload.pop("last_error", None)
                if not finish(db, job, payload=payload):
                    raise PublicationLeaseLost(job.id)
    except PublicationLeaseLost:
        log.info("publication lease lost for %s", job.id)
    except Exception as error:
        log.warning("Publication %s deferred (%s)", job.id, type(error).__name__)
        with session_factory.begin() as db:
            defer_publication(db, job, type(error).__name__)
    return True


def export_traces_now(client, submission_id, *, session_factory=SessionLocal):
    """命令行为指定提交补导出 Trace，同样投递到持久队列并由消费者执行。"""
    with session_factory.begin() as db:
        submission = db.get(EvaluationSubmission, submission_id)
        if (submission is None or submission.evaluation_id or submission.review_status != "verified"
                or submission.trust_level != "server_verified" or not submission.reviewed_set_id):
            raise ValueError("Trace import requires an approved externally scored submission")
        snapshot = db.get(EvaluationPlan, submission.plan_id).snapshot
        if snapshot.get("visibility") != "public":
            raise ValueError("Only public submissions are eligible for this trace import")
        artifact = db.get(SubmissionArtifact, submission_id)
        score = db.get(AssessmentSet, submission.reviewed_set_id)
        if artifact is None or artifact.tenant != submission.tenant or score is None or score.submission_id != submission_id:
            raise ValueError("The approved assessment or sealed submission artifact is unavailable")
        job_id = enqueue_publication(db, "client_trace", submission_id, score.id, revision=submission.review_revision)
        _rearm(db, [job_id])
    drain_publication_queue(client, session_factory=session_factory)
    with session_factory() as db:
        job = db.get(EvaluationJob, job_id)
        if job is not None and job.status == "running" and job.lease_until is not None:
            lease_until = job.lease_until
            if lease_until.tzinfo is None:
                lease_until = lease_until.replace(tzinfo=timezone.utc)
            if lease_until > datetime.now(timezone.utc):
                return {"submission_id": submission_id, "status": "in_progress", "job_id": job_id}
        if job is None or job.status != "completed" or job.payload.get("export_status") != "exported":
            raise ValueError("The approved client Trace export was deferred or skipped")
        return job.payload.get("publication") or {
            "submission_id": submission_id, "run_id": job.payload.get("mlflow_run_id"),
            "exported_traces": job.payload.get("exported_traces", 0),
        }


def synchronize_scores(client, published=None, published_traces=None, *, session_factory=SessionLocal):
    """自动导出的补同步入口：先补齐持久作业，再按队列顺序消费。"""
    recover_publication_jobs(session_factory=session_factory)
    return drain_publication_queue(client, session_factory=session_factory)


def main():
    from mlflow import MlflowClient

    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--watch", action="store_true", help="Publish new score revisions every 30 seconds")
    mode.add_argument("--export-traces", metavar="SUBMISSION_ID", help="Export observed traces from approved public evidence")
    args = parser.parse_args()
    tracking_uri = os.environ.get("KB_EVAL_MLFLOW_TRACKING_URI")
    if not tracking_uri:
        parser.exit(2, "Set KB_EVAL_MLFLOW_TRACKING_URI to the evaluation tracking service\n")
    os.environ.setdefault("MLFLOW_SUPPRESS_PRINTING_URL_TO_STDOUT", "true")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    client = MlflowClient(tracking_uri=tracking_uri)
    if args.export_traces:
        try:
            print(json.dumps(export_traces_now(client, args.export_traces)))
        except ValueError as error:
            parser.exit(1, f"{error}\n")
        except Exception as error:
            log.warning("Submission trace sync unavailable (%s)", type(error).__name__)
            parser.exit(1)
        return
    published = set()
    published_traces = set()
    while True:
        try:
            synchronize_scores(client, published, published_traces)
        except Exception as error:
            log.warning("Score synchronization unavailable (%s)", type(error).__name__)
            if not args.watch:
                raise SystemExit(1) from None
        if not args.watch:
            break
        time.sleep(30)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
