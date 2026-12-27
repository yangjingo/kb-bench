"""KB-Bench API 接口测试：读契约 / 旧入口退役。

运行：cd website/backend && .venv/Scripts/python -m pytest tests -q
"""

import os
import sqlite3
import subprocess
import sys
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
    for worker in ("score", "export"):
        run("app.evaluation_worker", worker, "--check")
    for worker in ("execute", "certified"):
        retired = subprocess.run([sys.executable, "-m", "app.evaluation_worker", worker, "--check"],
                                 cwd=Path(__file__).resolve().parents[1], env=env, capture_output=True)
        assert retired.returncode != 0, "正式执行 Worker 入口已移除"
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


@pytest.mark.parametrize("method,path", [
    ("POST", "playground/sample"), ("POST", "playground/answer"),
    ("POST", "playground/arena"), ("POST", "playground/votes"),
    ("GET", "playground/votes"), ("POST", "questions/bulk"),
    ("POST", "submissions"), ("DELETE", "submissions/old"),
    ("POST", "admin/submissions/old/verify"), ("POST", "admin/submissions/old/reject"),
])
def test_v1_retired_operations(method, path):
    response = client.request(method, f"/api/v1/{path}", headers=TOKEN)
    assert response.status_code in {404, 405}
