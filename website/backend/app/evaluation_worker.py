"""Independent execution and scoring processes for the evaluation queue."""

from __future__ import annotations

import argparse
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import suppress
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError

from src.kb_core.errors import BenchmarkError
from src.kb_core.identity import digest
from src.kb_core.llm_judge import JudgeUnavailable, judge
from src.harness.evaluation import enforce_token_budget, open_session, runner_error_status
from src.harness.paths import load_env_file
from src.kb_core.model_observation import redact_model_observation
from src.kb_core.tracing import redact_spans, valid_window

from .dataset_service import accepted_task, public_tasks
from .db import SessionLocal, engine
from .evaluation_service import (
    MAX_MANAGED_BUNDLE, _identifier, archive_submission, artifact_decision, expected_trials, score_submission, scoring_inputs,
)
from .evaluation_knowledge import managed_retriever
from .evaluation_queue import (
    CERTIFIED_JOBS, EXECUTION_JOBS, EXPORT_JOBS, LEASE_SECONDS, SCORING_JOBS, claim, enqueue, fenced, finish, record_event, scoring_job_for,
)
from .evaluation_tracing import deliver_feedback, export_feedback, export_trace, schedule_trace
from .evidence_store import managed_bundle
from .models import (
    Evaluation, EvaluationJob, EvaluationPlan, EvaluationSubmission, EvaluationTrial, EvidenceUpload, JudgeAttempt,
    TrialAttempt,
)
from .verify_lm import active_config, gateway_env, online_config


log = logging.getLogger(__name__)


class LeaseLost(Exception):
    pass


class CancellationRequested(Exception):
    pass


def _protect(db, job):
    if not fenced(db, job):
        raise LeaseLost


def _renew_run(session_factory, job):
    with session_factory() as db:
        _protect(db, job)
        if db.get(Evaluation, job.resource_id).status == "cancel_requested":
            raise CancellationRequested
        db.commit()


def _mark_interrupted(db, evaluation_id, status):
    attempts = db.scalars(select(TrialAttempt).join(EvaluationTrial).where(
        EvaluationTrial.evaluation_id == evaluation_id, TrialAttempt.status == "running",
    ))
    for attempt in attempts:
        attempt.status = status
        attempt.detail = {"reason_code": "CANCELLED" if status == "cancelled" else "LEASE_LOST"}
        schedule_trace(db, attempt.trial_id, attempt.attempt, attempt.detail)


def _ordered_trials(db, snapshot, evaluation_id):
    rows = {(trial.task_id, trial.repeat_index): trial for trial in db.scalars(
        select(EvaluationTrial).where(EvaluationTrial.evaluation_id == evaluation_id)
    )}
    return [rows[key] for key in expected_trials(snapshot) if key in rows]


def archive_managed_run(db, submission, snapshot=None):
    evaluation_id = submission.evaluation_id
    if snapshot is None:
        snapshot = db.get(EvaluationPlan, submission.plan_id).snapshot
    trials = _ordered_trials(db, snapshot, evaluation_id)
    attempts_by_trial = {}
    for attempt in db.scalars(
        select(TrialAttempt).join(EvaluationTrial).where(EvaluationTrial.evaluation_id == evaluation_id)
        .order_by(TrialAttempt.attempt)
    ):
        attempts_by_trial.setdefault(attempt.trial_id, []).append(attempt)
    trace_rows = [{"task_id": trial.task_id, "repeat_index": trial.repeat_index, "execution_attempt": attempt.attempt,
                   "status": attempt.status, "detail": attempt.detail}
                  for trial in trials for attempt in attempts_by_trial.get(trial.id, ())]
    archive, manifest = managed_bundle(snapshot, [trial.outcome for trial in trials if trial.outcome], trace_rows)
    if sum(entry["size"] for entry in manifest["files"]) > MAX_MANAGED_BUNDLE:
        raise ValueError("managed evidence bundle exceeds the size limit")
    archive_submission(db, submission, archive, manifest)


def _managed_submission(db, run):
    submission_id = _identifier("sub", run.id)
    if db.get(EvaluationSubmission, submission_id) is None:
        submission = EvaluationSubmission(id=submission_id, evaluation_id=run.id, plan_id=run.plan_id,
                                          tenant=run.tenant, actor=run.actor, source="managed", trust_level="managed")
        db.add(submission)
        db.flush()
        snapshot = db.get(EvaluationPlan, submission.plan_id).snapshot
        archive_managed_run(db, submission, snapshot)
        enqueue(db, scoring_job_for(snapshot), submission_id)


