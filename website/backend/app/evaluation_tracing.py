"""Export one trace per public trial and attach review feedback."""

from __future__ import annotations

import json
import os

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert

from src.kb_core.bundle import task_prompt
from src.kb_core.identity import digest
from src.kb_core.tracing import SPAN_KINDS, redact_spans, valid_window
from src.kb_core.model_observation import redact_model_observation
from src.kb_core.trace_protocol import trace_payload, trace_timestamp_ns

from .dataset_service import accepted_task
from .evaluation_service import _identifier
from .evaluation_queue import enqueue, fenced, finish
from .models import (
    Assessment, AssessmentSet, Evaluation, EvaluationJob, EvaluationPlan, EvaluationSubmission,
    EvaluationTrial, TraceRef, TrialAttempt,
)


def trace_secrets():
    return tuple(value for key, value in os.environ.items() if key.endswith(("_API_KEY", "_TOKEN")) and value)


def trial_io(task, row):
    # A public question and submitted answer are distinct from the verifier's reference and tool payloads.
    answer = row["output"].get("answer") if row["status"] == "completed" else {"status": row["status"]}
    question = {"messages": [{"role": "user", "content": task_prompt(task)}]}
    if isinstance(answer, str):
        answer = {"messages": [{"role": "assistant", "content": answer}]}
    return trace_payload([question, answer], trace_secrets())


def schedule_trace(db, trial_id, attempt, detail):
    ref_id = _identifier("trace", digest([trial_id, attempt]))
    db.add(TraceRef(id=ref_id, trial_id=trial_id, attempt=attempt, source="managed", artifact_digest=digest(detail)))
    enqueue(db, "export", ref_id)


def schedule_review_feedback(db, submission, assessment_set, revision, decision):
    if not submission.evaluation_id:
        return
    traces = db.execute(
        select(TraceRef, EvaluationTrial.task_id, EvaluationTrial.repeat_index)
        .join(EvaluationTrial, EvaluationTrial.id == TraceRef.trial_id)
        .where(EvaluationTrial.evaluation_id == submission.evaluation_id, TraceRef.source == "managed")
        .order_by(TraceRef.attempt)
    )
    final = {(task, repeat): ref for ref, task, repeat in traces}
    scored = db.scalars(select(Assessment).where(Assessment.assessment_set_id == assessment_set.id))
    for item in scored:
        ref = final.get((item.task_id, item.repeat_index))
        if ref:
            key = _identifier("rf", digest([submission.id, revision, ref.id]))
            enqueue(db, "feedback", ref.id, key=key, payload={
                "submission": submission.id, "assessment_set": assessment_set.id,
                "review_revision": revision, "decision": decision,
                "task_id": item.task_id, "repeat_index": item.repeat_index,
            })


def deliver(data, db, tenant, snapshot):
    from mlflow import MlflowClient, flush_trace_async_logging, set_tracking_uri
    from .mlflow_score_runs import existing_trace, submission_run, sync_judgements

    tracking_uri = os.environ["KB_EVAL_MLFLOW_TRACKING_URI"]
    set_tracking_uri(tracking_uri)
    client = MlflowClient(tracking_uri=tracking_uri)
    evaluation_id = data["evaluation_id"]
    submission_id = _identifier("sub", evaluation_id)
    run = submission_run(db, client, tenant, submission_id, snapshot, evaluation_id).info
    exp_id, run_id = run.experiment_id, run.run_id
    export_id = data["export_id"]
    trace_id = existing_trace(client, run, export_id)
    if trace_id:
        sync_judgements(db, client, run, submission_id, trace_id=trace_id)
        return run_id, trace_id
    window = data.get("observed_window", [])
    timed = len(window) == 2 and valid_window(*window)
    attributes = {**data["attributes"], "timing_source": "observed" if timed else "export_only"}
    if data["metrics"]:
        attributes["runner_metrics"] = json.dumps(data["metrics"], sort_keys=True)
    observed, unobserved = [], []
    for entry in data.get("spans", []):
        start, end = entry.get("started_at_ns"), entry.get("ended_at_ns")
        if timed and valid_window(start, end) and window[0] <= start <= end <= window[1]:
            observed.append(entry)
        else:
            unobserved.append({key: entry[key] for key in ("kind", "status", "duration_ms") if key in entry})
    if unobserved:
        attributes["unobserved_spans"] = json.dumps(unobserved, sort_keys=True)
    root = client.start_trace("Trial attempt", inputs=data["question"], experiment_id=exp_id, run_id=run_id,
                              attributes=attributes, tags={"kb_export_id": export_id, "kb_stage": "managed",
                                  "kb_submission_id": submission_id, "kb_task_id": attributes["task_id"],
                                  "kb_repeat_index": attributes["repeat_index"]},
                              **({"start_time_ns": window[0]} if timed else {}))
    for entry in observed:
        name, kind = SPAN_KINDS[entry["kind"]]
        detail = {key: entry[key] for key in ("duration_ms", "status") if key in entry}
        span = client.start_span(name, root.trace_id, root.span_id, span_type=kind, attributes=detail,
                                 start_time_ns=entry["started_at_ns"])
        status = {"status": "OK" if entry["status"] == "ok" else "ERROR"} if "status" in entry else {}
        client.end_span(root.trace_id, span.span_id, end_time_ns=entry["ended_at_ns"], **status)
    client.end_trace(root.trace_id, outputs=data["answer"], status="OK" if data["status"] == "completed" else "ERROR",
                     **({"end_time_ns": window[1]} if timed else {}))
    flush_trace_async_logging()
    sync_judgements(db, client, run, submission_id, trace_id=root.trace_id)
    return run_id, root.trace_id


