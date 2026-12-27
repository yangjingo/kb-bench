"""Export answers and observed telemetry from approved public submissions."""

import logging
from datetime import timezone

from fastapi import HTTPException
from sqlalchemy import func, select

from src.kb_core.bundle import manifest_digest
from src.kb_core.identity import digest
from src.kb_core.model_observation import redact_model_observation
from src.kb_core.trace_protocol import CLIENT_TRACE_PATH, trace_attempt, trace_timestamp_ns, validate_trace
from src.kb_core.tracing import SPAN_KINDS

from .db import SessionLocal
from .evaluation_service import BundleReference, load_artifact, verify_bundle
from .evaluation_tracing import trace_secrets, trial_io
from .evidence_store import bundle_duration_ms
from .models import AssessmentSet, EvaluationJob, EvaluationPlan, EvaluationSubmission, SubmissionArtifact


log = logging.getLogger(__name__)


def _observed_window(row):
    observation = redact_model_observation(row.get("model_observation"))
    if not observation:
        return None
    start, end = (trace_timestamp_ns(observation[key]) for key in ("started_at", "ended_at"))
    if not 0 <= end - start <= 3_600_000_000_000:
        return None
    return start, end


def _token_usage(metrics):
    if not isinstance(metrics, dict):
        return None
    counts = [metrics.get(field) for field in ("input_tokens", "output_tokens")]
    if all(type(count) is int and 0 <= count <= 2**31 - 1 for count in counts):
        return {"input_tokens": counts[0], "output_tokens": counts[1], "total_tokens": sum(counts)}
    return None


def _write_trace(client, run, submission_id, artifact_digest, trial, row, window, usage, steps, task_input,
                 *, lease_guard=None):
    from mlflow import flush_trace_async_logging
    from mlflow.tracing.constant import SpanAttributeKey

    task, repeat = trial
    attempt = row.get("execution_attempt", 1)
    export_id = digest([submission_id, artifact_digest, task, repeat, attempt])
    from .mlflow_score_runs import existing_trace

    if existing_trace(client, run, export_id):
        return False

    source = "client_observed" if window else "submitted_answer"
    attributes = {"task_id": task, "repeat_index": repeat, "execution_attempt": attempt,
                  "terminal_status": row["status"], "observation_source": source}
    if usage:
        attributes[SpanAttributeKey.CHAT_USAGE] = usage
    if task_input:
        question, answer = trial_io(task_input, row)
    else:  # Preserve historical, observation-only exports.
        question = steps[0]["inputs"] if steps else None
        answer = steps[-1]["outputs"] if steps else None
    # 查重可能跨过租期。接管者已发布时，旧消费者不能再使用先前的空结果。
    if lease_guard is not None:
        lease_guard()
    root = client.start_trace("KB-Bench client trial", span_type="CHAIN", attributes=attributes,
                              inputs=question,
                              start_time_ns=window[0] if window else None, experiment_id=run.experiment_id, run_id=run.run_id,
                              tags={"kb_export_id": export_id, "kb_submission_id": submission_id,
                                    "kb_stage": "client", "kb_task_id": task, "kb_repeat_index": str(repeat),
                                    "kb_observation_source": source})
    for step in steps:
        name, kind = SPAN_KINDS[step["kind"]]
        child = client.start_span(name, trace_id=root.trace_id, parent_id=root.span_id, span_type=kind,
                                  inputs=step["inputs"], start_time_ns=trace_timestamp_ns(step["started_at"]))
        client.end_span(root.trace_id, child.span_id, outputs=step["outputs"],
                        end_time_ns=trace_timestamp_ns(step["ended_at"]),
                        status="OK" if step["status"] == "ok" else "ERROR")
    client.end_trace(root.trace_id, end_time_ns=window[1] if window else None, status="OK" if row["status"] == "completed" else "ERROR",
                     outputs=answer)
    flush_trace_async_logging()
    client.get_trace(root.trace_id, display=False)
    return True