def _finish_exec(session_factory, job, status):
    with session_factory() as db:
        _protect(db, job)
        run = db.get(Evaluation, job.resource_id)
        if run.status == "cancel_requested":
            status = "cancelled"
        _mark_interrupted(db, run.id, "cancelled" if status == "cancelled" else "infra_error")
        if status != "cancelled":
            _managed_submission(db, run)
        run.status = status
        if not finish(db, job, status):
            raise LeaseLost
        db.commit()


def _run_trial_attempt(session_factory, job, trial_id, task, repeat, answer, budget, retrieve):
    with session_factory() as db:
        _protect(db, job)
        run = db.get(Evaluation, job.resource_id)
        if run.status == "cancel_requested":
            raise CancellationRequested
        trial = db.get(EvaluationTrial, trial_id)
        if trial.outcome:
            return trial.outcome["status"]
        attempts = db.scalars(select(TrialAttempt).where(TrialAttempt.trial_id == trial_id))
        index = max((attempt.attempt for attempt in attempts), default=0) + 1
        if index > budget["attempt_limit"]:
            trial.outcome = {"task_id": task["id"], "repeat_index": repeat, "status": "infra_error",
                             "execution_attempt": index - 1, "output": {}}
            db.commit()
            return "infra_error"
        db.add(TrialAttempt(trial_id=trial_id, attempt=index, status="running"))
        db.commit()

    def heartbeat():
        _renew_run(session_factory, job)

    observation = retrieval_span = None
    started_at_ns = time.time_ns()
    try:
        if retrieve is None:
            reply = answer(task, repeat, heartbeat)
        else:
            context, observation, retrieval_span = retrieve(task["question"])
            reply = answer(task, repeat, heartbeat, knowledge_context=context)
        row = enforce_token_budget(reply, budget.get("trial_token_limit"))
        status = row["status"]
        reason = "RESPONSE_RECEIVED"
        if row is not reply:
            reason = "TRIAL_TOKEN_LIMIT" if status == "budget_exceeded" else "TOKEN_USAGE_UNOBSERVED"
    except (BenchmarkError, OSError) as failure:
        code = getattr(failure, "code", "")
        status = runner_error_status(code)
        reason = code or "RUNNER_IO_ERROR"
        row = {"task_id": task["id"], "repeat_index": repeat, "status": status, "output": {}}
        if proof := getattr(failure, "execution_proof", None):
            row["execution_proof"] = proof
        if attempt_observation := getattr(failure, "model_observation", None):
            row["model_observation"] = attempt_observation
    ended_at_ns = time.time_ns()
    row["execution_attempt"] = index
    row.pop("retrieval_observation", None)
    if observation is not None:
        row["retrieval_observation"] = observation
    spans = redact_spans(row.pop("spans", None))
    model_observation = redact_model_observation(row.pop("model_observation", None))
    if model_observation:
        row["model_observation"] = model_observation
    if retrieval_span:
        spans.extend(redact_spans([retrieval_span]))
    with session_factory() as db:
        _protect(db, job)
        if db.get(Evaluation, job.resource_id).status == "cancel_requested":
            raise CancellationRequested
        attempt = db.get(TrialAttempt, (trial_id, index))
        attempt.status = status
        attempt.detail = {
            "reason_code": reason,
            "metrics": {name: value for name, value in row.get("metrics", {}).items()
                        if name in {"latency_ms", "input_tokens", "output_tokens"} and type(value) is int and value >= 0},
        }
        if valid_window(started_at_ns, ended_at_ns):
            attempt.detail["observed_window"] = [started_at_ns, ended_at_ns]
        if spans:
            attempt.detail["spans"] = spans
        if model_observation:
            attempt.detail["model_observation"] = model_observation
        schedule_trace(db, trial_id, index, attempt.detail)
        trial = db.get(EvaluationTrial, trial_id)
        retry = status == "infra_error" and index < budget["attempt_limit"]
        if not retry:
            trial.outcome = row
        db.commit()
    return None if retry else status


def _run_trial(session_factory, job, trial_id, task, repeat, answer, budget, retrieve):
    while True:
        status = _run_trial_attempt(session_factory, job, trial_id, task, repeat, answer, budget, retrieve)
        if status is not None:
            return status


