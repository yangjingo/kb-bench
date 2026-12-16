"""KB-Bench API 接口测试：读契约 / 写链路 / 鉴权 / 聚合重算。

运行：cd web/backend && .venv/Scripts/python -m pytest tests -q
"""

import os
import sqlite3
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.auth import set_admin_password
from app.db import get_db
from app.main import app

client = TestClient(app)


@pytest.fixture(scope="module", autouse=True)
def _isolated_site(tmp_path_factory):
    database = tmp_path_factory.mktemp("site") / "seeded.db"
    url = f"sqlite:///{database.as_posix()}"
    backend = Path(__file__).resolve().parents[1]
    subprocess.run([sys.executable, "-m", "seed"], cwd=backend, check=True,
                   env={**os.environ, "KB_DB": str(database)}, capture_output=True)
    engine = create_engine(url)
    sessions = sessionmaker(bind=engine)
    with sessions() as db:
        set_admin_password(db, "admin", "local", "isolated-admin-password")

    def test_db():
        with sessions() as db:
            yield db

    with pytest.MonkeyPatch.context() as isolated:
        isolated.setitem(app.dependency_overrides, get_db, test_db)
        isolated.setattr("app.api._cache", {})
        isolated.setenv("KB_API_TOKEN", "dev-token")
        yield
    engine.dispose()


def test_sqlite_upgrade_and_worker_restart(tmp_path):
    database = tmp_path / "upgrade.db"
    env = {**os.environ, "KB_DB": str(database)}

    def run(*args):
        subprocess.run([sys.executable, "-m", *args], check=True, env=env,
                       cwd=Path(__file__).resolve().parents[1])

    run("alembic", "upgrade", "20261210_05")
    with sqlite3.connect(database) as db:
        db.execute("INSERT INTO submission_token_usage(token_digest, used) VALUES ('fixture', 2)")
    run("alembic", "upgrade", "head")
    for worker in ("execute", "score", "export"):
        run("app.evaluation_worker", worker, "--check")
    run("alembic", "upgrade", "head")
    with sqlite3.connect(database) as db:
        assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        assert db.execute("SELECT used FROM submission_token_usage WHERE token_digest='fixture'").fetchone() == (2,)
        assert db.execute("SELECT count(*) FROM judge_attempts").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM verify_lm_settings").fetchone() == (0,)


def test_legacy_connection_cannot_initialize_a_different_database(tmp_path):
    database = tmp_path / "unintended.db"
    result = subprocess.run([sys.executable, "-m", "seed"], cwd=Path(__file__).resolve().parents[1],
                            env={**os.environ, "KB_DB": str(database), "KB_DATABASE_URL": "legacy://private-host"},
                            capture_output=True)
    assert result.returncode != 0 and b"KB_DB" in result.stderr
    assert b"private-host" not in result.stderr and not database.exists()


TOKEN = {"X-Api-Token": "dev-token"}


# ---------- 读接口：契约与静态站 JSON 同构 ----------


def test_healthz():
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"ok": True}


def test_leaderboard_contract():
    r = client.get("/api/v1/leaderboard")
    assert r.status_code == 200
    data = r.json()
    for key in ("evalset_version", "updated_at", "source", "planned_roster", "entries"):
        assert key in data
    assert data["evalset_version"] == "demo950"
    roster = data["planned_roster"]["entries"]
    assert len(roster) == 12  # 7 Harness（含 Claude Code）+ 5 模型
    assert sum(1 for e in roster if e["kind"] == "Harness") == 7
    assert sum(1 for e in roster if e["kind"] == "模型") == 5
    assert {"PI", "OpenCode", "DSH", "AICO", "AIDO", "AIDA", "Claude Code"} <= {e["name"] for e in roster if e["kind"] == "Harness"}
    assert data["entries"] == []  # 初始化只写入评测集和名单，成绩由审核流程发布。


def test_evalsets_contract():
    r = client.get("/api/v1/evalsets")
    assert r.status_code == 200
    data = r.json()
    assert len(data["knowledge_domains"]) == 1
    assert len(data["sub_domains"]) == 12
    assert len(data["difficulty"]) == 3
    assert len(data["types"]) == 4
    assert len(data["schema_fields"]) == 8
    assert len(data["examples"]) == 4