def export_trace(session_factory, job, exporter=None):
    with session_factory() as db:
        if not fenced(db, job):
            return
        ref, trial, attempt, run, snapshot = db.execute(
            select(TraceRef, EvaluationTrial, TrialAttempt, Evaluation, EvaluationPlan.snapshot)
            .join_from(TraceRef, EvaluationTrial).join_from(EvaluationTrial, Evaluation).join_from(Evaluation, EvaluationPlan)
            .join(TrialAttempt, (TrialAttempt.trial_id == TraceRef.trial_id) & (TrialAttempt.attempt == TraceRef.attempt))
            .where(TraceRef.id == job.resource_id)
        ).one()
        attributes = {"evaluation_id": run.id, "repeat_index": str(trial.repeat_index),
                      "execution_attempt": str(attempt.attempt), "terminal_status": attempt.status}
        if (snapshot["visibility"] != "public" or "judge" not in snapshot or not trial.outcome
                or ref.attempt != trial.outcome["execution_attempt"]):
            ref.export_status = "skipped"
            finish(db, job)
            db.commit()
            return
        attributes["task_id"] = trial.task_id
        if ref.attempt > 1:
            attributes["prior_attempts"] = [
                {"attempt": prior.attempt, "status": prior.status, "reason_code": prior.detail["reason_code"]}
                for prior in db.scalars(select(TrialAttempt).where(
                    TrialAttempt.trial_id == trial.id, TrialAttempt.attempt < ref.attempt).order_by(TrialAttempt.attempt))
            ]
        spans = redact_spans(attempt.detail.get("spans"))
        observation = redact_model_observation(attempt.detail.get("model_observation"))
        model_spans = [span for span in spans if span["kind"] == "model_request"]
        if observation and len(model_spans) == 1 and "started_at_ns" not in model_spans[0]:
            start = trace_timestamp_ns(observation["started_at"])
            end = trace_timestamp_ns(observation["ended_at"])
            if valid_window(start, end):
                model_spans[0].update(started_at_ns=start, ended_at_ns=end)
        data = {
            "export_id": ref.id, "evaluation_id": run.id, "status": attempt.status,
            "attributes": attributes, "metrics": attempt.detail.get("metrics", {}),
            "spans": spans,
        }
        window = attempt.detail.get("observed_window")
        if isinstance(window, list) and len(window) == 2 and valid_window(*window):
            data["observed_window"] = window
        task = accepted_task(db, snapshot["dataset"], trial.task_id)
        data["question"], data["answer"] = trial_io(task, trial.outcome)
        tenant = run.tenant
        db.commit()
        try:
            run_id, trace_id = exporter(data) if exporter else deliver(data, db, tenant, snapshot)
        except Exception:
            if fenced(db, job):
                ref.export_status = "trace_failed"
                db.commit()
            return
        if finish(db, job):
            ref.target_run, ref.target_trace, ref.export_status = run_id, trace_id, "exported"
            db.commit()