def _execute(session_factory, job, runner):
    with session_factory() as db:
        _protect(db, job)
        run = db.get(Evaluation, job.resource_id)
        if run.status == "cancel_requested":
            raise CancellationRequested
        if job.fence > job.try_limit:
            return "failed"
        run.status = "running"
        _mark_interrupted(db, run.id, "infra_error")
        snapshot = db.get(EvaluationPlan, run.plan_id).snapshot
        hidden = snapshot["visibility"] == "hidden"
        if hidden != (job.kind in CERTIFIED_JOBS) or hidden and (runner or not snapshot.get("certified_binding")):
            return "failed"
        tasks = {} if hidden else {task["id"]: task for task in public_tasks(db, snapshot["dataset"])}
        trials = [(trial.id, trial.task_id, trial.repeat_index) for trial in _ordered_trials(db, snapshot, run.id)]
        if len(trials) != snapshot["expected_trials"]:
            return "failed"
        gateway = online_config(db) if not hidden and runner is None else None
        db.commit()
    if hidden:
        def heartbeat():
            _renew_run(session_factory, job)

        session = open_session(snapshot, heartbeat=heartbeat)
    elif gateway is not None:
        session = open_session(snapshot, gateway_env=gateway_env(gateway))
    else:
        session = (runner or open_session)(snapshot)
    retrieve = managed_retriever(snapshot)
    failed = False
    with session as answer:
        for trial, task_id, repeat in trials:
            if hidden:
                with session_factory() as db:
                    task = accepted_task(db, snapshot["dataset"], task_id)
                    if task is None:
                        raise BenchmarkError(5, "FROZEN_TASK_UNAVAILABLE", "无法读取计划中的冻结题目")
            else:
                task = tasks[task_id]
            status = _run_trial(session_factory, job, trial, task, repeat, answer, snapshot["budget"], retrieve)
            failed |= status == "infra_error"
    return "failed" if failed else "completed"


def _set_score_status(db, submission, status):
    submission.scoring_status = status
    if submission.upload_id:
        upload = db.get(EvidenceUpload, submission.upload_id)
        upload.assessment = {**upload.assessment, "status": status}


def _pause_judge(db, job, error, *, retry=False, key=None):
    payload = {**job.payload, "judge_error": error}
    if key:
        payload.update(task_id=key[0], repeat_index=key[1])
    else:
        record_event(db, job.resource_id, "scoring", job.id, scoring_job_id=job.id,
                     status="manual_review", error=error)
    if retry:
        wake = datetime.now(timezone.utc) + timedelta(seconds=5)
        db.execute(update(EvaluationJob).where(EvaluationJob.id == job.id).values(lease_until=wake, payload=payload))
    else:
        if not finish(db, job, "failed"):
            raise LeaseLost
        db.execute(update(EvaluationJob).where(EvaluationJob.id == job.id).values(payload=payload))
    submission = db.get(EvaluationSubmission, job.resource_id)
    if submission.scoring_status != "scored":
        _set_score_status(db, submission, "retrying" if retry else "manual_review")
    db.commit()


def _judge_trial(pool, session_factory, job, config, task, answer, golden, rules):
    # Network calls must not hold the queue row lock or a SQLite write transaction.
    future = pool.submit(judge, config, task, answer, {"answer": golden["answer"]}, rules)
    while not wait([future], timeout=LEASE_SECONDS / 3).done:
        with session_factory() as db:
            _protect(db, job)
            db.commit()
    return future.result()


def _score(session_factory, job):
    with session_factory() as db:
        _protect(db, job)
        submission = db.get(EvaluationSubmission, job.resource_id)
        if job.try_limit <= 0:
            return _pause_judge(db, job, "attempt_limit")
        try:
            snapshot, bank, trials = scoring_inputs(db, submission)
        except HTTPException as error:
            # Invalid or unreadable sealed inputs need operator intervention, not unlimited lease reclaims.
            return _pause_judge(db, job, error.detail["code"])
        if snapshot.get("submission_kind") == "artifact":
            operation = job.payload.get("operation", "score")
            set_id = _identifier("asmt", job.id if operation == "rescore" else job.resource_id)
            decisions = {key: artifact_decision(row["artifact_bytes"], bank[key[0]][1]["answer"])
                         for key, row in trials.items()}
            score_submission(db, submission, set_id, decisions=decisions, inputs=(snapshot, bank, trials))
            if not finish(db, job):
                raise LeaseLost
            db.commit()
            return
        config = active_config(db)
        try:
            if (snapshot["visibility"] != "public" or "judge" not in snapshot
                    or config.binding() != snapshot["judge"] or digest(snapshot["judge"]) != snapshot["verifier_digest"]):
                raise JudgeUnavailable("binding_mismatch")
        except JudgeUnavailable as error:
            return _pause_judge(db, job, str(error))
        if submission.scoring_status != "scored":
            _set_score_status(db, submission, "pending")
        saved = db.scalars(select(JudgeAttempt).where(JudgeAttempt.job_id == job.id).order_by(JudgeAttempt.attempt))
        latest = {(row.task_id, row.repeat_index): (row.attempt, row.result) for row in saved}
        db.commit()

    operation = job.payload.get("operation", "score")
    set_id = _identifier("asmt", job.id if operation == "rescore" else job.resource_id)
    decisions = {}
    with ThreadPoolExecutor(max_workers=1) as pool:
        for key, row in trials.items():
            if row["status"] != "completed":
                continue
            attempted, previous = latest.get(key, (0, {}))
            if "pass" in previous:
                decisions[key] = previous
                continue
            task, golden, rules = bank[key[0]]
            started = time.monotonic()
            answer = row["output"].get("answer")
            try:
                result = _judge_trial(pool, session_factory, job, config, task, answer, golden, rules)
            except JudgeUnavailable as error:
                result = {"error": str(error)}
            result["judge_latency_ms"] = round(1000 * (time.monotonic() - started))
            result["judge_attempt"] = attempted + 1
            with session_factory() as db:
                _protect(db, job)
                db.add(JudgeAttempt(job_id=job.id, task_id=key[0], repeat_index=key[1],
                                    attempt=attempted + 1, result=result))
                retry = attempted + 1 < job.try_limit
                fields = {k: result[k] for k in ("pass", "reason_code", "error", "judge_latency_ms", "judge_attempt")
                          if k in result}
                if "error" in result:
                    fields["status"] = "retrying" if retry else "manual_review"
                record_event(db, job.resource_id, "judge", [job.id, key, attempted + 1],
                             task_id=key[0], repeat_index=key[1], scoring_job_id=job.id, operation=operation,
                             assessment_set_id=set_id, judge_model=config.model, judge_version=snapshot["verifier_version"],
                             **fields)
                if "error" in result:
                    return _pause_judge(db, job, result["error"], retry=retry, key=key)
                db.commit()
            decisions[key] = result

    with session_factory() as db:
        _protect(db, job)
        submission = db.get(EvaluationSubmission, job.resource_id)
        score_submission(db, submission, set_id, decisions=decisions, inputs=(snapshot, bank, trials))
        if not finish(db, job):
            raise LeaseLost
        db.commit()


