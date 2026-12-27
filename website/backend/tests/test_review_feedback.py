"""Historical MLflow review feedback must not block or overwrite later reviews."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.evaluation_queue import claim, finish
from app.evaluation_tracing import export_feedback, schedule_review_feedback
from app.models import (
    Assessment, AssessmentSet, Evaluation, EvaluationJob, EvaluationPlan, EvaluationSubmission,
    EvaluationTrial, TraceRef,
)
from tests.test_evaluation_api import evaluation_store, offline_gateway

assert offline_gateway


@pytest.fixture
def feedback(evaluation_store):
    _, _, sessions = evaluation_store
    with sessions.begin() as db:
        assert db.connection().exec_driver_sql("PRAGMA journal_mode=WAL").scalar() == "wal"
        submission = EvaluationSubmission(id="s", plan_id="p", tenant="t", actor="a", evaluation_id="e",
                                          source="managed", trust_level="server_verified", review_revision=1,
                                          review_status="verified", reviewed_set_id="v1")
        score = AssessmentSet(id="v1", submission_id="s", verifier_digest="v", rules_digest="r", summary={})
        db.add_all([submission, score, EvaluationPlan(id="p", snapshot={}, request_digest="d"),
                    Evaluation(id="e", plan_id="p", tenant="t", actor="a", status="completed"),
                    EvaluationTrial(id="trial", evaluation_id="e", task_id="question", repeat_index=1),
                    TraceRef(id="ref", source="managed", trial_id="trial", attempt=1,
                             artifact_digest="d", target_trace="trace"),
                    Assessment(assessment_set_id="v1", task_id="question", repeat_index=1,
                               outcome={"pass": True, "score": 1, "reason_code": "ok"})])
        db.flush()
        schedule_review_feedback(db, submission, score, 1, "verify")
    with sessions() as db:
        return sessions, claim(db, ("feedback",))


@pytest.mark.parametrize("failure", [False, True])
@pytest.mark.parametrize("change", ["review", "score", "takeover", "expired"])
def test_late_feedback_cannot_overwrite_concurrent_writer(feedback, change, failure):
    sessions, job = feedback
    committed = []
    with sessions.begin() as other:
        # Hold a separate connection across the call, even when the exporter releases its own.
        other.connection().exec_driver_sql("PRAGMA busy_timeout=250")

        def deliver(data):
            if change == "review":
                row = other.get(EvaluationSubmission, "s")
                row.review_revision, row.review_status = 2, "rejected"
            elif change == "score":
                other.get(EvaluationSubmission, "s").reviewed_set_id = "v2"
            else:
                other.get(EvaluationJob, job.id).lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)
            other.commit()
            if change == "takeover":
                with sessions() as db:
                    owner = claim(db, ("feedback",))
                    assert finish(db, owner, payload={"winner": True})
                    db.commit()
            committed.append(True)
            if failure:
                raise TimeoutError("lost response")
            return "late"

        export_feedback(sessions, job, deliver)
    assert committed
    with sessions() as db:
        row = db.get(EvaluationJob, job.id)
        assert row.payload == ({"winner": True} if change == "takeover" else job.payload)
        assert row.status == ("completed" if change == "takeover" else "running")


def test_lost_feedback_response_reconciles_review_version(feedback, monkeypatch):
    import mlflow

    sessions, job = feedback
    assessments = []
    monkeypatch.setenv("KB_EVAL_MLFLOW_TRACKING_URI", "http://tracking.invalid")
    monkeypatch.setattr(mlflow, "set_tracking_uri", lambda uri: None)
    trace = SimpleNamespace(info=SimpleNamespace(assessments=assessments))
    monkeypatch.setattr(mlflow, "MlflowClient", lambda **kw: SimpleNamespace(get_trace=lambda *a, **k: trace))

    def lost_response(**kwargs):
        assessments.append(SimpleNamespace(**kwargs, assessment_id="saved"))
        raise TimeoutError("recorded but no response")

    monkeypatch.setattr(mlflow, "log_feedback", lost_response)
    export_feedback(sessions, job)
    with sessions.begin() as db:
        row = db.get(EvaluationJob, job.id)
        assert row.payload["export_status"] == "feedback_failed"
        row.lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)
    with sessions() as db:
        retry = claim(db, ("feedback",))
    export_feedback(sessions, retry)
    with sessions() as db:
        row = db.get(EvaluationJob, job.id)
        assert row.status == "completed" and row.payload["mlflow_assessment_id"] == "saved"
    assert len(assessments) == 1
