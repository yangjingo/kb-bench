"""可达性探测 + Harness 路由测试：契约 / 降级逻辑 / CLI 白名单。

运行：cd website/backend && .venv/Scripts/python -m pytest tests/test_probe.py -q
"""

import json
import sys

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db import Base, get_db
from app.main import app
from app.services import harness_client as hc
from src.harness import cli_runner, probe, registry


@pytest.fixture
def client(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'probe.db').as_posix()}")
    Base.metadata.create_all(engine)

    def get_test_db():
        with Session(engine) as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, get_test_db)
    yield TestClient(app)
    engine.dispose()


def test_probe_contract(client, monkeypatch):
    def fake_harness_probe(key, _cli):
        installed = key == "PI"
        return {"mode": "cli" if installed else "api", "installed": installed,
                "version": "fixture" if installed else "", "latency_ms": 0 if installed else None}

    monkeypatch.setattr(probe, "_CACHE", {"data": None, "at": 0.0})
    monkeypatch.setattr(probe, "probe_harness", fake_harness_probe)
    monkeypatch.setattr(probe, "probe_model_conn", lambda *_: {"ok": True, "latency_ms": 1, "error": ""})
    r = client.get("/api/v1/playground/probe")
    assert r.status_code == 200
    data = r.json()
    for key in ("models", "harnesses", "combos", "checked_at", "ttl"):
        assert key in data
    # 模型侧：enabled 模型全部有探测结果
    assert set(data["models"]) == {"dsv41", "glm51", "qwen4", "minimax", "kimi"}
    for m in data["models"].values():
        assert set(m) >= {"ok", "latency_ms", "error"}
    # Harness 侧：mode ∈ cli|api，未装 CLI → installed False
    assert set(data["harnesses"]) >= {"PI", "OpenCode", "DSH", "AICO", "AIDO", "AIDA", "Claude Code"}
    for h in data["harnesses"].values():
        assert h["mode"] in ("cli", "api")
    # 组合矩阵 = 模型 × harness
    assert len(data["combos"]) == len(data["models"]) * len(data["harnesses"])
    assert data["combos"]["dsv41|PI"] == {"ok": True, "mode": "cli", "harness_installed": True}
    # 缓存生效：连续两次 checked_at 一致
    r2 = client.get("/api/v1/playground/probe")
    assert r2.json()["checked_at"] == data["checked_at"]


def test_harness_mode_resolution(tmp_path, monkeypatch):
    for key in ("OpenCode", "Claude Code", "PI", "DSH"):
        monkeypatch.setenv(registry.CMD_ENV[key], sys.executable)
        assert hc.resolve_harness(key) == ("cli", sys.executable)

    monkeypatch.setenv(registry.CMD_ENV["DSH"], str(tmp_path / "missing-dsh"))
    assert hc.resolve_harness("DSH") == ("api", "")

    for key in ("AICO", "AIDO", "AIDA"):
        assert hc.resolve_harness(key) == ("api", "")


def test_cli_stream_guard():
    # 预留 harness 无 CLI 模板 → error
    evs = list(cli_runner.cli_stream("AICO", "ping", "DS41 FLASH"))
    assert evs and evs[0]["type"] == "error"


def test_chat_passes_gateway_model_id_and_generated_config_to_pi(client, tmp_path, monkeypatch):
    agent_dir = tmp_path / "pi-config"
    monkeypatch.setattr(hc.provider_config, "PI_AGENT_DIR", str(agent_dir))
    monkeypatch.setattr(hc.provider_config, "OPENCODE_JSON", str(tmp_path / "opencode.json"))
    monkeypatch.setattr(hc, "harness_mode", lambda _: ("cli", "pi"))
    monkeypatch.setattr(hc, "_expose_credentials", lambda: None)
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "user-pi-config"))
    monkeypatch.setenv("VERIFY_LM_BASE_URL", "https://gateway.example/v1")
    monkeypatch.setenv("VERIFY_LM_API_KEY", "fixture-key")
    monkeypatch.setitem(hc.llm.GATEWAY, "base", "https://gateway.example/v1")
    monkeypatch.setitem(hc.llm.GATEWAY, "key", "fixture-key")

    def fake_stream(harness, question, **kwargs):
        assert harness == "PI"
        assert kwargs["model_id"] == "volcengine/deepseek-v4.1-flash"
        assert kwargs["pi_agent_dir"] == str(agent_dir)
        catalog = json.loads((agent_dir / "models.json").read_text(encoding="utf-8"))["providers"]["volc"]
        assert catalog["apiKey"] == "VERIFY_LM_API_KEY"
        assert kwargs["model_id"] in {model["id"] for model in catalog["models"]}
        yield {"type": "note", "text": "经 PI CLI 真实调用"}
        yield {"type": "content", "text": "pong"}
        yield {"type": "done"}

    monkeypatch.setattr(hc, "cli_stream", fake_stream)
    r = client.post(
        "/api/v1/playground/chat",
        json={"question": "只回答：pong", "model": "dsv41", "harness": "PI"},
    )
    assert r.status_code == 200
    assert "text/event-stream" in r.headers["content-type"]
    first = next(
        json.loads(line[5:].strip())
        for line in r.text.split("\n\n")
        if line.startswith("data:") and line[5:].strip()
    )
    assert first["type"] == "note"
    assert "CLI" in first["text"]


def test_chat_reports_missing_pi_gateway_before_launch(monkeypatch):
    monkeypatch.setattr(hc, "harness_mode", lambda _: ("cli", "pi"))
    monkeypatch.setitem(hc.llm.GATEWAY, "base", "")
    monkeypatch.setitem(hc.llm.GATEWAY, "key", "")
    events = list(hc.stream_answer("dsv41", "PI", "ping", ""))
    assert len(events) == 1 and events[0]["type"] == "error"
    assert "VERIFY_LM_API_KEY" in events[0]["text"]
