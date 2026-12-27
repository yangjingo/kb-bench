import json
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.auth import ADMIN_COOKIE, set_admin_password
from app.dataset_service import DEMO, register_demo_dataset, trusted_bank
from app.db import Base, get_db
from app.main import app
from app.models import AssessmentSet, DatasetTask, DatasetVersion, EvaluationPlan, EvaluationSubmission, ManagedEvaluationToken
from app.verify_lm import active_config


ORIGIN = "https://kb.test"
HEADERS = {"Origin": ORIGIN}
PASSWORD = "fixture-password-only"


@pytest.fixture
def auth_store(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'auth.db').as_posix()}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)

    def override():
        with sessions() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, override)
    monkeypatch.delenv("KB_ADMIN_ORIGIN", raising=False)
    with sessions() as db:
        for tenant in ("alpha", "beta"):
            set_admin_password(db, tenant, tenant, PASSWORD)
    yield sessions
    engine.dispose()


def _login(client, username):
    return client.post("/api/auth/login", headers=HEADERS, json={"username": username, "password": PASSWORD})


def _issue(client):
    return client.post("/api/auth/tokens", headers=HEADERS, json={
        "name": "CI runner", "actor": "runner", "scopes": ["eval:read", "submission:write"], "expires_in_days": 30,
    })


def test_verify_lm_admin_can_check_and_reconfigure_without_exposing_key(auth_store, monkeypatch, caplog):
    with auth_store() as db:
        set_admin_password(db, "operator", "local", PASSWORD)
    for name in ("VERIFY_LM_BASE_URL", "VERIFY_LM_MODEL", "VERIFY_LM_API_KEY", "VERIFY_LM_AUTH_SCHEME", "KB_MODEL_DSV41"):
        monkeypatch.delenv(name, raising=False)

    path = "/api/auth/verify-lm"
    operator, other = [TestClient(app, base_url=ORIGIN) for _ in range(2)]
    assert operator.get(path).status_code == 401
    assert _login(other, "alpha").status_code == 200
    assert other.get(path).status_code == 403
    assert _login(operator, "operator").status_code == 200
    assert operator.get(path).json() == {"revision": 0, "base_url": "", "model": "", "auth_scheme": "Bearer",
                                         "has_api_key": False}

    draft = {"base_url": "https://judge.invalid/v1/", "model": "judge-a", "auth_scheme": "Bearer",
             "revision": 0, "api_key": "fixture-online-secret"}
    assert operator.put(path, headers={"Origin": "https://other.test"}, json=draft).status_code == 403

    calls = []

    def judge(config, task, answer, golden, rules):
        calls.append(config.api_key)
        assert config.model == "judge-a"
        return {"pass": "是 A" in answer}

    monkeypatch.setattr("app.verify_lm.judge", judge)
    with caplog.at_level("INFO", logger="uvicorn.error.verify_lm"):
        assert operator.post(path + "/check", headers=HEADERS, json=draft).json() == {"ok": True}
    assert calls == [draft["api_key"], draft["api_key"]]
    assert "Verify LM check sample 1/2 started" in caplog.text
    assert "Verify LM check sample 2/2 passed in" in caplog.text and draft["api_key"] not in caplog.text
    assert operator.get(path).json()["revision"] == 0

    saved = operator.put(path, headers=HEADERS, json=draft)
    assert saved.status_code == 200, saved.text
    assert saved.headers["Cache-Control"] == "private, no-store"
    assert saved.json() == {"revision": 1, "base_url": "https://judge.invalid/v1", "model": "judge-a",
                            "auth_scheme": "Bearer", "has_api_key": True}
    assert operator.put(path, headers=HEADERS, json=draft).status_code == 409
    changes = {**draft, "revision": 1, "model": "judge-b", "api_key": None}
    assert operator.put(path, headers=HEADERS, json={**changes, "base_url": "https://new.invalid"}).status_code == 422
    assert operator.put(path, headers=HEADERS, json=changes).json()["revision"] == 2

    with auth_store() as db:
        current = active_config(db)
        assert current.model == "judge-b" and current.api_key == draft["api_key"]


