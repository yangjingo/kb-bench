"""Validate the documented list responses against the unmodified HTTP projections."""

import json
import os
from functools import lru_cache

from jsonschema import Draft202012Validator
from sqlalchemy import event

from app.export_openapi import contract
from app.models import (
    AssessmentSet, DatasetVersion, EvaluationJob, EvaluationPlan, EvaluationSubmission, SubmissionArtifact,
)
from tests.test_evaluation_api import evaluation_store


@lru_cache
def _validator(name):
    spec = contract()
    operation = spec["paths"][f"/api/v2/{name}"]["get"]
    assert operation["operationId"] == f"list_{name}"
    schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
    assert "$ref" in schema
    # Fail on new undocumented top-level fields, but retain extensible nested scoring metrics.
    models = spec["components"]["schemas"]
    page = models[schema["$ref"].split("/")[-1]]
    models[page["properties"]["items"]["items"]["$ref"].split("/")[-1]]["additionalProperties"] = False
    return Draft202012Validator({**schema, "components": spec["components"]})


def _page(client, name, headers=None, **params):
    response = client.get(f"/api/v2/{name}", headers=headers, params=params)
    assert response.status_code == 200, response.text
    if name == "submissions" or params.get("owned"):
        assert response.headers["cache-control"] == "private, no-store"
    result = response.json()
    assert set(result) == {"items", "next_cursor"}
    _validator(name).validate(result)
    return result


def test_catalog_preserves_sparse_metadata_and_scopes(evaluation_store):
    client, owner, sessions = evaluation_store
    with sessions.begin() as db:
        for key, visibility, status in (("a", "hidden", "draft"), ("b", "public", "frozen"),
                                        ("c", "hidden", "retired")):
            manifest = {"task_count": 2, "manifest_digest": "d" * 64} if status != "draft" else None
            if key == "b":
                manifest.update(submission_kind="artifact", attribution={
                    "credit": "X", "source_url": "https://example.org/source", "license": "MIT",
                    "license_url": "https://example.org/license", "changes": "adapted",
                })
            db.add(DatasetVersion(id=f"{key}@1", track=key, version="1", tenant="a",
                                  visibility=visibility, status=status, manifest=manifest, source_revision="test"))
    listed = _page(client, "datasets")
    artifact, demo = listed["items"]
    assert artifact["submission_kind"] == "artifact" and artifact["attribution"]["credit"] == "X"
    assert artifact["profiles"] == [{"profile": "full", "modes": ["external"]}]
    assert demo["builtin"] and demo["file_sha256"] and "submission_kind" not in demo
    assert client.get("/api/v2/datasets?owned=true").status_code == 401
    first = _page(client, "datasets", owner, owned=True, limit=1)
    assert first == {"items": [{"dataset_id": "a@1", "track": "a", "version": "1", "status": "draft",
                               "visibility": "hidden", "profiles": [], "task_count": 0}], "next_cursor": "a@1"}
    assert "task_count" not in _page(client, "datasets", owner, status="draft")["items"][0]
    rest = _page(client, "datasets", owner, owned=True, cursor=first["next_cursor"])
    assert rest["next_cursor"] is None and [row["dataset_id"] for row in rest["items"]] == ["b@1", "c@1"]


def test_review_preserves_nulls_error_fields_summary_and_artifact_permissions(evaluation_store, monkeypatch):
    client, owner, sessions = evaluation_store
    tokens = json.loads(os.environ["KB_EVAL_TOKENS"])
    tokens["review"] = {"tenant": "a", "actor": "admin", "scopes": ["submission:review", "eval:read"]}
    monkeypatch.setenv("KB_EVAL_TOKENS", json.dumps(tokens))
    reviewer = {"Authorization": "Bearer review"}
    summary = {"total": 1, "passed": 0, "overall": 0, "complete": True,
               "coverage": {"submitted": 1, "expected": 1, "rate": 1},
               "citation": {"hits": 0, "observed": 0, "expected": 1, "rate": None},
               "by_format": {"numeric": {"total": 1, "passed": 0}}, "total_duration_ms": None}
    with sessions.begin() as db:
        for visibility in ("public", "hidden"):
            db.add(EvaluationPlan(id=visibility, request_digest="d" * 64, snapshot={
                "dataset": "a@1", "visibility": visibility,
                "agent_config": {"model": {"name": "M"}, "harness": {"name": "H"}},
            }))
        db.flush()
        for key, status in (("a", "pending"), ("b", "failed"), ("c", "scored"), ("d", "scored")):
            db.add(EvaluationSubmission(id=key, plan_id="hidden" if key == "d" else "public",
                                        tenant="a", actor="owner", source="external",
                                        trust_level="server_verified", scoring_status=status))
        db.flush()
        db.add(EvaluationJob(id="job", kind="score", resource_id="b", status="failed", payload={
            "task_id": "t", "repeat_index": 0, "judge_error": "request_failed", "private": True,
        }))
        for key in ("c", "d"):
            db.add(SubmissionArtifact(submission_id=key, tenant="a", sha256="a" * 64, size=25, manifest={}))
            db.add(AssessmentSet(id=f"set_{key}", submission_id=key, rules_digest="r", verifier_digest="v",
                                 summary=summary if key == "c" else {k: v for k, v in summary.items() if k != "coverage"}))

    first = _page(client, "submissions", owner, limit=2)
    pending, failed = first["items"]
    assert first["next_cursor"] == "b"
    assert pending["summary"] is pending["assessment_set_id"] is pending["verifier_version"] is None
    assert "judge_error" not in pending and "repeat_index" not in pending and not pending["artifact_available"]
    assert failed["judge_error"] == "request_failed" and failed["repeat_index"] == 0 and "private" not in failed
    loaded = []

    def observe(target, _context):
        loaded.append(type(target).__name__)

    for model in (EvaluationSubmission, AssessmentSet):
        event.listen(model, "load", observe)
    try:
        public, hidden = _page(client, "submissions", owner, cursor=first["next_cursor"])["items"]
        detail = client.get("/api/v2/submissions/c", headers=owner)
    finally:
        for model in (EvaluationSubmission, AssessmentSet):
            event.remove(model, "load", observe)
    assert not loaded
    assert detail.status_code == 200
    assert detail.json()["summary"] == summary and detail.json()["assessment_set_id"] == "set_c"
    assert "artifact_id" not in detail.json() and "manifest" not in detail.json()
    assert public["artifact_available"] and public["summary"] == summary
    assert not hidden["artifact_available"] and "coverage" not in hidden["summary"]
    assert _page(client, "submissions", reviewer, cursor="b")["items"] == [{**public, "artifact_available": False}]
    assert client.get("/api/v2/submissions/c/artifact", headers=reviewer).status_code == 403
    assert client.get("/api/v2/submissions", headers={"Authorization": "Bearer reader-test"}).status_code == 403
    assert client.get("/api/v2/submissions?limit=0", headers=owner).json()["error"]["code"] == "INVALID_REQUEST"
