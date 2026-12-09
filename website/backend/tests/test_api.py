"""KB-Bench API 接口测试：读契约 / 写链路 / 鉴权 / 聚合重算。

运行：cd web/backend && .venv/Scripts/python -m pytest tests -q
"""

import uuid

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _no_mlflow(monkeypatch):
    """API 测试不写真实 mlflow.db（提交链路的 MLflow 行为在 test_mlflow.py 单测）。"""
    from app.services import mlflow_service as mf

    monkeypatch.setattr(mf, "log_submission", lambda **kw: None)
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
    baseline = next(e for e in data["entries"] if e["type"] == "baseline")
    assert baseline["overall"] >= 0.9 and baseline["verified"] is True
    for e in data["entries"]:
        # 官方基线覆盖三档难度；新提交组合允许仅覆盖部分难度
        floor = {"L1", "L2", "L3"} if e["type"] == "baseline" else {"L1"}
        assert set(e["by_difficulty"]) >= floor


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
    assert all("q" in f and "a" in f for f in faq["faqs"])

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


def test_submission_aggregation_and_overwrite():
    tag = uuid.uuid4().hex[:8]

    # 首次提交：4 题过 3 → overall 0.75；奇数题检索命中 → retrieval_hit 0.5
    r = client.post("/api/v1/submissions", json=_submit_payload(tag, 3), headers=TOKEN)
    assert r.status_code == 201
    out = r.json()
    # 同组合 24h 覆盖重提：跨次运行状态可为 created 或 updated，聚合数值不变
    assert out["status"] in ("created", "updated") and out["total"] == 4 and out["passed"] == 3
    assert abs(out["overall"] - 0.75) < 1e-6
    assert abs(out["retrieval_hit"] - 0.5) < 1e-6

    sid = out["id"]
    lb = client.get("/api/v1/leaderboard").json()
    entry = next(e for e in lb["entries"] if e["id"] == sid)
    # 产品语义：新提交 pending（⏳ 未核实）→ 管理员核实后转正
    assert entry["type"] == "real" and entry["verified"] is False
    rv = client.post(f"/api/v1/admin/submissions/{sid}/verify", headers=TOKEN)
    assert rv.status_code == 200
    lb = client.get("/api/v1/leaderboard").json()
    entry = next(e for e in lb["entries"] if e["id"] == sid)
    assert entry["type"] == "real" and entry["verified"] is True
    assert entry["by_difficulty"]["L1"] == 1.0 and entry["by_difficulty"]["L2"] == 0.5

    # 覆盖重提：同组合再次提交 → updated，分数重算
    r2 = client.post("/api/v1/submissions", json=_submit_payload(tag, 1), headers=TOKEN)
    assert r2.status_code == 201 and r2.json()["status"] == "updated"
    assert abs(r2.json()["overall"] - 0.25) < 1e-6

    # 清理测试数据
    from app.db import SessionLocal
    from app.models import Submission, Vote

    db = SessionLocal()
    try:
        db.query(Submission).filter(Submission.id == sid).delete()
        db.query(Vote).filter(Vote.question_id.like("test-vote-%")).delete()
        db.commit()
    finally:
        db.close()
