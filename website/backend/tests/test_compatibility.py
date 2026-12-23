"""Exercise less frequent API operations and request boundaries on an empty, isolated site."""

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.auth import set_admin_password
from app.db import Base, get_db
from app.evaluation_auth import Principal, authenticate
from app.evaluation_queue import check_external_cutover, enqueue
from app.main import app
from app.models import EvaluationPlan, EvaluationSubmission, RegisteredAgentConfig, Submission


@pytest.fixture
def site(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'empty.db').as_posix()}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    with sessions.begin() as db:
        set_admin_password(db, "admin", "local", "fixture-admin-password")

    def test_db():
        with sessions() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, test_db)
    monkeypatch.setenv("KB_API_TOKEN", "fixture")
    monkeypatch.setattr("app.api._cache", {})
    client = TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"})
    try:
        yield client, sessions
    finally:
        client.close()
        engine.dispose()


def test_v1_history_is_read_only_and_admin_export_still_works(site, monkeypatch):
    client, sessions = site
    with sessions.begin() as db:
        for status in ("pending", "verified", "rejected"):
            db.add(Submission(id=status, model="fixture", harness="external", overall=0.75,
                              verified=status == "verified", status=status))
    assert client.get("/api/v1/healthz").json() == {"ok": True}
    assert client.get("/api/v1/admin/submissions").status_code == 401
    assert client.get("/api/v1/mlflow/runs").status_code == 401
    assert client.post("/api/auth/login", json={"username": "admin", "password": "fixture-admin-password"}).is_success
    monkeypatch.setattr("app.api.mf.list_runs", lambda limit: [{"sample": limit}])
    assert client.get("/api/v1/mlflow/runs?limit=3").json()["runs"] == [{"sample": 3}]
    for decision in ("verify", "reject"):
        assert client.post(f"/api/v1/admin/submissions/pending/{decision}").status_code in {404, 405}
    assert client.delete("/api/v1/submissions/verified").status_code in {404, 405}
    history = client.get("/api/v1/admin/submissions?status=all").json()["items"]
    assert {r["id"]: r["status"] for r in history} == {s: s for s in ("pending", "verified", "rejected")}
    entries = client.get("/api/v1/leaderboard").json()["entries"]
    assert [(r["id"], r["overall"]) for r in entries] == [("verified", 0.75)]


def test_agent_config_read_requires_an_accessible_plan(site, monkeypatch):
    client, sessions = site
    with sessions.begin() as db:
        db.add(RegisteredAgentConfig(id="config", content={"label": "public-fields-only"}))
        for key, tenant, actor, visibility in (("first", "b", "bob", "public"), ("hidden", "a", "alice", "hidden")):
            db.add(EvaluationPlan(id=key, request_digest="d" * 64, snapshot={
                "agent_config_id": "config", "actor": actor, "tenant": tenant, "visibility": visibility,
            }))
    path = "/api/v2/agent-configs/config"
    assert client.get(path).status_code == 401

    def get(tenant, actor, *scopes):
        identity = Principal(tenant, actor, frozenset({"eval:read", *scopes}))
        monkeypatch.setitem(app.dependency_overrides, authenticate, lambda: identity)
        return client.get(path)

    assert get("a", "alice").status_code == 404
    assert get("a", "bob", "dataset:read").status_code == 404
    assert get("b", "alice").status_code == 404
    assert get("b", "bob").json() == {"agent_config_id": "config", "agent_config": {"label": "public-fields-only"}}
    assert get("a", "alice", "dataset:read").status_code == 200
    assert get("a", "reviewer", "submission:review", "dataset:read").status_code == 200


@pytest.mark.parametrize("kind,status", [("execute_bound", "running"), ("execute_certified", "queued"),
                                         ("execute_retrieval", "queued")])
def test_external_cutover_requires_drained_execution_queue(site, kind, status):
    _, sessions = site
    with sessions.begin() as db:
        enqueue(db, "score", "scoring")
        enqueue(db, "export", "exporting")
        job = enqueue(db, kind, "old")
        job.status = status
        db.flush()
        with pytest.raises(RuntimeError, match="执行作业"):
            check_external_cutover(db)
        job.status = "completed"
        db.flush()
        check_external_cutover(db)


def test_external_cutover_ignores_v2_projections(site):
    _, sessions = site
    with sessions.begin() as db:
        db.add(Submission(id="row", model="m", harness="h", status="pending"))
        db.flush()
        with pytest.raises(RuntimeError, match="v1"):
            check_external_cutover(db)
        db.add(EvaluationPlan(id="p", request_digest="a" * 64, snapshot={}))
        db.flush()
        db.add(EvaluationSubmission(id="row", plan_id="p", tenant="local", actor="a",
                                    source="external", trust_level="external"))
        db.flush()
        check_external_cutover(db)
