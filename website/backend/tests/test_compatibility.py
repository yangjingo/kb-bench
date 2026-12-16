"""Exercise less frequent API operations and request boundaries on an empty, isolated site."""

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.auth import set_admin_password
from app.db import Base, get_db
from app.evaluation_auth import Principal, authenticate
from app.main import app
from app.models import EvaluationPlan, RegisteredAgentConfig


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


def test_v1_health_admin_export_and_reject(site, monkeypatch):
    client, _ = site
    token = {"X-API-Token": "fixture"}
    assert client.get("/api/v1/healthz").json() == {"ok": True}
    question = {"id": "case", "q": "Q", "ref": "private", "evidence_text": "private"}
    bulk = "/api/v1/questions/bulk"
    assert client.post(bulk, json={"questions": [question]}).status_code == 401
    for mode in ("replace", "merge"):
        question["q"] = mode
        assert client.post(bulk, headers=token, json={"mode": mode, "questions": [question]}).json() == {
            "ok": True, "mode": mode, "imported": 1, "bank_size": 1,
        }
    assert client.get("/api/v1/playground/bank").json() == {
        "count": 1, "items": [{"id": "case", "level": "L1", "type": "fact", "domain": "", "q": "merge"}],
    }
    body = {"model": "mock", "harness": "fixture", "results": [{"id": "case", "pass": True}]}
    submission = client.post("/api/v1/submissions", headers=token, json=body)
    assert submission.status_code == 201, submission.text
    key = submission.json()["id"]
    reject = f"/api/v1/admin/submissions/{key}/reject"
    assert client.post(reject, headers=token).status_code == 401
    assert client.get("/api/v1/mlflow/runs").status_code == 401
    assert client.post("/api/auth/login", json={"username": "admin", "password": "fixture-admin-password"}).is_success
    monkeypatch.setattr("app.api.mf.list_runs", lambda limit: [{"sample": limit}])
    assert client.get("/api/v1/mlflow/runs?limit=3").json()["runs"] == [{"sample": 3}]
    assert client.post(reject).json() == {"ok": True, "id": key, "status": "rejected"}
    assert not client.get("/api/v1/leaderboard").json()["entries"]
    history = client.get("/api/v1/admin/submissions?status=rejected").json()
    assert history["count"] == len(history["items"]) == 1
    assert history["items"][0]["id"] == key and not history["items"][0]["verified"]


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