def test_playground_bank_contract():
    r = client.get("/api/v1/playground/bank")
    assert r.status_code == 200
    data = r.json()
    assert data["count"] == 30
    assert len(data["items"]) == 30
    for q in data["items"]:
        assert {"id", "level", "type", "q"} <= set(q)


def test_faq_and_changelog():
    faq = client.get("/api/v1/faq").json()
    assert len(faq["faqs"]) == 8
    assert all(set(f) == {"q", "a"} for f in faq["faqs"])
    assert all("检索" not in f["a"] and "retrieval_hit" not in f["a"] for f in faq["faqs"])

    cl = client.get("/api/v1/changelog").json()
    assert len(cl["entries"]) >= 3
    assert any(e["date"] == "未发布" for e in cl["entries"])


# ---------- 写链路：投票 ----------


def test_vote_and_tally():
    qid = f"test-vote-{uuid.uuid4().hex[:8]}"
    body = {"question_id": qid, "combo_a": "ta", "combo_b": "tb"}
    for vote in ("a", "a", "b", "tie"):
        r = client.post("/api/v1/playground/votes", json={**body, "vote": vote})
        assert r.status_code == 200
    tally = client.get(
        f"/api/v1/playground/votes?question_id={qid}&combo_a=ta&combo_b=tb"
    ).json()
    assert tally == {"a": 2, "b": 1, "tie": 1, "bad": 0}


def test_vote_invalid_rejected():
    r = client.post(
        "/api/v1/playground/votes",
        json={"question_id": "x", "combo_a": "ta", "combo_b": "tb", "vote": "hack"},
    )
    assert r.status_code == 422


# ---------- 写链路：提交（鉴权 + 服务端重算 + 覆盖） ----------


def _submit_payload(tag: str, n_pass: int, n_total: int = 4):
    results = [
        {
            "id": f"{tag}-{i:03d}",
            "pass": i <= n_pass,
            "retrieval_hit": i % 2 == 1,
            "difficulty": "L1" if i <= 2 else "L2",
            "question_type": "fact",
        }
        for i in range(1, n_total + 1)
    ]
    return {
        "model": "TestModel",
        "harness": "TestHarness",
        "evalset_version": "demo950",
        "config": "pytest",
        "date": "2026-12-07",
        "note": f"自动化测试 {tag}",
        "results": results,
    }


def test_submission_requires_token():
    r = client.post("/api/v1/submissions", json=_submit_payload("noauth", 2))
    assert r.status_code == 401


def test_legacy_submissions_also_respect_the_token_limit(monkeypatch):
    monkeypatch.setenv("KB_API_TOKEN", "legacy-quota-fixture")
    headers = {"X-Api-Token": "legacy-quota-fixture"}
    payload = {**_submit_payload("legacy-quota", 2), "model": "Legacy Quota Fixture"}
    for _ in range(10):
        assert client.post("/api/v1/submissions", json=payload, headers=headers).status_code == 201
    denied = client.post("/api/v1/submissions", json=payload, headers=headers)
    assert denied.status_code == 403
    assert denied.json()["detail"]["code"] == "SUBMISSION_TOKEN_LIMIT_REACHED"


def test_default_development_token_is_loopback_only(monkeypatch):
    monkeypatch.delenv("KB_API_TOKEN", raising=False)
    monkeypatch.delenv("KB_EVAL_TOKENS", raising=False)
    remote = TestClient(app, client=("192.0.2.8", 4000))
    response = remote.post("/api/v1/submissions", json=_submit_payload("remote-unauthorized", 1), headers=TOKEN)
    assert response.status_code == 401
    response = remote.post("/api/v2/evaluations", json={"plan_id": "not-a-real-plan"}, headers=TOKEN)
    assert response.status_code == 401
    local = TestClient(app, client=("127.0.0.1", 4000))
    response = local.post("/api/v2/evaluations", json={"plan_id": "not-a-real-plan"}, headers=TOKEN)
    assert response.status_code == 404


