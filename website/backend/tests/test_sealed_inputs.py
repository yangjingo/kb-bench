"""B6: check access before validation and revalidate the sealed object at each boundary."""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import event

from app import evaluation_service as service
from app.evaluation_api import _load_bundle
from app.evaluation_auth import Principal
from app.evaluation_worker import run_once
from app.evidence_store import managed_bundle, object_path, seal_object
from app.models import (
    Evaluation, EvaluationJob, EvaluationPlan, EvaluationSubmission, EvaluationTrial, EvidenceUpload, SubmissionArtifact,
)
from app.submission_tracing import publish_submission_traces
from tests.test_evaluation_api import _plan, _publish, _task, _upload, evaluation_store, offline_gateway

EXPIRED = "2000-01-01T00:00:00+00:00"
OWNER = Principal("a", "owner", frozenset({"*"}))
ROW = {"task_id": "t-1", "repeat_index": 1, "status": "completed", "output": {"answer": "incorrect"}}


@pytest.fixture
def uploaded(evaluation_store):
    client, auth, sessions = evaluation_store
    _publish(client, auth, "sealed", [_task(1)])
    plan = _plan(client, auth, "sealed@fixture")
    return service.BundleReference(**_upload(client, auth, plan, [ROW]))


def test_new_session_reads_plan_and_slot_once(evaluation_store, uploaded):
    _, _, sessions = evaluation_store
    sql = []
    event.listen(sessions.kw["bind"], "before_cursor_execute", lambda _, __, stmt, *args: sql.append(stmt))
    with sessions() as db:
        upload, snapshot = _load_bundle(db, uploaded, OWNER)
        assert upload.archive and snapshot["plan_id"] == uploaded.plan_id
    assert len(sql) == 2 and all(query.startswith("SELECT") for query in sql)


def test_ownership_precedes_reference_then_slot_and_plan_expiry(evaluation_store, uploaded):
    _, _, sessions = evaluation_store
    with sessions() as db:
        plan = db.get(EvaluationPlan, uploaded.plan_id)
        slot = db.get(EvidenceUpload, uploaded.upload_id)
        original = slot.request_data
        plan.snapshot = {**plan.snapshot, "expires_at": EXPIRED}

        def check(status, code, principal=OWNER, ref=uploaded):
            with pytest.raises(HTTPException) as exc:
                _load_bundle(db, ref, principal)
            assert (exc.value.status_code, exc.value.detail["code"]) == (status, code)

        check(404, "PLAN_NOT_FOUND", Principal("b", "owner", OWNER.scopes))
        check(404, "PLAN_NOT_FOUND", Principal("a", "other", OWNER.scopes))
        invalid = uploaded.model_copy(update={"manifest_digest": "0" * 64})
        for foreign in ({"tenant": "b"}, {"actor": "other"}):
            slot.request_data = {**original, **foreign}
            check(404, "BUNDLE_NOT_FOUND", ref=invalid)
        slot.request_data = {**original, "expires_at": EXPIRED}
        check(409, "BUNDLE_REFERENCE_MISMATCH", ref=invalid)
        check(409, "UPLOAD_EXPIRED")
        slot.request_data = original
        check(409, "PLAN_EXPIRED")
        plan.snapshot = {**plan.snapshot, "retrieval_binding": True}
        check(409, "RETRIEVAL_REMOVED")


def test_accepted_upload_can_replay_after_expiry_but_cannot_bypass_auth(evaluation_store, uploaded):
    client, auth, sessions = evaluation_store
    path = "/api/v2/submissions"
    first = client.post(path, headers=auth, json=uploaded.model_dump())
    assert first.status_code == 202
    with sessions.begin() as db:
        plan = db.get(EvaluationPlan, uploaded.plan_id)
        slot = db.get(EvidenceUpload, uploaded.upload_id)
        plan.snapshot = {**plan.snapshot, "expires_at": EXPIRED}
        slot.request_data = {**slot.request_data, "expires_at": EXPIRED}
        assert slot.archive is None
    retry = client.post(path, headers=auth, json=uploaded.model_dump())
    assert retry.status_code == 202 and retry.json() == first.json()
    foreign = client.post(path, headers={"Authorization": "Bearer other-tenant"}, json=uploaded.model_dump())
    assert foreign.status_code == 404
    with sessions.begin() as db:
        assert db.query(EvaluationSubmission).count() == 1
        assert db.query(EvaluationJob).filter_by(kind="score_artifact").count() == 1
        db.get(SubmissionArtifact, first.json()["submission_id"]).tenant = "b"
    validated = client.post(path + "/validate", headers=auth, json=uploaded.model_dump())
    assert validated.status_code == 404 and validated.json()["error"]["code"] == "BUNDLE_NOT_FOUND"