def deliver_feedback(data):
    import mlflow
    from mlflow.entities import AssessmentSource

    tracking_uri = os.environ["KB_EVAL_MLFLOW_TRACKING_URI"]
    mlflow.set_tracking_uri(tracking_uri)
    client = mlflow.MlflowClient(tracking_uri=tracking_uri)
    trace_id, revision = data["trace_id"], data["review_revision"]
    trace = client.get_trace(trace_id, display=False)
    # Current approval is a projection. Run artifacts retain every review revision.
    key = "kb_bench_approved_score"
    latest = None
    for prior in trace.info.assessments or ():
        metadata = prior.metadata or {}
        if prior.name != key or metadata.get("submission_id") != data["submission_id"]:
            continue
        previous = int(metadata.get("review_revision", 0))
        if data["decision"] == "cleanup":
            # A late approval must never retract a replacement, even on the same Trace.
            if previous == revision and metadata.get("assessment_set_id") == data["assessment_set_id"]:
                mlflow.delete_assessment(trace_id, prior.assessment_id)
            continue
        if previous < revision:
            mlflow.delete_assessment(trace_id, prior.assessment_id)
        elif previous == revision:
            latest = prior.assessment_id
        else:
            return prior.assessment_id
    if data["decision"] != "verify" or latest:
        return latest
    assessment = mlflow.log_feedback(
        trace_id=trace_id, name=key, value=data["value"],
        source=AssessmentSource(source_type="CODE", source_id=data["verifier_digest"]),
        metadata={"submission_id": data["submission_id"], "assessment_set_id": data["assessment_set_id"],
                  "review_revision": str(revision)},
    )
    return assessment.assessment_id


def _review_matches(submission, payload):
    return (submission is not None and submission.review_revision == payload["review_revision"]
            and submission.reviewed_set_id == payload["assessment_set"])


def _queue_cleanup(db, job, trace_id):
    # A takeover may already have finished this job before the old HTTP request returned.
    # Deduplicate callbacks for the same attempt, but reconcile each late attempt separately.
    key = _identifier("cleanup", digest([job.id, job.fence]))
    db.execute(insert(EvaluationJob).values(
        id=key, resource_id=job.resource_id, kind="feedback",
        payload={**job.payload, "decision": "cleanup", "trace_id": trace_id},
    ).on_conflict_do_nothing(index_elements=["id"]))


def export_feedback(session_factory, job, exporter=deliver_feedback):
    with session_factory() as db:
        if not fenced(db, job):
            return
        payload = job.payload
        submission = db.get(EvaluationSubmission, payload["submission"])
        revision = payload["review_revision"]
        current = _review_matches(submission, payload)
        cleanup = payload["decision"] == "cleanup"
        if not current and payload["decision"] == "verify" and job.fence > 1:
            cleanup = True  # A previous attempt may have died after the remote write.
        if (cleanup and current) or (not cleanup and not current):
            finish(db, job)
            db.commit()
            return
        trace_id = payload.get("trace_id") or db.get(TraceRef, job.resource_id).target_trace
        if not trace_id:
            db.commit()
            return
        assessment_set, item = db.execute(
            select(AssessmentSet, Assessment).join(Assessment).where(
                AssessmentSet.id == payload["assessment_set"], Assessment.task_id == payload["task_id"],
                Assessment.repeat_index == payload["repeat_index"],
            )
        ).one()
        data = {
            "trace_id": trace_id, "submission_id": payload["submission"], "review_revision": revision,
            "decision": "cleanup" if cleanup else payload["decision"], "assessment_set_id": assessment_set.id,
            "verifier_digest": assessment_set.verifier_digest,
            "value": {field: item.outcome[field] for field in ("pass", "score", "reason_code")},
        }
        db.commit()  # Release the SQLite writer before any remote I/O.

    try:
        target = exporter(data)
    except Exception:
        result = None  # Retry via deliver_feedback's remote review revision lookup.
    else:
        result = {**payload, "mlflow_assessment_id": target, "export_status": "reconciled" if cleanup else "exported"}

    # A fresh session avoids a stale identity map even with expire_on_commit=False.
    with session_factory() as db:
        owned = fenced(db, job)
        current = _review_matches(db.get(EvaluationSubmission, payload["submission"]), payload)
        if (cleanup and current) or (not cleanup and not current):
            if not cleanup and payload["decision"] == "verify":
                _queue_cleanup(db, job, trace_id)
            if owned:
                finish(db, job)
            db.commit()
            return
        if not owned:
            return
        if result is None:
            db.get(EvaluationJob, job.id).payload = {**payload, "export_status": "feedback_failed"}
        elif not finish(db, job, payload=result):
            return
        db.commit()