def publish_submission_traces(client, submission_id, *, session_factory=SessionLocal,
                              expected_assessment_id=None, expected_revision=None, lease_guard=None):
    from mlflow import set_tracking_uri
    from mlflow.entities import Metric

    from .mlflow_score_runs import find_score_run, sync_judgements

    set_tracking_uri(client.tracking_uri)
    if lease_guard is not None:
        lease_guard()
    with session_factory.begin() as db:
        submission = db.get(EvaluationSubmission, submission_id)
        if expected_revision is not None and (submission is None or submission.review_revision != expected_revision
                or submission.reviewed_set_id != expected_assessment_id or submission.review_status != "verified"):
            return None  # superseded or revoked before delivery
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
        reference = BundleReference(plan_id=submission.plan_id, manifest_digest=manifest_digest(artifact.manifest),
                                    upload_id=submission.upload_id or "")
        try:
            evidence = verify_bundle(load_artifact(artifact), reference, snapshot)
            rows, records = evidence.trials, evidence.traces
        except HTTPException as error:
            raise ValueError("Unable to validate the sealed evidence against its frozen plan") from error
        if len(rows) != score.summary["coverage"]["submitted"]:
            raise ValueError("The sealed trial count differs from the approved assessment")
        run = find_score_run(client, score, submission, snapshot)
        if run is None:
            raise ValueError("Synchronize the approved score to its MLflow Run first")

        # Reject private fields during verification, then redact server secrets before any export.
        if records and (secrets := trace_secrets()):
            for key, record in records.items():
                records[key] = validate_trace(record, secrets=secrets)
        tasks = {t["id"]: t for t in snapshot["tasks"]} if "judge" in snapshot else {}
        observed = exported = token_observed = input_tokens = output_tokens = 0
        for trial, row in rows.items():
            if lease_guard is not None:
                lease_guard()
            record = records.get(trace_attempt(row))
            steps = record["steps"] if record else ()
            if steps:
                window = (trace_timestamp_ns(steps[0]["started_at"]),
                          max(trace_timestamp_ns(step["ended_at"]) for step in steps))
            else:
                window = None if records else _observed_window(row)
            usage = _token_usage(row.get("metrics"))
            if usage:
                token_observed += 1
                input_tokens += usage["input_tokens"]
                output_tokens += usage["output_tokens"]
            if window:
                observed += 1
            if window or tasks:
                exported += _write_trace(client, run, submission_id, artifact.sha256, trial, row, window, usage,
                                         steps, tasks.get(trial[0]), lease_guard=lease_guard)
        if tasks:
            if lease_guard is not None:
                lease_guard()
            sync_judgements(db, client, run, submission_id)
        expected = score.summary["total"]
        metrics = {"client_trace_observed_trials": observed, "client_trace_coverage_pct": 100 * observed / expected,
                   "client_token_observed_trials": token_observed}
        if records:
            metrics["client_trace_steps"] = sum(len(record["steps"]) for record in records.values())
        if token_observed:
            metrics.update(client_input_tokens=input_tokens, client_output_tokens=output_tokens)
        if (duration := bundle_duration_ms(rows.values(), expected)) is not None:
            metrics["total_duration_ms"] = duration
        timestamp = int((score.created_at if score.created_at.tzinfo else
                         score.created_at.replace(tzinfo=timezone.utc)).timestamp() * 1000)
        if lease_guard is not None:
            lease_guard()
        client.log_batch(run.run_id, metrics=[Metric(name, value, timestamp, 0) for name, value in metrics.items()])
        return {"submission_id": submission_id, "run_id": run.run_id, "exported_traces": exported, **metrics}


def publish_approved_client_traces(client, published=None, *, session_factory=SessionLocal):
    # Judge plans can reconstruct each question and answer without a client trace file.
    from .mlflow_score_runs import _rearm, _wake_backlog, drain_publication_queue, enqueue_publication

    published = set() if published is None else published
    has_judge = func.json_type(EvaluationPlan.snapshot, "$.judge") == "object"
    statement = (
        select(EvaluationSubmission.id, EvaluationSubmission.reviewed_set_id, EvaluationSubmission.review_revision,
               has_judge, SubmissionArtifact.manifest)
        .join(SubmissionArtifact, SubmissionArtifact.submission_id == EvaluationSubmission.id)
        .join(EvaluationPlan, EvaluationPlan.id == EvaluationSubmission.plan_id)
        .where(EvaluationSubmission.evaluation_id.is_(None),
               EvaluationSubmission.review_status == "verified",
               EvaluationSubmission.trust_level == "server_verified",
               EvaluationPlan.snapshot["visibility"].as_string() == "public")
    )
    with session_factory() as db:
        pending = [(submission_id, assessment_id, revision)
                   for submission_id, assessment_id, revision, judged, manifest in db.execute(statement)
                   if (submission_id, assessment_id) not in published
                   and (judged or any(item["path"] == CLIENT_TRACE_PATH for item in manifest["files"]))]
    if not pending:
        return 0
    jobs = []
    with session_factory.begin() as db:
        for submission_id, assessment_id, revision in pending:
            job_id = enqueue_publication(db, "client_trace", submission_id, assessment_id, revision=revision)
            jobs.append((submission_id, assessment_id, job_id))
        _rearm(db, [job_id for _, _, job_id in jobs])
        # 手动补同步同时唤醒该提交积压的评分与事件作业，仍由同一个消费入口按序处理。
        _wake_backlog(db, [submission_id for submission_id, _, _ in jobs])
    drain_publication_queue(client, session_factory=session_factory)
    total = 0
    with session_factory() as db:
        for submission_id, assessment_id, job_id in jobs:
            job = db.get(EvaluationJob, job_id)
            if job and job.status == "completed" and job.payload.get("export_status") == "exported":
                published.add((submission_id, assessment_id))
                total += job.payload.get("exported_traces", 0)
    return total