def test_legacy_upload_and_trial_fallback(evaluation_store, uploaded):
    _, _, sessions = evaluation_store
    with sessions() as db:
        sub = EvaluationSubmission(id="old", plan_id=uploaded.plan_id, upload_id=uploaded.upload_id,
                                   tenant="a", actor="owner", source="artifact", trust_level="server_verified")
        assert service.scoring_inputs(db, sub)[2] == {("t-1", 1): ROW}
        sub.upload_id, sub.evaluation_id = None, "legacy"
        db.add(Evaluation(id="legacy", plan_id=uploaded.plan_id, tenant="a", actor="owner", status="completed"))
        db.add(EvaluationTrial(id="trial", evaluation_id="legacy", task_id="t-1", repeat_index=1, outcome=ROW))
        assert service.scoring_inputs(db, sub)[2] == {("t-1", 1): ROW}


def test_each_reader_uses_its_own_uncompressed_limit(evaluation_store, uploaded, monkeypatch):
    client, auth, sessions = evaluation_store
    assert (service.MAX_UPLOAD, service.MAX_MANAGED_BUNDLE) == (2 * 1024**2, 32 * 1024**2)
    submitted = client.post("/api/v2/submissions", headers=auth, json=uploaded.model_dump())
    path = submitted.headers["Location"]
    assert run_once("score", session_factory=sessions)
    score_id = client.get(path, headers=auth).json()["assessment_set_id"]
    assert client.post(path + "/review", headers=auth, json={
        "decision": "verify", "reason": "test", "assessment_set_id": score_id, "review_revision": 0,
    }).status_code == 200
    sub_id = submitted.json()["submission_id"]
    with sessions.begin() as db:
        plan = db.get(EvaluationPlan, uploaded.plan_id).snapshot
        # A small ZIP whose expanded contents exceed the external limit but fit the historical limit.
        archive, manifest = managed_bundle(plan, [ROW], [{"detail": "x" * (2 * 1024 * 1024)}])
        record = db.get(SubmissionArtifact, sub_id)
        record.sha256, record.size, record.manifest = seal_object("a", archive), len(archive), manifest
        stored = object_path("a", record.sha256)
    with sessions() as db:
        sub = db.get(EvaluationSubmission, sub_id)
        with pytest.raises(HTTPException) as exc:
            service.scoring_inputs(db, sub)
        assert exc.value.detail["code"] == "INVALID_BUNDLE"
        sub.source = "managed"
        assert service.scoring_inputs(db, sub)[2] == {("t-1", 1): ROW}

    opens = []
    original = service.ZipFile

    def counted(*args, **kwargs):
        opens.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(service, "ZipFile", counted)
    monkeypatch.setattr("mlflow.set_tracking_uri", lambda *_: None)
    with pytest.raises(ValueError, match="Unable to validate") as exc:
        publish_submission_traces(SimpleNamespace(tracking_uri="unused"), sub_id, session_factory=sessions)
    assert exc.value.__cause__.detail["code"] == "INVALID_BUNDLE"
    assert len(opens) == 1

    def answers():
        return client.get(path + "/assessments", params={"show_answers": True, "assessment_set_id": score_id}, headers=auth)

    assert answers().json()["items"][0]["model_answer"] == "incorrect"
    assert len(opens) == 2
    stored.write_bytes(b"corrupted")
    assert answers().status_code == 503
    stored.unlink()
    assert answers().status_code == 503
    with sessions.begin() as db:
        db.get(SubmissionArtifact, sub_id).tenant = "b"
    assert answers().status_code == 404
