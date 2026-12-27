"""Independent scoring and export processes for the evaluation queue."""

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

from src.kb_core.identity import digest
from src.kb_core.llm_judge import JudgeUnavailable, judge
from src.harness.paths import load_env_file

from .db import SessionLocal, engine
from .evaluation_queue import EXPORT_JOBS, LEASE_SECONDS, SCORING_JOBS, claim, fenced, finish, record_event
from .evaluation_service import _identifier, artifact_decision, score_submission, scoring_inputs
from .evaluation_tracing import deliver_feedback, export_feedback, export_trace
from .models import EvaluationJob, EvaluationSubmission, EvidenceUpload, JudgeAttempt
from .seal_existing_evidence import backfill_missing_seals
from .verify_lm import active_config


log = logging.getLogger(__name__)


class LeaseLost(Exception):
    pass


def _protect(db, job):
    if not fenced(db, job):
        raise LeaseLost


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
    elif not finish(db, job, "failed", payload=payload):
        raise LeaseLost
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


def _commit_score(db, job, submission, set_id, inputs, decisions):
    score_submission(db, submission, set_id, decisions=decisions, inputs=inputs)
    if not finish(db, job):
        raise LeaseLost
    db.commit()


def _score(session_factory, job):
    with session_factory() as db:
        _protect(db, job)
        submission = db.get(EvaluationSubmission, job.resource_id)
        if job.try_limit <= 0:
            return _pause_judge(db, job, "attempt_limit")
        try:
            inputs = scoring_inputs(db, submission)
            snapshot, bank, trials = inputs
        except HTTPException as error:
            # Invalid or unreadable sealed inputs need operator intervention, not unlimited lease reclaims.
            return _pause_judge(db, job, error.detail["code"])
        operation = job.payload.get("operation", "score")
        set_id = _identifier("asmt", job.id if operation == "rescore" else job.resource_id)
        if snapshot.get("submission_kind") == "artifact":
            decisions = {key: artifact_decision(row["artifact_bytes"], bank[key[0]][1]["answer"])
                         for key, row in trials.items()}
            return _commit_score(db, job, submission, set_id, inputs, decisions)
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
        _commit_score(db, job, submission, set_id, inputs, decisions)


def run_once(kind, *, session_factory=SessionLocal, exporter=None, feedback_exporter=deliver_feedback):
    kinds = {"score": SCORING_JOBS, "export": EXPORT_JOBS}
    with session_factory() as db:
        job = claim(db, kinds[kind])
    if job is None:
        return False
    try:
        if kind == "score":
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
    parser.add_argument("kind", choices=("score", "export"))
    startup = parser.add_mutually_exclusive_group()
    startup.add_argument("--once", action="store_true")
    startup.add_argument("--check", action="store_true", help="Check the SQLite queue without claiming jobs")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.kind == "score":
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
                if args.kind == "score":
                    try:
                        if backfill_missing_seals():
                            log.info("已补封缺失封存的旧托管记录")
                    except Exception as exc:
                        log.warning("旧证据补封失败 (%s)", type(exc).__name__)
                time.sleep(1)
    engine.dispose()


if __name__ == "__main__":
    main()
