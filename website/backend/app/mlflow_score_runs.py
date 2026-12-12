"""Publish public, independently scored revisions as native MLflow Runs."""

from __future__ import annotations

import argparse
from datetime import timezone
import json
import logging
import os
import time
from math import isfinite

from sqlalchemy import select, text

from src.kb_core.identity import digest

from .db import SessionLocal
from .evaluation_service import attempt_observations, comparison_conditions, summarize_resources
from .models import AssessmentSet, EvaluationJob, EvaluationPlan, EvaluationSubmission, SubmissionArtifact
from .evaluation_queue import PUBLICATION_JOBS, claim, defer_publication, enqueue_publication, finish


log = logging.getLogger(__name__)
SCORE_EXPERIMENT_TAG = "mlflow.experimentKind"
SCORE_EXPERIMENT_KIND = "custom_model_development"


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
    for name in ("citation", "retrieval"):
        metric = summary.get(name)
        if metric and metric["rate"] is not None:
            values[f"{name}_hit_rate_pct"] = 100 * metric["rate"]
            values[f"{name}_observed_trials"] = metric["observed"]
    if resources:
        values.update(latency_p50_ms=resources["latency_ms"]["p50"], latency_p95_ms=resources["latency_ms"]["p95"],
                      input_tokens=resources["tokens"]["input"], output_tokens=resources["tokens"]["output"],
                      execution_attempts=resources["attempts"])
        cost = resources["cost"]
        if cost["total_cost"] is not None:
            values[f'total_cost_{cost["currency"]}'] = cost["total_cost"]
    return {name: value for name, value in values.items() if value is not None and isfinite(value)}


def score_experiment_name(score, submission, snapshot):
    group = digest([submission.tenant, comparison_conditions(snapshot), snapshot.get("repeat_seeds", []),
                    score.verifier_digest, score.rules_digest])[:10]
    return f'kb-bench-scores-{snapshot["dataset"]}-{snapshot["profile"]}-{group}'


def find_score_run(client, score, submission, snapshot):
    experiment = client.get_experiment_by_name(score_experiment_name(score, submission, snapshot))
    if experiment is None or experiment.lifecycle_stage != "active":
        return None
    key = digest([submission.tenant, score.id])
    matches = client.search_runs([experiment.experiment_id], filter_string=f"tags.kb_score_key = '{key}'",
                                 max_results=1)
    return matches[0].info if matches and matches[0].info.status == "FINISHED" else None


def _publish(db, client, score, submission, snapshot, experiments):
    from mlflow.entities import Metric, Param

    key = digest([submission.tenant, score.id])
    if db.bind.dialect.name == "postgresql":
        lock = int.from_bytes(bytes.fromhex(key[:16]), "big", signed=True)
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock})
    experiment_name = score_experiment_name(score, submission, snapshot)
    if experiment_name not in experiments:
        experiments[experiment_name] = _experiment(client, experiment_name)
    experiment = experiments[experiment_name]
    if experiment is None:
        return False
    matches = client.search_runs([experiment], filter_string=f"tags.kb_score_key = '{key}'", max_results=2)
    if len(matches) > 1:
        raise RuntimeError("Duplicate MLflow runs for one assessment")
    model, harness = snapshot["agent_config"]["model"], snapshot["agent_config"]["harness"]
    previous_name = f'{harness["name"]} × {model["name"]}'
    run_name = f'{submission.id} · {previous_name}'
    params = {
        "dataset": snapshot["dataset"], "profile": snapshot["profile"], "dataset_digest": snapshot["dataset_digest"],
        "task_list_digest": snapshot["task_list_digest"], "environment_protocol": snapshot["environment_protocol"],
        "repeat_count": snapshot["repeat_count"], "verifier_digest": score.verifier_digest,
        "scoring_rules_digest": score.rules_digest, "model": model["name"], "model_snapshot": model["snapshot"],
        "harness": harness["name"], "harness_revision": harness["revision"], "score_source": submission.trust_level,
        "submission_id": submission.id, "assessment_set_id": score.id, "evaluation_id": submission.evaluation_id or "",
    }
    if judge := score.summary.get("judge"):
        for field in ("model", "version", "gateway_digest", "prompt_digest"):
            params[f"judge_{field}"] = judge[field]
    if matches:
        run = matches[0]
        if run.data.tags.get("kb_submission_id") != submission.id:
            client.set_tag(run.info.run_id, "kb_submission_id", submission.id)
        if run.info.run_name == previous_name:
            client.update_run(run.info.run_id, name=run_name)
        if run.info.status == "FINISHED":
            missing = [Param(name, str(value)) for name, value in params.items() if value and name not in run.data.params]
            if missing:
                client.log_batch(run.info.run_id, params=missing)
            return run.info.run_id
    else:
        run = client.create_run(
            experiment, run_name=run_name,
            tags={"kb_score_key": key, "kb_assessment_set_id": score.id, "kb_submission_id": submission.id},
        )
    resources = None
    if submission.evaluation_id:
        observations = attempt_observations(db, [submission.evaluation_id])[submission.evaluation_id]
        resources = summarize_resources(observations, snapshot, score.summary["passed"])
    created = score.created_at
    timestamp = int((created if created.tzinfo else created.replace(tzinfo=timezone.utc)).timestamp() * 1000)
    run_id = run.info.run_id
    client.log_batch(
        run_id,
        metrics=[Metric(name, value, timestamp, 0) for name, value in _metrics(score.summary, resources).items()],
        params=[Param(name, str(value)) for name, value in params.items() if value],
    )
    client.set_terminated(run_id, status="FINISHED")
    return run_id