def run_once(kind, *, session_factory=SessionLocal, runner=None, exporter=None,
             feedback_exporter=deliver_feedback):
    kinds = {"execute": EXECUTION_JOBS, "certified": CERTIFIED_JOBS, "score": SCORING_JOBS,
             "export": EXPORT_JOBS}
    with session_factory() as db:
        job = claim(db, kinds[kind])
    if job is None:
        return False
    try:
        if kind in {"execute", "certified"}:
            try:
                status = _execute(session_factory, job, runner)
            except CancellationRequested:
                status = "cancelled"
            except (BenchmarkError, OSError) as exc:
                log.warning("evaluation %s runner setup failed (%s)", job.resource_id, type(exc).__name__)
                status = "failed"
            _finish_exec(session_factory, job, status)
        elif kind == "score":
            _score(session_factory, job)
        elif job.kind == "export":
            export_trace(session_factory, job, exporter)
        else:
            export_feedback(session_factory, job, feedback_exporter)
    except LeaseLost:
        log.info("lease expired for %s", job.id)
    return True


def main():
    parser = argparse.ArgumentParser(description="KB-Bench evaluation worker")
    parser.add_argument("kind", choices=("execute", "certified", "score", "export"))
    startup = parser.add_mutually_exclusive_group()
    startup.add_argument("--once", action="store_true")
    startup.add_argument("--check", action="store_true", help="Check the SQLite queue without claiming jobs")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.kind == "execute":
        load_env_file()
    elif args.kind == "score":
        load_env_file(only={"KB_MODEL_DSV41", "VERIFY_LM_BASE_URL", "VERIFY_LM_API_KEY",
                            "VERIFY_LM_AUTH_SCHEME", "VERIFY_LM_MODEL"})
    if args.check:
        try:
            with engine.connect() as connection:
                connection.execute(select(EvaluationJob.id).limit(0))
        except SQLAlchemyError:
            parser.exit(2, "Cannot read the SQLite evaluation queue. Check KB_DB and start the API first.\n")
        return
    tracking_uri = os.environ.get("KB_EVAL_MLFLOW_TRACKING_URI")
    tracking_client = None
    if args.kind == "export" and tracking_uri:
        from mlflow import MlflowClient

        from .mlflow_score_runs import recover_publication_jobs, run_publication_once

        tracking_client = MlflowClient(tracking_uri=tracking_uri)
    recovered = False
    with suppress(KeyboardInterrupt):
        while True:
            try:
                active = run_once(args.kind)
            except Exception as exc:
                log.warning("queue operation failed (%s); the job lease can be recovered", type(exc).__name__)
                if args.once:
                    raise SystemExit(1) from None
                active = False
            if tracking_client is not None:
                try:
                    if not recovered:
                        recover_publication_jobs()
                        recovered = True
                    active = run_publication_once(tracking_client) or active
                except Exception as exc:
                    log.warning("Publication queue operation deferred (%s)", type(exc).__name__)
                    if args.once:
                        raise SystemExit(1) from None
            if args.once:
                return
            if not active:
                time.sleep(1)
    engine.dispose()


if __name__ == "__main__":
    main()
