"""Asynchronous export of allowlisted attempt metadata to MLflow."""

from __future__ import annotations

import os

from sqlalchemy import select, text

from src.kb_core.identity import digest
from src.kb_core.tracing import SPAN_KINDS, redact_spans

from .evaluation_service import _identifier
from .evaluation_queue import enqueue, fenced, finish
from .models import (
    Assessment, AssessmentSet, Evaluation, EvaluationJob, EvaluationPlan, EvaluationSubmission,
    EvaluationTrial, TraceRef, TrialAttempt,
)

def lock_review(db, submission_id):
    if db.bind.dialect.name == "postgresql":
        key = int.from_bytes(bytes.fromhex(digest(["review-feedback", submission_id])[:16]), "big", signed=True)
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})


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


def deliver(data):
    from mlflow import MlflowClient, flush_trace_async_logging, set_tracking_uri
    from mlflow.exceptions import MlflowException

    tracking_uri = os.environ["KB_EVAL_MLFLOW_TRACKING_URI"]
    set_tracking_uri(tracking_uri)
    client = MlflowClient(tracking_uri=tracking_uri)
    name = data["experiment"]
    experiment = client.get_experiment_by_name(name)
    if experiment is None:
        try:
            exp_id = client.create_experiment(name)
        except MlflowException as failure:
            if failure.error_code != "RESOURCE_ALREADY_EXISTS":
                raise
            exp_id = client.get_experiment_by_name(name).experiment_id
    else:
        exp_id = experiment.experiment_id
    evaluation, export_id = data["evaluation_id"], data["export_id"]
    runs = client.search_runs([exp_id], filter_string=f"tags.kb_evaluation_id = '{evaluation}'", max_results=1)
    run = runs[0] if runs else client.create_run(exp_id, run_name=evaluation, tags={"kb_evaluation_id": evaluation})
    run_id = run.info.run_id
    traces = client.search_traces(experiment_ids=[exp_id], run_id=run_id, include_spans=False,
                                  filter_string=f"tags.kb_export_id = '{export_id}'", max_results=1)
    if traces:
        trace_id = traces[0].info.trace_id
        client.get_trace(trace_id, display=False)
        return run_id, trace_id
    root = client.start_trace("Trial attempt", experiment_id=exp_id, run_id=run_id,
                              attributes=data["attributes"], tags={"kb_export_id": export_id})
    if data["metrics"]:
        span = client.start_span("Runner metrics", root.trace_id, root.span_id, span_type="CHAIN",
                                 attributes=data["metrics"])
        client.end_span(root.trace_id, span.span_id)
    for entry in data.get("spans", []):
        name, kind = SPAN_KINDS[entry["kind"]]
        attributes = {key: entry[key] for key in ("duration_ms", "status") if key in entry}
        span = client.start_span(name, root.trace_id, root.span_id, span_type=kind, attributes=attributes)
        client.end_span(root.trace_id, span.span_id)
    client.end_trace(root.trace_id, status="OK" if data["status"] == "completed" else "ERROR")
    flush_trace_async_logging()
    client.get_trace(root.trace_id, display=False)
    return run_id, root.trace_id


def export_trace(session_factory, job, exporter=deliver):
    with session_factory() as db:
        if not fenced(db, job):
            return
        ref = db.get(TraceRef, job.resource_id)
        trial = db.get(EvaluationTrial, ref.trial_id)
        attempt = db.get(TrialAttempt, (ref.trial_id, ref.attempt))
        run = db.get(Evaluation, trial.evaluation_id)
        snapshot = db.get(EvaluationPlan, run.plan_id).snapshot
        attributes = {"evaluation_id": run.id, "repeat_index": str(trial.repeat_index),
                      "execution_attempt": str(attempt.attempt), "terminal_status": attempt.status}
        if snapshot["visibility"] == "public":
            attributes["task_id"] = trial.task_id
        data = {
            "export_id": ref.id, "evaluation_id": run.id, "status": attempt.status,
            "experiment": f"kb-bench-{digest(run.tenant)[:10]}-{snapshot['dataset'].partition('@')[0]}",
            "attributes": attributes, "metrics": attempt.detail.get("metrics", {}),
            "spans": redact_spans(attempt.detail.get("spans")),
        }
        db.commit()
    try:
        run_id, trace_id = exporter(data)
    except Exception:
        with session_factory() as db:
            if fenced(db, job):
                db.get(TraceRef, job.resource_id).export_status = "trace_failed"
                db.commit()
        return
    with session_factory() as db:
        if not finish(db, job):
            return
        ref = db.get(TraceRef, job.resource_id)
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
    key = "kb_bench_objective_score"
    latest = None
    for prior in trace.info.assessments or ():
        metadata = prior.metadata or {}
        if prior.name != key or metadata.get("submission_id") != data["submission_id"]:
            continue
        previous = int(metadata.get("review_revision", 0))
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


def export_feedback(session_factory, job, exporter=deliver_feedback):
    with session_factory() as db:
        if not fenced(db, job):
            return
        queue_row = db.get(EvaluationJob, job.id)
        payload = queue_row.payload
        lock_review(db, payload["submission"])
        submission = db.get(EvaluationSubmission, payload["submission"])
        revision = payload["review_revision"]
        if submission.review_revision != revision or submission.reviewed_set_id != payload["assessment_set"]:
            finish(db, job)
            db.commit()
            return
        ref = db.get(TraceRef, job.resource_id)
        if not ref.target_trace:
            db.commit()
            return
        assessment_set = db.get(AssessmentSet, payload["assessment_set"])
        item = db.get(Assessment, (assessment_set.id, payload["task_id"], payload["repeat_index"]))
        data = {
            "trace_id": ref.target_trace, "submission_id": submission.id, "review_revision": revision,
            "decision": payload["decision"], "assessment_set_id": assessment_set.id,
            "verifier_digest": assessment_set.verifier_digest,
            "value": {field: item.outcome[field] for field in ("pass", "score", "reason_code")},
        }
        try:
            target = exporter(data)
        except Exception:
            queue_row.payload = {**payload, "export_status": "feedback_failed"}
            db.commit()
            return
        if not finish(db, job):
            return
        queue_row.payload = {**payload, "mlflow_assessment_id": target, "export_status": "exported"}
        db.commit()