def publish_scores(client, published=None, *, session_factory=SessionLocal):
    """Reconcile scores from PostgreSQL without re-running any evaluation."""
    published = set() if published is None else published
    experiments = {}
    statement = (select(AssessmentSet.id).join(EvaluationSubmission).join(EvaluationPlan)
                 .where(EvaluationPlan.snapshot["visibility"].as_string() == "public")
                 .order_by(AssessmentSet.id))
    with session_factory() as db:
        identifiers = [identifier for identifier in db.scalars(statement) if identifier not in published]
    synchronized = 0
    for identifier in identifiers:
        with session_factory.begin() as db:
            score = db.get(AssessmentSet, identifier)
            submission = db.get(EvaluationSubmission, score.submission_id)
            snapshot = db.get(EvaluationPlan, submission.plan_id).snapshot
            synchronized_score = _publish(db, client, score, submission, snapshot, experiments)
        if synchronized_score:
            published.add(identifier)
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
                   EvaluationSubmission.review_revision)
            .join(EvaluationPlan)
            .join(SubmissionArtifact, SubmissionArtifact.submission_id == EvaluationSubmission.id)
            .where(public, EvaluationSubmission.evaluation_id.is_(None),
                   EvaluationSubmission.review_status == "verified",
                   EvaluationSubmission.trust_level == "server_verified",
                   EvaluationSubmission.reviewed_set_id.is_not(None))
        ).all()
        for submission_id, assessment_id, revision in approved:
            enqueue_publication(db, "client_trace", submission_id, assessment_id, revision=revision)


def run_publication_once(client, *, session_factory=SessionLocal):
    """Claim one durable publication; recheck permission before exporting evidence."""
    from .submission_tracing import publish_submission_traces

    with session_factory() as db:
        job = claim(db, PUBLICATION_JOBS, lease_seconds=300)
    if job is None:
        return False
    try:
        result = {"export_status": "skipped"}
        with session_factory.begin() as db:
            submission = db.get(EvaluationSubmission, job.resource_id)
            score = db.get(AssessmentSet, job.payload["assessment_set_id"])
            if submission is None or score is None or score.submission_id != submission.id:
                raise ValueError("publication references unavailable evidence")
            snapshot = db.get(EvaluationPlan, submission.plan_id).snapshot
            public = snapshot["visibility"] == "public"
            if public and job.kind == "score_export":
                target = _publish(db, client, score, submission, snapshot, {})
                if not target:
                    raise RuntimeError("MLflow score experiment unavailable")
                result = {"export_status": "exported", "mlflow_run_id": target}
        if public and job.kind == "client_trace":
            published = publish_submission_traces(
                client, job.resource_id, session_factory=session_factory,
                expected_assessment_id=job.payload["assessment_set_id"],
                expected_revision=job.payload["review_revision"],
            )
            if published is not None:
                result = {"export_status": "exported", "mlflow_run_id": published["run_id"],
                          "observed_trials": published["client_trace_observed_trials"]}
        with session_factory.begin() as db:
            if finish(db, job):
                row = db.get(EvaluationJob, job.id)
                row.payload = {key: value for key, value in {**job.payload, **result}.items()
                               if key != "last_error"}
    except Exception as error:
        log.warning("Publication %s deferred (%s)", job.id, type(error).__name__)
        with session_factory.begin() as db:
            defer_publication(db, job, type(error).__name__)
    return True


def synchronize_scores(client, published, published_traces):
    from .submission_tracing import publish_approved_client_traces

    count = publish_scores(client, published)
    if count:
        log.info("Synchronized %d public assessment revisions to MLflow", count)
    trace_count = publish_approved_client_traces(client, published_traces)
    if trace_count:
        log.info("Imported %d approved client traces to MLflow", trace_count)


def main():
    from mlflow import MlflowClient
    from .submission_tracing import publish_submission_traces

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
            print(json.dumps(publish_submission_traces(client, args.export_traces)))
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
