"""Historical MLflow review feedback must not block or overwrite later reviews."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.evaluation_queue import claim, finish
from app.evaluation_tracing import _queue_cleanup, export_feedback, schedule_review_feedback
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
        assert row.status == ("running" if change == "expired" else "completed")


@pytest.fixture
def remote(monkeypatch):
    import mlflow

    assessments = []
    monkeypatch.setenv("KB_EVAL_MLFLOW_TRACKING_URI", "http://tracking.invalid")
    monkeypatch.setattr(mlflow, "set_tracking_uri", lambda uri: None)
    trace = SimpleNamespace(info=SimpleNamespace(assessments=assessments))
    monkeypatch.setattr(mlflow, "MlflowClient", lambda **kw: SimpleNamespace(get_trace=lambda *a, **k: trace))

    return mlflow, assessments


def test_lost_feedback_response_reconciles_review_version(feedback, remote, monkeypatch):
    sessions, job = feedback
    mlflow, assessments = remote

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


@pytest.mark.parametrize("late", ["success", "lost", "takeover", "crash"])
def test_late_approval_after_rejection_retracts_only_its_own_version(feedback, remote, monkeypatch, late):
    sessions, job = feedback
    mlflow, assessments = remote

    def log_late(**kwargs):
        # rev2 rejects and completes its remote cleanup while rev1 is still in flight.
        with sessions.begin() as db:
            row = db.get(EvaluationSubmission, "s")
            row.review_revision, row.review_status = 2, "rejected"
            schedule_review_feedback(db, row, db.get(AssessmentSet, "v1"), 2, "reject")
        with sessions() as db:
            export_feedback(sessions, claim(db, ("feedback",)))
        if late == "takeover":
            with sessions.begin() as db:
                db.get(EvaluationJob, job.id).lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)
            with sessions() as db:
                export_feedback(sessions, claim(db, ("feedback",)))
        assessments.append(SimpleNamespace(**kwargs, assessment_id="late"))
        if late == "lost":
            raise TimeoutError
        if late == "crash":
            raise SystemExit
        return assessments[-1]

    attempts = []

    def delete(trace_id, identifier):
        attempts.append((trace_id, identifier))
        if len(attempts) == 1:
            raise TimeoutError
        assessments[:] = [a for a in assessments if a.assessment_id != identifier]

    monkeypatch.setattr(mlflow, "log_feedback", log_late)
    monkeypatch.setattr(mlflow, "delete_assessment", delete)
    if late == "crash":
        with pytest.raises(SystemExit):
            export_feedback(sessions, job)
        with sessions.begin() as db:
            db.get(EvaluationJob, job.id).lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)
    else:
        export_feedback(sessions, job)
        with sessions.begin() as db:
            _queue_cleanup(db, job, "trace")  # Duplicate notification for the same attempt.
    assert [a.assessment_id for a in assessments] == ["late"]
    # A newer approval and foreign records on this Trace must survive cleanup.
    for key, value in [("review_revision", "3"), ("submission_id", "other"), ("assessment_set_id", "v2")]:
        assessments.insert(0, SimpleNamespace(name="kb_bench_approved_score", assessment_id=key,
                                             metadata={**assessments[-1].metadata, key: value}))
    with sessions() as db:
        cleanup = claim(db, ("feedback",))
    export_feedback(sessions, cleanup)
    with sessions.begin() as db:
        row = db.get(EvaluationJob, cleanup.id)
        assert row.payload["export_status"] == "feedback_failed"
        row.lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)
    with sessions() as db:
        export_feedback(sessions, claim(db, ("feedback",)))
        assert claim(db, ("feedback",)) is None
        assert db.get(EvaluationJob, cleanup.id).status == "completed"
    assert attempts == [("trace", "late")] * 2
    assert {a.assessment_id for a in assessments} == {"review_revision", "submission_id", "assessment_set_id"}