def test_verify_lm_reads_models_from_gateway_with_draft_or_saved_key(auth_store, monkeypatch):
    requests = []

    class Gateway(BaseHTTPRequestHandler):
        def do_GET(self):
            authorization = self.headers.get("Authorization")
            requests.append((self.path, authorization))
            if self.path == "/redirect/models":
                self.send_response(302)
                self.send_header("Location", "/unexpected")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"data": [{"id": "judge-b"}, {"id": "judge-a"}, {"id": "judge-a"},
                                                  {"id": "fixture-key"}, {"id": None}]}).encode("utf-8"))

    with auth_store() as db:
        set_admin_password(db, "operator", "local", PASSWORD)
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    monkeypatch.setenv("no_proxy", "")
    operator = TestClient(app, base_url=ORIGIN)
    path = "/api/auth/verify-lm"
    with ThreadingHTTPServer(("127.0.0.1", 0), Gateway) as gateway:
        thread = Thread(target=gateway.serve_forever, daemon=True)
        thread.start()
        try:
            base_url = f"http://127.0.0.1:{gateway.server_port}"
            draft = {"base_url": base_url + "/v1/", "api_key": "fixture-key", "auth_scheme": "Token", "revision": 0}
            assert operator.post(path + "/models", headers=HEADERS, json=draft).status_code == 401
            assert _login(operator, "operator").status_code == 200
            assert operator.post(path + "/models", headers={"Origin": "https://other.test"}, json=draft).status_code == 403
            assert operator.post(path + "/models", headers=HEADERS, json=draft).json() == {"items": ["judge-a", "judge-b"]}
            assert operator.get(path).json()["revision"] == 0
            selected = {**draft, "model": "judge-b"}
            assert operator.put(path, headers=HEADERS, json=selected).status_code == 200
            saved = {**draft, "api_key": None, "revision": 1}
            assert operator.post(path + "/models", headers=HEADERS, json=saved).json() == {"items": ["judge-a", "judge-b"]}
            moved = {**saved, "base_url": base_url + "/redirect"}
            assert operator.post(path + "/models", headers=HEADERS, json=moved).status_code == 422
            refused = operator.post(path + "/models", headers=HEADERS, json={**moved, "api_key": "fixture-key"})
            assert refused.status_code == 502 and "fixture-key" not in refused.text
            assert requests == [("/v1/models", "Token fixture-key")] * 2 + [("/redirect/models", "Token fixture-key")]
        finally:
            gateway.shutdown()
            thread.join()


def test_admin_session_gates_mlflow_and_pending(auth_store):
    client = TestClient(app, base_url=ORIGIN)
    assert client.get("/api/auth/session").json() == {"user": None}
    for path in ("/api/auth/mlflow", "/api/v1/mlflow/info", "/api/auth/tokens", "/api/v2/submissions"):
        assert client.get(path, follow_redirects=False).status_code == 401
    assert client.post("/api/auth/login", json={"username": "alpha", "password": PASSWORD}).status_code == 403

    login = _login(client, "alpha")
    assert login.status_code == 200 and login.headers["Cache-Control"] == "private, no-store"
    assert all(flag in login.headers["set-cookie"] for flag in ("HttpOnly", "Secure", "SameSite=strict"))
    assert client.get("/api/v2/submissions").status_code == 200
    assert client.get("/api/auth/mlflow", follow_redirects=False).status_code == 303
    assert client.get("/api/v1/mlflow/info").status_code == 200
    assert client.post("/api/auth/logout", headers={"Origin": "https://other.test"}).status_code == 403
    stolen = client.cookies[ADMIN_COOKIE]
    assert client.post("/api/auth/logout", headers=HEADERS).status_code == 200
    assert client.get("/api/auth/session").json() == {"user": None}
    other = TestClient(app, base_url=ORIGIN, cookies={ADMIN_COOKIE: stolen})
    assert other.get("/api/auth/tokens").status_code == 401


def test_admin_login_over_http_on_server_ip(auth_store):
    origin = "http://192.0.2.10:8000"
    client = TestClient(app, base_url=origin)
    credentials = {"username": "alpha", "password": PASSWORD}
    rejected = client.post("/api/auth/login", headers={"Origin": ORIGIN}, json=credentials)
    assert rejected.status_code == 403 and rejected.json()["error"]["code"] == "ORIGIN_REQUIRED"

    login = client.post("/api/auth/login", headers={"Origin": origin}, json=credentials)
    assert login.status_code == 200
    assert all(flag in login.headers["set-cookie"] for flag in ("HttpOnly", "SameSite=strict"))
    assert "Secure" not in login.headers["set-cookie"]
    assert client.get("/api/auth/session").json() == {"user": {"username": "alpha", "tenant": "alpha"}}
    assert client.post("/api/auth/logout", headers={"Origin": origin}).status_code == 200
    assert client.get("/api/auth/session").json() == {"user": None}