def test_direct_submissions_preserve_history():
    tag = uuid.uuid4().hex[:8]

    # 首次提交：4 题过 3 → overall 0.75；奇数题检索命中 → retrieval_hit 0.5
    r = client.post("/api/v1/submissions", json=_submit_payload(tag, 3), headers=TOKEN)
    assert r.status_code == 201
    out = r.json()
    assert out["status"] == "created" and out["total"] == 4 and out["passed"] == 3
    assert abs(out["overall"] - 0.75) < 1e-6
    assert abs(out["retrieval_hit"] - 0.5) < 1e-6

    sid = out["id"]
    lb = client.get("/api/v1/leaderboard").json()
    assert not any(e["id"] == sid for e in lb["entries"])
    assert client.post(f"/api/v1/admin/submissions/{sid}/verify", headers=TOKEN).status_code == 401
    assert client.post("/api/v1/submissions", json={**_submit_payload(tag, 3), "verified": True}, headers=TOKEN).status_code == 403
    admin = TestClient(app, base_url="http://127.0.0.1")
    origin = {"Origin": "http://127.0.0.1"}
    assert admin.post("/api/auth/login", json={"username": "admin", "password": "isolated-admin-password"},
                      headers=origin).status_code == 200
    assert any(e["id"] == sid for e in admin.get("/api/v1/admin/submissions").json()["items"])
    rv = admin.post(f"/api/v1/admin/submissions/{sid}/verify", headers=origin)
    assert rv.status_code == 200
    lb = client.get("/api/v1/leaderboard").json()
    entry = next(e for e in lb["entries"] if e["id"] == sid)
    assert entry["type"] == "real" and entry["verified"] is True
    assert entry["by_difficulty"]["L1"] == 1.0 and entry["by_difficulty"]["L2"] == 0.5

    # 同一组合产生独立提交，已审核成绩继续可查。
    r2 = client.post("/api/v1/submissions", json=_submit_payload(tag, 1), headers=TOKEN)
    assert r2.status_code == 201
    second = r2.json()
    assert second["status"] == "created" and second["id"] != sid
    assert abs(second["overall"] - 0.25) < 1e-6
    public_entries = {row["id"]: row for row in client.get("/api/v1/leaderboard").json()["entries"]}
    assert public_entries[sid]["overall"] == 0.75 and second["id"] not in public_entries

    assert admin.delete(f"/api/v1/submissions/{sid}", headers=origin).status_code == 200
    assert all(row["id"] != sid for row in client.get("/api/v1/leaderboard").json()["entries"])
    history = {row["id"]: row for row in admin.get("/api/v1/admin/submissions?status=all").json()["items"]}
    assert history[sid]["status"] == "rejected" and history[sid]["overall"] == 0.75


def test_playground_advertises_only_the_calculator():
    from app.services import llm

    assert [tool["function"]["name"] for tool in llm.TOOLS] == ["calculator"]
    assert llm._exec_tool("calculator", '{"expr":"6*16"}') == "96"
    assert llm._exec_tool("search_knowledge_base", "{}").startswith("unknown tool")


def test_online_playground_uses_raw_answer_and_never_counts_uncertain(monkeypatch):
    from src.kb_core.llm_judge import JudgeUnavailable

    monkeypatch.setattr("app.api.llm.MODELS", {
        "a": {"label": "First", "enabled": True}, "b": {"label": "Second", "enabled": True},
    })
    monkeypatch.setattr("app.api.llm.enabled_models", lambda: ["a", "b"])
    monkeypatch.setattr("app.api.llm.answer", lambda *args, **kwargs: {"text": "B because ...", "latency_s": 1})
    calls = []

    def unavailable(config, task, answer, golden, rules):
        calls.append((task, answer, golden, rules))
        raise JudgeUnavailable("uncertain")

    monkeypatch.setattr("app.api.judge", unavailable)
    question = client.get("/api/v1/playground/bank").json()["items"][0]
    answer = client.post("/api/v1/playground/answer", json={
        "question_id": question["id"], "model": "a", "harness": "PI",
    }).json()
    assert answer["pass"] is None and answer["judge"] == "uncertain"
    sample = client.post("/api/v1/playground/sample", json={"n": 1}).json()
    assert sample["summary"] == {"a": None, "b": None}
    arena = client.post("/api/v1/playground/arena").json()
    assert arena["a"]["pass"] is arena["b"]["pass"] is None
    assert len(calls) == 5
    for task, text, golden, rules in calls:
        assert task["options"] and golden["answer"] and text == "B because ..."
        assert rules["kind"] in {"exact_match", "set_match"}