def test_admin_opens_only_own_submission_score_in_mlflow(auth_store, monkeypatch):
    with auth_store.begin() as db:
        db.add(EvaluationPlan(id="plan_fixture", request_digest="0" * 64, snapshot={"visibility": "public"}))
        db.flush()
        db.add(EvaluationSubmission(id="sub_fixture", plan_id="plan_fixture", tenant="alpha",
                                    actor="runner", source="external", trust_level="server_verified"))
        db.flush()
        db.add(AssessmentSet(id="asmt_fixture", submission_id="sub_fixture", verifier_digest="0" * 64,
                             rules_digest="0" * 64, summary={}))

    def find_run(_client, score, submission, snapshot):
        assert (score.id, submission.id, snapshot["visibility"]) == ("asmt_fixture", "sub_fixture", "public")
        return SimpleNamespace(experiment_id="5", run_id="fixture_run")

    monkeypatch.setenv("KB_EVAL_MLFLOW_UI_URL", "https://tracking.kb.test/mlflow/#/experiments")
    monkeypatch.setattr("app.mlflow_score_runs.find_score_run", find_run)
    admin = TestClient(app, base_url=ORIGIN)
    path = "/api/auth/mlflow?submission_id=sub_fixture"
    assert admin.get(path, follow_redirects=False).status_code == 401
    assert _login(admin, "alpha").status_code == 200
    response = admin.get(path, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "https://tracking.kb.test/mlflow/#/experiments/5/runs/fixture_run"
    other = TestClient(app, base_url=ORIGIN)
    assert _login(other, "beta").status_code == 200
    assert other.get(path, follow_redirects=False).status_code == 404


def test_scoped_token_is_one_time_and_can_be_revoked_or_expire(auth_store):
    admin = TestClient(app, base_url=ORIGIN)
    other = TestClient(app, base_url=ORIGIN)
    public = TestClient(app, base_url=ORIGIN)
    assert _login(admin, "alpha").status_code == _login(other, "beta").status_code == 200
    issued = _issue(admin)
    assert issued.status_code == 201, issued.text
    token = issued.json()
    assert issued.headers["Cache-Control"] == "private, no-store"
    headers = {"Authorization": "Bearer " + token["token"]}
    assert public.get("/api/v2/datasets", headers=headers).status_code == 200
    assert public.get("/api/v2/submissions", headers=headers).status_code == 403
    assert public.get("/api/v1/mlflow/info", headers=headers).status_code == 401
    items = admin.get("/api/auth/tokens").json()["items"]
    assert len(items) == 1 and set(items[0]) == set(token) - {"token"}
    assert other.get("/api/auth/tokens").json()["items"] == []
    path = f"/api/auth/tokens/{token['id']}"
    assert other.delete(path, headers=HEADERS).status_code == 404
    assert admin.delete(path, headers={"Origin": "https://other.test"}).status_code == 403
    assert admin.delete(path, headers=HEADERS).json()["revoked_at"]
    assert public.get("/api/v2/datasets", headers=headers).status_code == 401

    expiring = _issue(admin).json()
    with auth_store.begin() as db:
        entry = db.scalar(select(ManagedEvaluationToken).where(ManagedEvaluationToken.id == expiring["id"]))
        assert entry.digest != expiring["token"]
        entry.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    assert public.get("/api/v2/datasets", headers={"Authorization": "Bearer " + expiring["token"]}).status_code == 401


def test_admin_manages_own_dataset_versions_and_private_downloads(auth_store):
    admin, other, public = [TestClient(app, base_url=ORIGIN) for _ in range(3)]
    catalog = "/api/v2/datasets"
    owned = catalog + "?owned=true"
    assert public.get(owned).status_code == 401
    assert _login(admin, "alpha").status_code == _login(other, "beta").status_code == 200
    draft = {"track": "managed-fixture", "version": "2026.12", "source_revision": "fixture-source", "visibility": "public"}
    prefix = catalog + "/managed-fixture@2026.12"
    assert admin.post(catalog, headers={"Origin": "https://other.test"}, json=draft).status_code == 403
    assert admin.post(catalog, headers=HEADERS, json=draft).status_code == 201
    listing = admin.get(owned)
    assert listing.headers["Cache-Control"] == "private, no-store"
    assert listing.json()["items"][0]["task_count"] == 0
    assert other.get(owned).json()["items"] == []
    assert public.get(prefix).status_code == 404
    assert admin.get(prefix + "/overview").status_code == 404

    question = {"id": "fixture-001", "difficulty": "L1", "question_type": "short_answer",
                "question": "How many minutes are in an hour?", "golden": {"answer": "60"},
                "rules": {"kind": "exact_match"}}
    bulk = prefix + "/tasks/bulk"
    assert other.post(bulk, headers=HEADERS, json={"tasks": [question]}).status_code == 404
    for text in (question["question"], "How many minutes does a one-hour timer count?"):
        result = admin.post(bulk, headers=HEADERS, json={"tasks": [{**question, "question": text}]})
        assert result.status_code == 200 and result.json()["task_count"] == 1
    assert admin.get(owned).json()["items"][0]["task_count"] == 1
    assert admin.post(prefix + "/publish", headers=HEADERS).json()["status"] == "frozen"
    download = prefix + "/files/evalset.jsonl"
    original = public.get(download)
    assert original.status_code == 200 and b"one-hour timer" in original.content
    overview = public.get(prefix + "/overview").json()
    assert overview["distribution"] == [{"difficulty": "L1", "question_type": "short_answer", "count": 1}]
    assert overview["examples"][0]["question"] == "How many minutes does a one-hour timer count?"
    assert "golden" not in overview["examples"][0] and "rules" not in overview["examples"][0]
    assert admin.post(bulk, headers=HEADERS, json={"tasks": [question]}).status_code == 409

    hidden = {**draft, "version": "2027.01", "visibility": "hidden"}
    hidden_prefix = catalog + "/managed-fixture@2027.01"
    assert admin.post(catalog, headers=HEADERS, json=hidden).status_code == 201
    assert admin.post(hidden_prefix + "/tasks/bulk", headers=HEADERS,
                      json={"tasks": [{**question, "question": "Decode the private fixture key."}]}).status_code == 200
    assert admin.post(hidden_prefix + "/publish", headers=HEADERS).status_code == 200
    assert public.get(hidden_prefix).status_code == 404
    assert admin.get(hidden_prefix + "/files/evalset.jsonl").status_code == 404
    assert admin.get(hidden_prefix + "/overview").status_code == 404
    assert admin.post(prefix + "/retire", headers=HEADERS).json()["status"] == "retired"
    assert public.get(download).content == original.content


def test_local_admin_can_retire_registered_demo_without_changing_its_identity(auth_store, monkeypatch):
    public, local, other = [TestClient(app, base_url=ORIGIN) for _ in range(3)]
    catalog = "/api/v2/datasets"
    prefix = f"{catalog}/{DEMO}"
    download = prefix + "/files/evalset.jsonl"
    public_manifest = public.get(prefix + "/manifest").json()
    original = public.get(download)
    assert original.status_code == 200
    with auth_store() as db:
        set_admin_password(db, "operator", "local", PASSWORD)
        bank = trusted_bank(db, DEMO)
        register_demo_dataset(db)
        register_demo_dataset(db)
        assert list(trusted_bank(db, DEMO).items()) == list(bank.items())

    assert public.get(prefix + "/manifest").json() == public_manifest
    updated = public.get(download)
    assert updated.content == original.content and updated.headers["ETag"] == original.headers["ETag"]
    assert [item["dataset_id"] for item in public.get(catalog).json()["items"]].count(DEMO) == 1
    assert _login(local, "operator").status_code == _login(other, "alpha").status_code == 200
    [registered] = local.get(catalog + "?owned=true").json()["items"]
    assert registered["dataset_id"] == DEMO and registered["builtin"] and registered["status"] == "frozen"
    assert other.get(catalog + "?owned=true").json()["items"] == []
    retire = prefix + "/retire"
    assert public.post(retire, headers=HEADERS).status_code == 401
    assert other.post(retire, headers=HEADERS).status_code == 404
    assert local.post(retire, headers={"Origin": "https://other.test"}).status_code == 403
    for _ in range(2):
        retired = local.post(retire, headers=HEADERS)
        assert retired.status_code == 200, retired.text
        assert retired.json() == {**registered, "status": "retired", "profiles": []}
    with auth_store() as db:
        register_demo_dataset(db)
        assert db.get(DatasetVersion, DEMO).status == "retired"
        assert trusted_bank(db, DEMO) == bank

    overview = public.get(prefix + "/overview")
    assert overview.status_code == 200, overview.text
    assert overview.json()["dataset"]["status"] == "retired"
    assert sum(row["count"] for row in overview.json()["distribution"]) == len(bank) == 30
    assert public.get(prefix + "/manifest").json() == public_manifest
    assert public.get(download).content == original.content
    assert public.get(catalog + "?status=frozen&track=demo950").json()["items"] == []

    monkeypatch.setenv("KB_EVAL_TOKENS", json.dumps({
        "retirement-test": {"tenant": "local", "actor": "runner", "scopes": ["eval:run"]},
    }))
    plan = public.post("/api/v2/evaluations/plan", headers={"Authorization": "Bearer retirement-test"}, json={
        "dataset": DEMO, "profile": "smoke", "execution_mode": "external", "dry_run": True,
        "agent_config": {"schema_version": "agent_config/v2",
                         "model": {"name": "fixture", "provider": "test", "snapshot": "fixture"},
                         "harness": {"name": "fixture", "revision": "1", "adapter": "external"}},
    })
    assert plan.status_code == 409
    assert plan.json()["error"]["code"] == "DATASET_NOT_FROZEN"


def test_sync_on_disk_packages_uses_existing_registry_without_overwriting_versions(auth_store, tmp_path, monkeypatch):
    root = tmp_path / "datasets"
    monkeypatch.setenv("KB_DATASET_ROOT", str(root))
    with auth_store() as db:
        set_admin_password(db, "operator", "local", PASSWORD)
    admin, other, public = [TestClient(app, base_url=ORIGIN) for _ in range(3)]
    path = "/api/auth/datasets/sync"
    assert public.post(path, headers=HEADERS).status_code == 401
    assert _login(admin, "operator").status_code == _login(other, "alpha").status_code == 200
    assert other.post(path, headers=HEADERS).status_code == 403
    assert admin.post(path, headers={"Origin": "https://other.test"}).status_code == 403
    assert admin.post(path, headers=HEADERS).status_code == 409

    def package(folder, track, version="v1", answer="fixture-private-answer", **extra):
        question = {"id": "q1", "question": "What is the fixture label?", "difficulty": "L2",
                    "question_type": "short_answer", "format": "short_answer"}
        reference = {"id": "q1", "golden": {"answer": answer}, "rules": {"kind": "exact_match"}}
        files = {
            "public/evalset.jsonl": json.dumps(question) + "\n",
            "private/grading.jsonl": json.dumps(reference) + "\n",
            "public/instruction.md": "# Fixture instructions\n",
            "public/examples/results.jsonl": '{"task_id":"example","output":{"answer":"example"}}\n',
        }
        manifest = {"schema_version": "dataset_directory/v1", "track": track, "version": version,
                    "source_revision": "fixture", "task_count": 1, "files": [], **extra}
        for name, content in files.items():
            file = root / folder / name
            file.parent.mkdir(parents=True, exist_ok=True)
            raw = content.encode("utf-8")
            file.write_bytes(raw)
            manifest["files"].append({"path": name, "size": len(raw), "sha256": sha256(raw).hexdigest()})
        (root / folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    attribution = {
        "credit": "Dataset author", "source_url": "https://source.test/revision", "license": "CC BY 4.0",
        "license_url": "https://creativecommons.org/licenses/by/4.0/", "changes": "Choices relabeled.",
    }
    package("a-invalid", "invalid", regression_tasks=["missing"])
    package("old-snapshot", "dependent", knowledge_snapshot="b" * 64)
    package("knowledge", "fixture-sync", attribution=attribution)
    package("terminal2.0", "terminal-fixture", submission_kind="artifact")

    def sync():
        response = admin.post(path, headers=HEADERS)
        assert response.status_code == 200, response.text
        assert "fixture-private-answer" not in response.text
        return {item["directory"]: item for item in response.json()["items"]}

    result = sync()
    assert result["a-invalid"]["status"] == "error"
    assert result["old-snapshot"]["status"] == "error"
    assert "knowledge_snapshot" in result["old-snapshot"]["message"]
    assert result["knowledge"]["status"] == "imported"
    assert result["terminal2.0"]["status"] == "error"
    with auth_store() as db:
        assert db.get(DatasetVersion, "invalid@v1") is None
        assert db.get(DatasetVersion, "dependent@v1") is None
        assert db.get(DatasetTask, ("invalid@v1", "q1")) is None
        assert db.get(DatasetVersion, "terminal-fixture@v1") is None

    version = "/api/v2/datasets/fixture-sync@v1"
    overview = public.get(version + "/overview").json()
    assert overview["dataset"]["task_count"] == 1 and overview["dataset"]["status"] == "frozen"
    assert overview["dataset"]["attribution"] == attribution
    assert public.get(version + "/manifest").json()["manifest"]["attribution"] == attribution
    raw = public.get(version + "/files/evalset.jsonl").content
    assert b"fixture-private-answer" not in raw and b"golden" not in raw
    digest = public.get(version).json()["dataset_digest"]
    package("knowledge", "fixture-sync", attribution=attribution, knowledge_snapshot=None)
    assert sync()["knowledge"]["status"] == "unchanged"

    package("knowledge", "fixture-sync", answer="new-fixture-answer")
    assert sync()["knowledge"]["status"] == "error"
    assert public.get(version).json()["dataset_digest"] == digest
    package("knowledge", "fixture-sync", version="v2", answer="new-fixture-answer")
    questions = root / "knowledge/public/evalset.jsonl"
    original = questions.read_bytes()
    questions.write_bytes(original.replace(b"fixture label", b"fixture value"))
    assert "SHA-256" in sync()["knowledge"]["message"]
    assert public.get("/api/v2/datasets/fixture-sync@v2").status_code == 404
    questions.write_bytes(original)
    assert sync()["knowledge"]["status"] == "imported"
    assert public.get("/api/v2/datasets/fixture-sync@v2/overview").status_code == 200
    assert public.get(version + "/files/evalset.jsonl").content == raw


def test_cli_admin_initialization_accepts_a_short_password(auth_store):
    with auth_store() as db:
        set_admin_password(db, "short-pass", "alpha", "x")
    admin = TestClient(app, base_url=ORIGIN)
    assert admin.post("/api/auth/login", headers=HEADERS,
                      json={"username": "short-pass", "password": "x"}).status_code == 200


def test_password_change_checks_current_password_and_revokes_all_account_sessions(auth_store):
    admin, second, other = [TestClient(app, base_url=ORIGIN) for _ in range(3)]
    path = "/api/auth/password"
    new_password = "new-pass"
    body = {"current_password": PASSWORD, "new_password": new_password}
    assert admin.post(path, headers=HEADERS, json=body).status_code == 401
    assert _login(admin, "alpha").status_code == 200
    assert _login(second, "alpha").status_code == 200
    assert _login(other, "beta").status_code == 200
    assert admin.post(path, headers={"Origin": "https://other.test"}, json=body).status_code == 403
    assert admin.post(path, headers=HEADERS, json={**body, "new_password": ""}).status_code == 422
    assert admin.post(path, headers=HEADERS, json={**body, "new_password": PASSWORD}).json()["error"]["code"] == "PASSWORD_UNCHANGED"
    bad = admin.post(path, headers=HEADERS, json={**body, "current_password": "wrong"})
    assert bad.status_code == 403 and bad.json()["error"]["code"] == "INCORRECT_PASSWORD"
    assert admin.get("/api/auth/tokens").status_code == 200

    changed = admin.post(path, headers=HEADERS, json=body)
    assert changed.status_code == 200 and changed.json() == {"ok": True}
    assert "Max-Age=0" in changed.headers["set-cookie"]
    assert admin.get("/api/auth/tokens").status_code == 401
    assert second.get("/api/auth/tokens").status_code == 401
    assert other.get("/api/auth/tokens").status_code == 200
    assert _login(admin, "alpha").status_code == 401
    assert admin.post("/api/auth/login", headers=HEADERS,
                      json={"username": "alpha", "password": new_password}).status_code == 200
